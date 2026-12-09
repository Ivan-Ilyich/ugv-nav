"""Drive the UGV01 from the keyboard over Wi-Fi, and record the link. THIS MOVES THE MOTORS.

Run it on the Jetson, in an SSH terminal:

    cd ~/ugv-nav
    PYTHONPATH=src .venv/bin/python -m ugv_nav.cli.teleop --http <board address>

Keys: arrows or WASD drive (forward, back, turn left or right in place), space
stops, q quits. Hold a drive key, or press it again within 1.0 s
(``--key-timeout``): when no drive key has arrived for that long the robot
stops, so a frozen SSH session cannot leave it driving. No other key drives:
Shift+arrow, function keys and Alt+key are ignored whole.

Motion goes only through ``UGV01Client``, so the speed cap (0.10 m/s), the 0.5 s
command lease and the 1.5 s link timeout all apply. Space and the key timeout
are normal stops: the next drive key goes again. After a stop the operator did
not ask for (link loss, an expired lease, any fault) the drive keys do nothing
until r is pressed, so a held or repeating key cannot restart the robot. r needs
a live link and moves nothing by itself.

Every line sent and every T:1001 read goes to ``recordings/teleop_<UTC>/link.csv``.
At exit it prints how many stops the operator did not ask for, by reason, and
how many per minute.
"""

from __future__ import annotations

import argparse
import os
import select
import signal
import sys
import termios
import time
import tty
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Final

from ugv_nav.recording.writer import (
    LINK_CSV_NAME,
    RECORDINGS_DIR,
    LinkRecorder,
    new_session_dir,
)
from ugv_nav.ugv01.client import ClientConfig, ClientStatus, UGV01Client
from ugv_nav.ugv01.protocol import DEFAULT_SPEED_CAP_M_PER_S
from ugv_nav.ugv01.transport import HttpTransport

CLIENT_CONFIG: Final = ClientConfig(speed_cap_m_per_s=DEFAULT_SPEED_CAP_M_PER_S)
DEFAULT_SPEED_M_PER_S: Final = 0.05
"""The speed tested on the floor so far; the stop distance at the 0.10 m/s cap is not measured yet."""

DEFAULT_KEY_TIMEOUT_S: Final = 1.0
"""Stop when no drive key has arrived for this long: 5 cm of travel at 0.05 m/s."""

MAX_KEY_TIMEOUT_S: Final = 5.0
"""Longest key timeout accepted, so a typing slip cannot switch the rule off."""

TICK_S: Final = 0.01
"""Loop period: how long each wait for a key lasts. The client itself writes at most every 0.1 s."""

FINAL_STOP_S: Final = 1.5
"""How long the exit path keeps ticking, so a STOP lost to a Wi-Fi hiccup is resent."""

ESC: Final = "\x1b"
ARROWS: Final = {"\x1b[A": "w", "\x1b[B": "s", "\x1b[D": "a", "\x1b[C": "d"}
"""Arrow keys as the terminal sends them, mapped to the WASD key with the same job."""

SEQUENCE_PARAMETERS: Final = "0123456789;:<=>?["
"""Characters between ``ESC [`` and the last character of a sequence (``[``: Linux console F1 to F5)."""

HELP: Final = """\
UGV01 keyboard teleop. THIS MOVES THE MOTORS. Before driving:
  - robot on the floor (never a desk), with room around it;
  - no browser tab open on the board's web page: it resends its last T:1 every 1.5 s;
  - hand on the power switch: the firmware has no latched emergency stop.
Left/right turning is not yet confirmed on the robot.
Keys: arrows or WASD drive, space stops, q quits (Ctrl+C also stops).
Hold a drive key or keep pressing it: the robot stops when none arrives in time,
and the next drive key goes again.
After a stop you did not ask for (link loss, an expired lease, a fault) the drive
keys do nothing until you press r to re-arm."""


def escape_end(text: str, start: int) -> int | None:
    """Index just past the escape sequence that starts at ``start``; None if ``text`` ends inside it.

    A sequence is ESC, then optionally ``[`` or ``O`` and parameters, then one
    last character. A space is never taken as that character, so the stop key
    always gets through.
    """
    index = start + 1
    if index < len(text) and text[index] == ESC:  # Alt with a key that sends its own sequence
        return escape_end(text, index)
    if index < len(text) and text[index] in "[O":
        index += 1
        while index < len(text) and text[index] in SEQUENCE_PARAMETERS:
            index += 1
    if index >= len(text):
        return None
    return index if text[index] == " " else index + 1


