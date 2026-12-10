#!/usr/bin/env python3
"""Guarded drive check of the UGV01 over Wi-Fi: three timed stops. THIS MOVES THE MOTORS.

After a typed confirmation, each step drives both tracks forward at 0.05 m/s
(``--speed``) for 1.0 s through ``UGV01Client``, then ends the motion a different
way. The printed time starts at the "stop event":

  step  how the motion ends                               stop event
  a     the tool calls ``client.stop()``                  first STOP written
  b     the tool stops sending; the lease runs out and    first STOP written
        the client stops the tracks
  c     the tool goes silent: no STOP is sent, so only    last T:1 written
        the board's 3 s heartbeat can stop the tracks

"Stopped" means the start of the last run of at least ``STILL_SAMPLES`` readings
with both tracks below 0.005 m/s. One low reading is not enough: the readings move
in steps of about 0.025 m/s. Times are good to about one poll (0.1 s).

Step c sends only feedback requests (T:130) during the silence; they cannot move
the robot or refresh the heartbeat. ``HEARTBEAT_WATCH_S`` after the last T:1 the
tool sends STOP whatever happened.

Ctrl+C, SIGTERM or an SSH hang-up writes STOP and resends it for ``FINAL_STOP_S``.
The tool needs a terminal for that: use ``ssh jetson`` or ``ssh -t``.

Each run writes ``recordings/drive_check_<UTC>/link.csv`` (every line sent and
every feedback read) and ``phases.csv`` (when each step and phase began).

    cd ~/ugv-nav
    PYTHONPATH=src .venv/bin/python tools/ugv01_drive_check.py --http <board address>

``--steps c`` runs only the named steps. Exit status 0 if every step ran clean and
the final stop was confirmed by fresh feedback, 2 otherwise.
"""

from __future__ import annotations

import argparse
import csv
import json
import select
import signal
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Final, TextIO

from ugv_nav.cli.teleop import speed_arg
from ugv_nav.recording.writer import LINK_CSV_NAME, RECORDINGS_DIR, LinkRecorder, new_session_dir
from ugv_nav.ugv01.client import ClientConfig, ClientStatus, UGV01Client, stop_and_resend
from ugv_nav.ugv01.guard import DEFAULT_LEASE_S, StopReason, SubmitResult
from ugv_nav.ugv01.protocol import (
    DEFAULT_SPEED_CAP_M_PER_S,
    FIRMWARE_HEARTBEAT_TIMEOUT_S,
    BaseFeedback,
    CommandType,
    FeedbackRequest,
    SourceMode,
    TrackSpeedCommand,
    encode_command,
    parse_feedback_line,
)
from ugv_nav.ugv01.transport import HttpTransport

CLIENT_CONFIG: Final = ClientConfig(
    speed_cap_m_per_s=DEFAULT_SPEED_CAP_M_PER_S, lease_s=DEFAULT_LEASE_S
)
DEFAULT_DRIVE_SPEED_M_PER_S: Final = 0.05
DRIVE_S: Final = 1.0

STILL_BELOW_M_PER_S: Final = 0.005
STILL_SAMPLES: Final = 3
"""Consecutive polls below the threshold that count as stopped; see the module docstring."""

TICK_S: Final = 0.01
"""Loop period. Well under the client's 0.1 s send period: a loop at exactly that
period would skip a send whenever jitter woke it just early, halving the poll rate."""

OBSERVE_S: Final = 2.0
"""How long steps a and b keep watching after the stop event (the client resends STOP for 1 s)."""

LEASE_MARGIN_S: Final = 0.1
"""Step b waits this long past the lease before asking the guard why it stopped."""

HEARTBEAT_WATCH_S: Final = 5.0
"""Silent window of step c, from the last T:1: the 3 s heartbeat, then time to decelerate and settle."""

READY_TIMEOUT_S: Final = 2.0
"""Longest wait for fresh feedback showing still tracks before a step may arm."""

