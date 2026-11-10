"""Keyboard teleop against SimulatedUGV01 on a manual clock (no hardware, no terminal)."""

from __future__ import annotations

import csv
import io

import pytest

from ugv_nav.cli import teleop
from ugv_nav.recording.writer import CSV_FIELDS, LinkRecorder
from ugv_nav.ugv01.client import UGV01Client
from ugv_nav.ugv01.protocol import (
    DEFAULT_SPEED_CAP_M_PER_S,
    STOP,
    FeedbackRequest,
    encode_command,
)
from ugv_nav.ugv01.sim import ManualClock, SimulatedUGV01

STOPPED = (0.0, 0.0)
STOP_LINE = encode_command(STOP)
POLL_LINE = encode_command(FeedbackRequest.BASE)
CTRL_C = "<Ctrl+C>"
S = teleop.DEFAULT_SPEED_M_PER_S


class Rig:
    """Teleop, client, recorder and simulated board on one manual clock, with scripted keys."""

    def __init__(self, speed_m_per_s: float = S) -> None:
        self.clock = ManualClock(100.0)
        self.sim = SimulatedUGV01(self.clock, echo=False)  # HTTP has no echo
        self.csv = io.StringIO()
        recorder = LinkRecorder(self.sim, self.csv, self.clock)
        self.client = UGV01Client(recorder, teleop.CLIENT_CONFIG, clock=self.clock)
        self.keys: list[str] = []
        self.teleop = teleop.Teleop(
            self.client, read_keys=self.read_keys, speed_m_per_s=speed_m_per_s, sleep=self.sleep, clock=self.clock
        )

    def sleep(self, duration_s: float) -> None:
        self.clock.advance(duration_s)

    def read_keys(self, timeout_s: float) -> str:
        self.clock.advance(timeout_s)
        key = self.keys.pop(0) if self.keys else ""
        if key == CTRL_C:
            raise KeyboardInterrupt
        return key

    def press(self, key: str, then_s: float = 0.5) -> None:
        """Type ``key``, then let the loop run for ``then_s`` with no keys."""
        self.keys.append(key)
        self.run_for(then_s)

    def run_for(self, duration_s: float) -> None:
        end_s = self.clock() + duration_s
        while self.clock() < end_s:
            assert self.teleop.step()

    def last_wheel_line(self) -> bytes:
        return [line for line in self.sim.host_lines if line != POLL_LINE][-1]

    def rows(self) -> list[dict[str, str]]:
        return list(csv.DictReader(io.StringIO(self.csv.getvalue())))


@pytest.mark.parametrize(
    ("key", "speeds"),
    [
        ("w", (S, S)),
        ("s", (-S, -S)),
        ("a", (-S, S)),
        ("d", (S, -S)),
        ("W", (S, S)),
        ("\x1b[A", (S, S)),
        ("\x1b[B", (-S, -S)),
        ("\x1b[D", (-S, S)),
        ("\x1b[C", (S, -S)),
    ],
)
def test_drive_keys_map_to_track_speeds(key: str, speeds: tuple[float, float]) -> None:
    rig = Rig()
    rig.run_for(0.3)  # polled feedback brings the link up
    rig.press(key, then_s=1.0)  # longer than the 0.5 s lease: the loop keeps renewing it
    assert rig.sim.track_speeds_m_per_s() == speeds


def test_every_command_sent_is_within_the_cap_and_other_keys_do_nothing() -> None:
    rig = Rig(speed_m_per_s=DEFAULT_SPEED_CAP_M_PER_S)
    rig.run_for(0.3)
    rig.press("x")
    rig.press("1")
    assert {(e.left_m_per_s, e.right_m_per_s) for e in rig.sim.motion_log} == {STOPPED}  # only the client's stops
    for key in "wasd":
        rig.press(key)
    speeds = [abs(v) for event in rig.sim.motion_log for v in (event.left_m_per_s, event.right_m_per_s)]
    assert speeds and max(speeds) == DEFAULT_SPEED_CAP_M_PER_S


@pytest.mark.parametrize("speed", [0.0, -0.05, 0.11, float("nan")])
def test_speeds_outside_the_cap_are_refused(speed: float) -> None:
    with pytest.raises(ValueError):
        Rig(speed_m_per_s=speed)


def test_space_stops_and_the_robot_stays_stopped() -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.press("w")
    rig.press(" ", then_s=2.0)
    assert rig.sim.track_speeds_m_per_s() == STOPPED
    assert not rig.client.status().armed
    rig.press("w")  # a new drive key goes again
    assert rig.sim.track_speeds_m_per_s() == (S, S)


@pytest.mark.parametrize("key", ["q", "Q"])
def test_q_quits_and_stops(key: str) -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.press("w")
    rig.keys.append(key)
    rig.teleop.run()
    assert rig.sim.track_speeds_m_per_s() == STOPPED
    assert rig.last_wheel_line() == STOP_LINE
    assert not rig.client.status().armed


def test_ctrl_c_stops() -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.press("w")
    rig.keys.append(CTRL_C)
    rig.teleop.run()
    assert rig.sim.track_speeds_m_per_s() == STOPPED and rig.last_wheel_line() == STOP_LINE


def test_link_loss_stops_disarms_and_waits_for_a_new_key() -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.press("w")
    rig.sim.set_link_up(False)
    rig.run_for(2.0)  # past the 1.5 s link timeout
    status = rig.client.status()
    assert not status.armed and not status.link_up
    assert rig.teleop.link_loss_stops == 1
    rig.sim.set_link_up(True)
    first = len(rig.sim.motion_log)
    rig.run_for(2.0)  # link back, no key: the robot must not resume
    assert rig.client.status().link_up and not rig.client.status().armed
    assert {(e.left_m_per_s, e.right_m_per_s) for e in rig.sim.motion_log[first:]} == {STOPPED}
    assert rig.sim.track_speeds_m_per_s() == STOPPED
    rig.press("w")  # re-armed by the operator
    assert rig.sim.track_speeds_m_per_s() == (S, S)
    assert rig.teleop.link_loss_stops == 1


def test_a_short_gap_does_not_stop_or_count() -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.press("w")
    rig.sim.set_link_up(False)
    rig.run_for(0.7)  # the longest Wi-Fi feedback gap measured
    rig.sim.set_link_up(True)
    rig.run_for(0.5)
    assert rig.sim.track_speeds_m_per_s() == (S, S) and rig.teleop.link_loss_stops == 0


def test_summary_gives_count_and_rate() -> None:
    rig = Rig()
    rig.teleop.link_loss_stops = 3
    rig.teleop.minutes = 2.0
    assert rig.teleop.summary() == "Link-loss stops: 3 in 2.0 min (1.50 per minute)"


def test_csv_records_every_sent_line_and_every_feedback_with_monotonic_times() -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.press("w")
    rig.press(" ")
    rows = rig.rows()
    assert tuple(rows[0]) == CSV_FIELDS
    sent = [row for row in rows if row["event"] == "sent"]
    assert len(sent) == len(rig.sim.host_lines)
    assert [row["line"].encode() + b"\n" for row in sent] == rig.sim.host_lines
    feedback = [row for row in rows if row["event"] == "feedback"]
    assert feedback and all(row["left_m_per_s"] != "" for row in feedback)
    assert any(float(row["left_m_per_s"]) == S for row in sent if row["left_m_per_s"])
    times = [float(row["t_monotonic_s"]) for row in rows]
    assert times == sorted(times)