def keys_in(text: str) -> tuple[list[str], str]:
    """Split what the terminal sent into keys, plus any escape sequence cut off at the end.

    Arrows become w/a/s/d and letters are lower-cased. Every other escape
    sequence (Shift+arrow, a function key, Alt+key) is dropped whole, so none of
    its letters can act as a drive key.
    """
    keys: list[str] = []
    index = 0
    while index < len(text):
        if text[index] != ESC:
            keys.append(text[index].lower())
            index += 1
            continue
        end = escape_end(text, index)
        if end is None:
            return keys, text[index:]
        if text[index:end] in ARROWS:
            keys.append(ARROWS[text[index:end]])
        index = end
    return keys, ""


def checked_speed(speed_m_per_s: float) -> float:
    """Return ``speed_m_per_s`` if it is in (0, cap]; raise ValueError otherwise."""
    if not 0.0 < speed_m_per_s <= DEFAULT_SPEED_CAP_M_PER_S:
        raise ValueError(
            f"speed must be in (0, {DEFAULT_SPEED_CAP_M_PER_S}] m/s, got {speed_m_per_s!r}"
        )
    return speed_m_per_s


def speed_arg(text: str) -> float:
    """argparse type for ``--speed``."""
    try:
        return checked_speed(float(text))
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def checked_key_timeout(key_timeout_s: float) -> float:
    """Return ``key_timeout_s`` if it is in (0, MAX_KEY_TIMEOUT_S]; raise ValueError otherwise."""
    if not 0.0 < key_timeout_s <= MAX_KEY_TIMEOUT_S:
        raise ValueError(
            f"key timeout must be in (0, {MAX_KEY_TIMEOUT_S}] s, got {key_timeout_s!r}"
        )
    return key_timeout_s


def key_timeout_arg(text: str) -> float:
    """argparse type for ``--key-timeout``."""
    try:
        return checked_key_timeout(float(text))
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def drive_keys(speed_m_per_s: float) -> dict[str, tuple[float, float]]:
    """Track speeds (left, right) in m/s for each drive key."""
    s = speed_m_per_s
    return {"w": (s, s), "s": (-s, -s), "a": (-s, s), "d": (s, -s)}