FINAL_STOP_S: Final = 1.5
"""How long the exit path keeps ticking, so a STOP lost to a Wi-Fi hiccup is resent."""

POLL_LINE: Final = encode_command(FeedbackRequest.BASE)
PHASES_CSV_NAME: Final = "phases.csv"
PHASE_FIELDS: Final = ("t_monotonic_s", "step", "phase")


class DriveAborted(Exception):
    """A step could not go on. The run ends and the exit path stops the robot."""


@dataclass(frozen=True, slots=True)
class Sample:
    """One valid T:1001: track speeds in m/s and the host monotonic time it was read."""

    t_s: float
    left_m_per_s: float
    right_m_per_s: float

    @property
    def still(self) -> bool:
        """True when both tracks read below the stopped threshold."""
        return (
            abs(self.left_m_per_s) < STILL_BELOW_M_PER_S
            and abs(self.right_m_per_s) < STILL_BELOW_M_PER_S
        )


def time_to_still_s(samples: Sequence[Sample], stop_event_s: float) -> float | None:
    """Seconds from ``stop_event_s`` to the start of the still run that ends ``samples``.

    ``samples`` are the readings from the stop event to the end of the window.
    Returns None if that final run is shorter than ``STILL_SAMPLES``, which
    includes tracks still moving when the window ended.
    """
    still_run = 0
    for sample in reversed(samples):
        if not sample.still:
            break
        still_run += 1
    if still_run < STILL_SAMPLES:
        return None
    return samples[-still_run].t_s - stop_event_s


class RecordingTransport:
    """Wraps a ``LinkRecorder`` (which writes link.csv) and keeps what the steps measure.

    It also writes phases.csv: one row each time the step or phase changes, so the
    link.csv rows can be matched to the steps. The only line it originates is T:130
    (``poll``), so the motors stay behind the client's guard.
    """

    def __init__(
        self, inner: LinkRecorder, phases_file: TextIO, clock: Callable[[], float]
    ) -> None:
        self._inner = inner
        self._phases_file = phases_file
        self._phases = csv.writer(phases_file)
        self._clock = clock
        self._step = "-"
        self._phase = "idle"
        self.track_writes: list[tuple[float, TrackSpeedCommand]] = []
        """Every T:1 that reached the transport: (monotonic time just before the write, command)."""
        self.samples: list[Sample] = []
        """Every valid T:1001 read, in order."""
        self._phases.writerow(PHASE_FIELDS)
        self._log_phase()

    @property
    def step(self) -> str:
        """The step running now (a, b or c), or "-" before the first."""
        return self._step

    @step.setter
    def step(self, step: str) -> None:
        self._step = step
        self._log_phase()

    @property
    def phase(self) -> str:
        """What the current step is doing: idle, drive, observe, silent, final_stop, ..."""
        return self._phase

    @phase.setter
    def phase(self, phase: str) -> None:
        self._phase = phase
        self._log_phase()

    @property
    def source_mode(self) -> SourceMode:
        """The wrapped transport's mode."""
        return self._inner.source_mode

    def write_line(self, line: bytes) -> None:
        """Send the line; remember it if it is a T:1 that went out."""
        sent_s = self._clock()
        self._inner.write_line(line)
        message = json.loads(line)
        if message["T"] == CommandType.SPEED_CTRL:
            self.track_writes.append((sent_s, TrackSpeedCommand(message["L"], message["R"])))

    def read_line(self, timeout_s: float) -> bytes | None:
        """Return the next board line, keeping any valid T:1001 in it as a sample."""
        line = self._inner.read_line(timeout_s)
        if line is not None:
            received_s = self._clock()
            for message in parse_feedback_line(
                line, received_monotonic_s=received_s, source=self.source_mode
            ):
                if (
                    isinstance(message, BaseFeedback)
                    and message.valid
                    and message.left_m_per_s is not None
                    and message.right_m_per_s is not None
                ):
                    self.samples.append(
                        Sample(received_s, message.left_m_per_s, message.right_m_per_s)
                    )
        return line

    def close(self) -> None:
        """Close the wrapped transport."""
        self._inner.close()

    def poll(self) -> None:
        """Request and read one T:1001 without the client. A failed request is logged, not raised."""
        try:
            self.write_line(POLL_LINE)
            while self.read_line(0.0) is not None:
                pass
        except OSError:
            pass  # step c must keep watching through a Wi-Fi hiccup; link.csv has the failure

    def first_stop_write_since(self, t_s: float) -> float | None:
        """Time of the first STOP written at or after ``t_s``, or None."""
        return next(
            (sent_s for sent_s, command in self.track_writes if sent_s >= t_s and command.is_stop),
            None,
        )

    def first_motion_write_since(self, t_s: float) -> float | None:
        """Time of the first non-zero T:1 written at or after ``t_s``, or None."""
        return next(
            (
                sent_s
                for sent_s, command in self.track_writes
                if sent_s >= t_s and not command.is_stop
            ),
            None,
        )

    def last_motion_write_s(self) -> float | None:
        """Time of the last non-zero T:1 written, or None."""
        return max(
            (sent_s for sent_s, command in self.track_writes if not command.is_stop), default=None
        )

    def _log_phase(self) -> None:
        self._phases.writerow([f"{self._clock():.6f}", self._step, self._phase])
        self._phases_file.flush()