class Teleop:
    """The keyboard loop. Motion goes only through ``client``."""

    def __init__(
        self,
        client: UGV01Client,
        *,
        read_keys: Callable[[float], str],
        speed_m_per_s: float = DEFAULT_SPEED_M_PER_S,
        key_timeout_s: float = DEFAULT_KEY_TIMEOUT_S,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``read_keys(timeout_s)`` waits up to ``timeout_s`` and returns what was typed ("" if nothing)."""
        self._client = client
        self._read_keys = read_keys
        self._drive_keys = drive_keys(checked_speed(speed_m_per_s))
        self._key_timeout_s = checked_key_timeout(key_timeout_s)
        self._sleep = sleep
        self._clock = clock
        self._target: tuple[float, float] | None = None
        """Track speeds the operator asked for, or None while stopped."""
        self._last_drive_key_s = 0.0
        self._unfinished = ""
        """An escape sequence cut off at the end of the last read."""
        self._locked = False
        """Drive keys are ignored until ``r``: set by any stop the operator did not ask for."""
        self._rearm_refused = False
        """The "not re-armed" line has been printed; a held r must not repeat it."""
        self.unwanted_stops: Counter[str] = Counter()
        """Stops the operator did not ask for, by reason (``link_lost``, ``lease_expired``, ``fault``)."""
        self.minutes = 0.0
        """Length of the session, set when ``run`` returns."""

    def run(self) -> None:
        """Drive until q or Ctrl+C. Every way out stops the robot."""
        start_s = self._clock()
        try:
            while self.step():
                pass
        except KeyboardInterrupt:
            pass
        finally:
            self.minutes = (self._clock() - start_s) / 60.0
            self._final_stop()

    def step(self) -> bool:
        """Handle the keys typed within one tick, then tick the client. False once q is pressed."""
        typed = self._read_keys(TICK_S)
        # A cut-off escape sequence waits one read for its rest; after a quiet read it is forgotten.
        keys, self._unfinished = keys_in(self._unfinished + typed) if typed else ([], "")
        now_s = self._clock()
        if self._target is not None:
            # Renews the 0.5 s lease, or finds that it ran out or the link was lost. This comes
            # before the keys: a drive key re-arms the client, so a held key would hide the stop.
            self._client.send_wheel_speeds(*self._target)
            self._lock_if_stopped(self._client.status())
        for key in keys:
            if key == "q":
                return False
            if key == " ":
                self._stop()
            elif key == "r":
                self._rearm()
            elif key in self._drive_keys and not self._locked:
                self._drive(self._drive_keys[key], now_s)
        if self._target is not None and now_s - self._last_drive_key_s >= self._key_timeout_s:
            self._stop()  # a normal stop, like space: not counted, and no r needed
            print(f"Stopped: no drive key for {self._key_timeout_s:g} s.")
        self._lock_if_stopped(self._client.tick())
        return True

    def summary(self) -> str:
        """How many stops the operator did not ask for, their rate and their reasons, for the exit message."""
        total = self.unwanted_stops.total()
        rate = total / self.minutes if self.minutes > 0 else 0.0
        text = f"Unwanted stops: {total} in {self.minutes:.1f} min ({rate:.2f} per minute)"
        reasons = ", ".join(
            f"{reason} {count}" for reason, count in sorted(self.unwanted_stops.items())
        )
        return f"{text}: {reasons}" if reasons else text

    def _drive(self, speeds: tuple[float, float], now_s: float) -> None:
        if not self._client.arm():
            self._locked = True  # a key held until the link returns must not start the robot
            print("Not driving: no fresh feedback from the board. Press r to re-arm.")
            return
        self._last_drive_key_s = now_s
        self._target = speeds
        self._client.send_wheel_speeds(*speeds)

    def _lock_if_stopped(self, status: ClientStatus) -> None:
        """If the client stopped the robot during a drive, count the stop and lock the drive keys."""
        if self._target is None or status.armed:
            return
        reason = status.stop_reason.value if status.stop_reason is not None else "unknown"
        detail = f" ({status.stop_detail})" if status.stop_detail else ""
        self._unwanted_stop(reason, reason.replace("_", " ") + detail)

    def _unwanted_stop(self, reason: str, why: str) -> None:
        """Count a stop the operator did not ask for, and ignore the drive keys until ``r``."""
        self._target = None
        self._locked = True
        self._rearm_refused = False
        self.unwanted_stops[reason] += 1
        print(f"Stopped: {why}. Press r to re-arm.")

    def _rearm(self) -> None:
        """The r key: let the drive keys work again. Needs a live link, and moves nothing."""
        if not self._locked:
            return
        if self._client.arm():
            self._locked = False
            print("Re-armed. Press a drive key.")
        elif not self._rearm_refused:
            self._rearm_refused = True
            print("Not re-armed: no fresh feedback from the board.")

    def _stop(self) -> None:
        self._target = None
        self._client.stop()

    def _final_stop(self) -> None:
        """Write STOP and keep ticking for ``FINAL_STOP_S`` so it is resent. Another Ctrl+C restarts it."""
        while True:
            try:
                self._stop()
                end_s = self._clock() + FINAL_STOP_S
                while self._clock() < end_s:
                    self._sleep(TICK_S)
                    self._client.tick()
                return
            except KeyboardInterrupt:
                continue


def _raise_interrupt(signum: int, frame: FrameType | None) -> None:
    """Make SIGTERM and SIGHUP (a dropped SSH session) take the same stopping path as Ctrl+C."""
    raise KeyboardInterrupt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--http", metavar="HOST", required=True, help="board address on Wi-Fi")
    parser.add_argument(
        "--speed",
        type=speed_arg,
        default=DEFAULT_SPEED_M_PER_S,
        help=f"track speed in m/s (default %(default)s, max {DEFAULT_SPEED_CAP_M_PER_S})",
    )
    parser.add_argument(
        "--key-timeout",
        type=key_timeout_arg,
        default=DEFAULT_KEY_TIMEOUT_S,
        help=f"stop when no drive key has arrived for this many seconds (default %(default)s, max {MAX_KEY_TIMEOUT_S})",
    )
    parser.add_argument(
        "--out-dir", type=Path, default=RECORDINGS_DIR, help="where the session folder goes"
    )
    args = parser.parse_args()
    if not sys.stdin.isatty():
        parser.error("needs a terminal for the keys: log in with 'ssh jetson' or use 'ssh -t'")

    signal.signal(signal.SIGTERM, _raise_interrupt)
    signal.signal(signal.SIGHUP, _raise_interrupt)
    session = new_session_dir(args.out_dir, "teleop", datetime.now(UTC))
    # The camera recording (later) writes into the same session folder.
    stdin = sys.stdin.fileno()

    def read_keys(timeout_s: float) -> str:
        ready, _, _ = select.select([stdin], [], [], timeout_s)
        if not ready:
            return ""
        data = os.read(stdin, 64)
        return data.decode("ascii", "ignore") if data else "q"  # end of input: quit, don't spin

    print(HELP)
    saved = termios.tcgetattr(stdin)
    with (session / LINK_CSV_NAME).open("x", newline="") as csv_file:
        client = UGV01Client(
            LinkRecorder(HttpTransport(args.http), csv_file, time.monotonic), CLIENT_CONFIG
        )
        teleop = Teleop(
            client, read_keys=read_keys, speed_m_per_s=args.speed, key_timeout_s=args.key_timeout
        )
        try:
            tty.setcbreak(stdin)  # keys arrive at once and are not echoed; Ctrl+C still works
            teleop.run()
        finally:
            termios.tcsetattr(stdin, termios.TCSADRAIN, saved)
            client.close()
    print(teleop.summary())
    print(f"Recording: {session}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