@dataclass(frozen=True, slots=True)
class StepResult:
    """What one step measured. ``problem`` is None only if the step did what it set out to show."""

    step: str
    stop_event: str
    time_to_still_s: float | None
    peak_left_m_per_s: float
    peak_right_m_per_s: float
    problem: str | None
    note: str


class DriveCheck:
    """The three steps. Motion goes only through ``client``; ``recorder`` only logs and polls."""

    def __init__(
        self,
        client: UGV01Client,
        recorder: RecordingTransport,
        *,
        read_typed: Callable[[float], str | None],
        speed_m_per_s: float = DEFAULT_DRIVE_SPEED_M_PER_S,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``read_typed(timeout_s)`` returns a typed line ("" at end of input) or None if none came."""
        self.speed_m_per_s = speed_m_per_s
        """Both tracks drive at this speed in every step."""
        self._client = client
        self._recorder = recorder
        self._read_typed = read_typed
        self._sleep = sleep
        self._clock = clock
        self.results: list[StepResult] = []

    def confirmed(self, step: Step) -> bool:
        """Describe ``step`` and keep polling until a line is typed. True only for the exact phrase."""
        self._recorder.step, self._recorder.phase = step.letter, "idle"
        phrase = f"go {step.letter}"
        print(f"\nStep {step.letter}: {step.describe(self.speed_m_per_s)}")
        print(f"Type '{phrase}' to run it; anything else ends the run: ", end="", flush=True)
        while True:
            self._client.tick()
            typed = self._read_typed(TICK_S)
            if typed is not None:
                return typed.strip() == phrase

    def get_ready(self) -> None:
        """Tick until fresh feedback shows still tracks; refuse to go on otherwise."""
        deadline_s = self._clock() + READY_TIMEOUT_S
        while self._clock() < deadline_s:
            status = self._client.tick()
            if status.link_up and self._last_reading_still():
                return
            self._sleep(TICK_S)
        raise DriveAborted("no fresh feedback showing the tracks still, so not driving")

    def host_stop(self) -> StepResult:
        """Step a: stop from the host, as soon as the drive ends."""
        start_s = self._clock()
        last_accepted_s = self._drive()
        self._recorder.phase = "observe"
        self._client.stop()
        self._tick_for(OBSERVE_S)
        stop_event_s = self._recorder.first_stop_write_since(last_accepted_s)
        return self._result("a", "first STOP written", stop_event_s, start_s, self._clock())

    def lease_stop(self) -> StepResult:
        """Step b: stop submitting but keep ticking, so the lease and the client end the motion."""
        start_s = self._clock()
        last_accepted_s = self._drive()
        self._recorder.phase = "lease_running"
        cause = self._tick_for(DEFAULT_LEASE_S + LEASE_MARGIN_S).stop_reason
        self._recorder.phase = "observe"
        self._tick_for(OBSERVE_S)
        stop_event_s = self._recorder.first_stop_write_since(last_accepted_s)
        problem = (
            None
            if cause is StopReason.LEASE_EXPIRED
            else f"the guard reports {cause}, not lease expiry"
        )
        note = (
            ""
            if stop_event_s is None
            else f"{stop_event_s - last_accepted_s:.2f} s after the last accepted command"
        )
        return self._result(
            "b",
            "client's STOP at lease expiry",
            stop_event_s,
            start_s,
            self._clock(),
            problem,
            note,
        )

    def heartbeat_stop(self) -> StepResult:
        """Step c: go silent. Only T:130 is written until the window ends, then the host sends STOP."""
        start_s = self._clock()
        self._drive()
        last_t1_s = self._recorder.last_motion_write_s()
        if last_t1_s is None:
            raise DriveAborted("no motion command reached the board")
        end_s = last_t1_s + HEARTBEAT_WATCH_S
        self._recorder.phase = "silent"
        next_poll_s = self._clock()
        while (now_s := self._clock()) < end_s:
            if now_s >= next_poll_s:
                next_poll_s = now_s + CLIENT_CONFIG.send_period_s
                self._recorder.poll()
            self._sleep(TICK_S)
        self._recorder.phase = "host_stop_after_watch"
        self._client.stop()  # the measurement is over; if the heartbeat failed, this is what stops the tracks
        result = self._result("c", "last T:1 written", last_t1_s, start_s, end_s)
        self._tick_for(CLIENT_CONFIG.stop_resend_s)
        return result

    def stop_and_confirm(self) -> bool:
        """Every exit path ends here: write STOP, tick so it is resent, report whether it took.

        Another Ctrl+C restarts this rather than cutting it short. True if fresh
        feedback reads the tracks still at the end.
        """
        self._recorder.phase = "final_stop"
        status = stop_and_resend(
            self._client, FINAL_STOP_S, sleep=self._sleep, clock=self._clock, tick_s=TICK_S
        )
        return status.link_up and self._last_reading_still()

    def _drive(self) -> float:
        """Hold both tracks at the drive speed; return when the last command was accepted.

        ``DRIVE_S`` counts from the first T:1 written, which can trail arming by
        up to one send period. Aborts if the guard disarms, for example after
        ``link_timeout_s`` without feedback.
        """
        self._recorder.phase = "drive"
        if not self._client.arm():
            raise DriveAborted("the client refused to arm")
        last_accepted_s = armed_s = self._clock()
        while True:
            now_s = self._clock()
            first_t1_s = self._recorder.first_motion_write_since(armed_s)
            if first_t1_s is not None and now_s >= first_t1_s + DRIVE_S:
                return last_accepted_s
            result = self._client.send_track_speeds(self.speed_m_per_s, self.speed_m_per_s)
            if result is not SubmitResult.ACCEPTED:
                raise DriveAborted(
                    f"drive command {result.value}: {self._client.status().stop_detail}"
                )
            last_accepted_s = now_s
            status = self._client.tick()
            if not status.armed:
                raise DriveAborted(
                    f"disarmed during the drive: {status.stop_reason}, {status.io_error}"
                )
            self._sleep(TICK_S)

    def _tick_for(self, duration_s: float) -> ClientStatus:
        """Tick the client for ``duration_s``: read feedback, poll, write what the guard says."""
        end_s = self._clock() + duration_s
        status = self._client.tick()
        while self._clock() < end_s:
            self._sleep(TICK_S)
            status = self._client.tick()
        return status

    def _last_reading_still(self) -> bool:
        return bool(self._recorder.samples) and self._recorder.samples[-1].still

    def _result(
        self,
        step: str,
        stop_event: str,
        stop_event_s: float | None,
        start_s: float,
        end_s: float,
        problem: str | None = None,
        note: str = "",
    ) -> StepResult:
        samples = [sample for sample in self._recorder.samples if start_s <= sample.t_s < end_s]
        still_s = None
        if stop_event_s is not None:
            still_s = time_to_still_s(
                [sample for sample in samples if sample.t_s >= stop_event_s], stop_event_s
            )
        if problem is None:
            if stop_event_s is None:
                problem = "no STOP reached the board"
            elif all(sample.still for sample in samples):
                problem = "the tracks never read as moving, so this stop time means nothing"
            elif still_s is None:
                problem = "the tracks did not read still by the end of the window"
        return StepResult(
            step=step,
            stop_event=stop_event,
            time_to_still_s=still_s,
            peak_left_m_per_s=max(
                (sample.left_m_per_s for sample in samples), key=abs, default=0.0
            ),
            peak_right_m_per_s=max(
                (sample.right_m_per_s for sample in samples), key=abs, default=0.0
            ),
            problem=problem,
            note=note,
        )


def travel_cm(speed_m_per_s: float, duration_s: float) -> str:
    """Distance covered at ``speed_m_per_s`` in ``duration_s``, for the step descriptions."""
    return f"{speed_m_per_s * duration_s * 100:.0f} cm"


def describe_a(speed: float) -> str:
    return (
        f"both tracks forward at {speed} m/s for {DRIVE_S} s, then host stop. "
        f"Expected travel about {travel_cm(speed, DRIVE_S)}."
    )


def describe_b(speed: float) -> str:
    return (
        f"same drive, then the host stops sending and the {DEFAULT_LEASE_S} s lease and client "
        f"stop it. Expected travel about {travel_cm(speed, DRIVE_S + DEFAULT_LEASE_S)}."
    )


def describe_c(speed: float) -> str:
    heartbeat_s = FIRMWARE_HEARTBEAT_TIMEOUT_S
    return (
        f"same drive, then NO stop is sent: only the firmware's {heartbeat_s:.0f} s heartbeat "
        f"can stop it (on 6 Nov 2026 it stopped the tracks 3.26 s after the last T:1). "
        f"Expected travel about {travel_cm(speed, DRIVE_S + heartbeat_s)}. If it fails, the "
        f"host sends STOP after {HEARTBEAT_WATCH_S:.0f} s of silence: about "
        f"{travel_cm(speed, DRIVE_S + HEARTBEAT_WATCH_S)}."
    )


@dataclass(frozen=True, slots=True)
class Step:
    """One step: its letter (the confirmation phrase is ``go <letter>``), what it does, how to run it."""

    letter: str
    describe: Callable[[float], str]
    run: Callable[[DriveCheck], StepResult]


STEPS: Final = (
    Step("a", describe_a, DriveCheck.host_stop),
    Step("b", describe_b, DriveCheck.lease_stop),
    Step("c", describe_c, DriveCheck.heartbeat_stop),
)

PREFLIGHT: Final = """\
UGV01 first guarded drive. THIS MOVES THE MOTORS. Before the first step:
  - robot on the floor (never a desk) with at least 1 m clear ahead;
  - no browser tab open on the board's web page: it resends its last T:1 every 1.5 s;
  - hand on the power switch: the firmware has no latched emergency stop.
Ctrl+C at any point sends stop."""


def describe(result: StepResult) -> str:
    """One step's result for the terminal."""
    if result.time_to_still_s is None:
        timing = "tracks NOT seen still"
    else:
        timing = f"{result.time_to_still_s:.2f} s to |L|,|R| < {STILL_BELOW_M_PER_S} m/s (about +/- 0.1 s)"
    text = (
        f"Step {result.step}: stop event = {result.stop_event}; {timing}; "
        f"peak L {result.peak_left_m_per_s:+.3f}, R {result.peak_right_m_per_s:+.3f} m/s"
    )
    if result.note:
        text += f"; {result.note}"
    if result.problem is not None:
        text += f"\n  PROBLEM: {result.problem}"
    return text


def run_drive_check(check: DriveCheck, steps: Sequence[Step] = STEPS) -> bool:
    """Run ``steps`` in order until one is declined or has a problem. Every way out stops the robot.

    Returns True only if all of them ran clean and the final stop was confirmed.
    """
    ending = "all selected steps done"
    stopped = False
    try:
        for step in steps:
            if not check.confirmed(step):
                ending = "not confirmed, so nothing more moves"
                break
            check.get_ready()
            result = step.run(check)
            check.results.append(result)
            print(describe(result))
            if result.problem is not None:
                ending = f"step {step.letter} had a problem, so nothing more moves"
                break
    except KeyboardInterrupt:
        ending = "Ctrl+C"
    except DriveAborted as error:
        ending = f"aborted: {error}"
    finally:
        stopped = check.stop_and_confirm()
    print(f"\nRun ended: {ending}.")
    if stopped:
        print("Stop confirmed: fresh feedback reads the tracks still.")
    else:
        print(
            "STOP NOT CONFIRMED (link down, or the tracks still read motion). The firmware heartbeat "
            "should act within about 3 s of the last T:1; if the tracks keep moving, use the power switch.",
            file=sys.stderr,
        )
    return (
        stopped
        and len(check.results) == len(steps)
        and all(r.problem is None for r in check.results)
    )


def selected_steps(text: str) -> tuple[Step, ...]:
    """argparse type: the steps named by ``text``, always in a, b, c order."""
    if not text or not set(text) <= {step.letter for step in STEPS}:
        raise argparse.ArgumentTypeError("use one or more of the letters a, b, c")
    return tuple(step for step in STEPS if step.letter in text)


def read_typed(timeout_s: float) -> str | None:
    """Return a line typed on stdin ("" at end of input), or None if none came within ``timeout_s``."""
    ready, _, _ = select.select([sys.stdin], [], [], timeout_s)
    return sys.stdin.readline() if ready else None


def _raise_interrupt(signum: int, frame: FrameType | None) -> None:
    """Make SIGTERM and SIGHUP take the same stopping path as Ctrl+C."""
    raise KeyboardInterrupt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--http", metavar="HOST", required=True, help="board address on Wi-Fi")
    parser.add_argument(
        "--steps", type=selected_steps, default=STEPS, help="steps to run, such as c (default abc)"
    )
    parser.add_argument(
        "--speed",
        type=speed_arg,
        default=DEFAULT_DRIVE_SPEED_M_PER_S,
        help=f"track speed in m/s (default %(default)s, max {DEFAULT_SPEED_CAP_M_PER_S})",
    )
    parser.add_argument(
        "--out-dir", type=Path, default=RECORDINGS_DIR, help="where the session folder goes"
    )
    args = parser.parse_args()
    if not sys.stdin.isatty():
        parser.error(
            "needs a terminal, or Ctrl+C will not reach it: log in with 'ssh jetson' or use 'ssh -t'"
        )

    signal.signal(signal.SIGTERM, _raise_interrupt)
    signal.signal(signal.SIGHUP, _raise_interrupt)
    session = new_session_dir(args.out_dir, "drive_check", datetime.now(UTC))
    print(PREFLIGHT)
    with (
        (session / LINK_CSV_NAME).open("x", newline="") as link_file,
        (session / PHASES_CSV_NAME).open("x", newline="") as phases_file,
    ):
        link = LinkRecorder(HttpTransport(args.http), link_file, time.monotonic)
        recorder = RecordingTransport(link, phases_file, time.monotonic)
        client = UGV01Client(recorder, CLIENT_CONFIG)
        check = DriveCheck(client, recorder, read_typed=read_typed, speed_m_per_s=args.speed)
        try:
            passed = run_drive_check(check, args.steps)
        finally:
            client.close()
    print(f"Recorded: {session}")
    return 0 if passed else 2


if __name__ == "__main__":
    sys.exit(main())
