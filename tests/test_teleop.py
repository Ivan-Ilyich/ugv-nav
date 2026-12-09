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
KEY_TIMEOUT_S = teleop.DEFAULT_KEY_TIMEOUT_S
KEY_REPEAT_S = 0.05  # a held key arrives again about this often


class Rig:
    """Teleop, client, recorder and simulated board on one manual clock, with scripted keys."""

    def __init__(self, speed_m_per_s: float = S, key_timeout_s: float = KEY_TIMEOUT_S) -> None:
        self.clock = ManualClock(100.0)
        self.sim = SimulatedUGV01(self.clock, echo=False)  # HTTP has no echo
        self.csv = io.StringIO()
        recorder = LinkRecorder(self.sim, self.csv, self.clock)
        self.client = UGV01Client(recorder, teleop.CLIENT_CONFIG, clock=self.clock)
        self.keys: list[str] = []
        self.teleop = teleop.Teleop(
            self.client,
            read_keys=self.read_keys,
            speed_m_per_s=speed_m_per_s,
            key_timeout_s=key_timeout_s,
            sleep=self.sleep,
            clock=self.clock,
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

    def hold(self, key: str, duration_s: float) -> None:
        """Keep ``key`` arriving for ``duration_s``, as a held key does."""
        end_s = self.clock() + duration_s
        while self.clock() < end_s:
            self.keys.append(key)
            self.run_for(KEY_REPEAT_S)

    def run_for(self, duration_s: float) -> None:
        end_s = self.clock() + duration_s
        while self.clock() < end_s:
            assert self.teleop.step()

    def last_track_line(self) -> bytes:
        return [line for line in self.sim.host_lines if line != POLL_LINE][-1]

    def speeds_received(self) -> set[tuple[float, float]]:
        """Every pair of track speeds the board was ever sent."""
        return {(event.left_m_per_s, event.right_m_per_s) for event in self.sim.motion_log}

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
    rig.press(key, then_s=0.8)  # longer than the 0.5 s lease: the loop keeps renewing it
    assert rig.sim.track_speeds_m_per_s() == speeds


def test_every_command_sent_is_within_the_cap_and_other_keys_do_nothing() -> None:
    rig = Rig(speed_m_per_s=DEFAULT_SPEED_CAP_M_PER_S)
    rig.run_for(0.3)
    rig.press("x")
    rig.press("1")
    assert rig.speeds_received() == {STOPPED}  # only the client's stops
    for key in "wasd":
        rig.press(key)
    speeds = [
        abs(v) for event in rig.sim.motion_log for v in (event.left_m_per_s, event.right_m_per_s)
    ]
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
    assert rig.last_track_line() == STOP_LINE
    assert not rig.client.status().armed


def test_ctrl_c_stops() -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.press("w")
    rig.keys.append(CTRL_C)
    rig.teleop.run()
    assert rig.sim.track_speeds_m_per_s() == STOPPED and rig.last_track_line() == STOP_LINE


def stopped_by_link_loss_with_the_key_held() -> Rig:
    """Drive, lose the link past the 1.5 s timeout, get it back; the drive key is held throughout."""
    rig = Rig()
    rig.run_for(0.3)
    rig.press("w")
    rig.sim.set_link_up(False)
    rig.hold("w", 2.0)
    status = rig.client.status()
    assert not status.armed and not status.link_up
    rig.sim.set_link_up(True)
    rig.hold("w", 2.0)
    assert rig.client.status().link_up
    return rig


def speeds_received_since(rig: Rig, index: int) -> set[tuple[float, float]]:
    return {(event.left_m_per_s, event.right_m_per_s) for event in rig.sim.motion_log[index:]}


def test_a_held_key_through_a_link_loss_and_recovery_does_not_move_the_robot(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.press("w")
    rig.sim.set_link_up(False)
    rig.hold("w", 2.0)  # past the 1.5 s link timeout
    assert rig.teleop.unwanted_stops == {"link_lost": 1}
    first = len(rig.sim.motion_log)
    rig.sim.set_link_up(True)
    rig.hold("w", 3.0)  # link back, key still held
    assert rig.client.status().link_up and not rig.client.status().armed
    assert speeds_received_since(rig, first) == {STOPPED}
    assert rig.sim.track_speeds_m_per_s() == STOPPED
    assert rig.teleop.unwanted_stops == {"link_lost": 1}
    assert capsys.readouterr().out.splitlines() == [
        "Stopped: link lost. Press r to re-arm."
    ]  # one line only


def test_r_then_a_drive_key_moves_again() -> None:
    rig = stopped_by_link_loss_with_the_key_held()
    rig.press("r")
    rig.press("w")
    assert rig.sim.track_speeds_m_per_s() == (S, S)
    assert rig.teleop.unwanted_stops == {"link_lost": 1}


def test_r_alone_does_not_move_the_robot() -> None:
    rig = stopped_by_link_loss_with_the_key_held()
    first = len(rig.sim.motion_log)
    rig.press("r", then_s=2.0)
    assert speeds_received_since(rig, first) <= {STOPPED}
    assert rig.sim.track_speeds_m_per_s() == STOPPED


def test_r_while_the_link_is_down_does_not_re_arm() -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.press("w")
    rig.sim.set_link_up(False)
    rig.hold("w", 2.0)
    rig.hold("r", 0.5)  # no fresh feedback: refused
    first = len(rig.sim.motion_log)
    rig.sim.set_link_up(True)
    rig.hold("w", 2.0)
    assert speeds_received_since(rig, first) == {STOPPED}


def test_a_drive_key_pressed_with_no_link_needs_r_once_the_link_is_back() -> None:
    rig = Rig()
    rig.sim.set_link_up(False)
    rig.hold("w", 1.0)  # refused: the board has sent nothing yet
    rig.sim.set_link_up(True)
    rig.hold("w", 1.0)
    assert rig.speeds_received() == {STOPPED} and not rig.teleop.unwanted_stops
    rig.press("r")
    rig.press("w")
    assert rig.sim.track_speeds_m_per_s() == (S, S)


def test_a_short_gap_does_not_stop_or_count() -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.press("w")
    rig.sim.set_link_up(False)
    rig.hold("w", 0.7)  # the longest Wi-Fi feedback gap measured
    rig.sim.set_link_up(True)
    rig.hold("w", 0.5)
    assert rig.sim.track_speeds_m_per_s() == (S, S) and not rig.teleop.unwanted_stops


def test_no_drive_key_for_the_timeout_stops_the_robot() -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.press("w", then_s=0.9)
    assert rig.sim.track_speeds_m_per_s() == (S, S)  # still inside the 1.0 s
    rig.run_for(0.2)
    assert rig.sim.track_speeds_m_per_s() == STOPPED and rig.last_track_line() == STOP_LINE
    assert not rig.client.status().armed
    assert not rig.teleop.unwanted_stops  # a normal stop: not counted
    rig.run_for(2.0)
    assert rig.sim.track_speeds_m_per_s() == STOPPED  # and it stays stopped
    rig.press("w")  # no r needed
    assert rig.sim.track_speeds_m_per_s() == (S, S)


def test_a_frozen_input_stops_the_robot() -> None:
    """A frozen SSH session sends no more bytes and no end of input: the held key just stops arriving."""
    rig = Rig()
    rig.run_for(0.3)
    rig.hold("w", 3.0)
    assert rig.sim.track_speeds_m_per_s() == (S, S)  # a held key drives on past the timeout
    frozen_s = rig.clock()
    rig.run_for(KEY_TIMEOUT_S + 0.5)
    assert rig.sim.track_speeds_m_per_s() == STOPPED and rig.last_track_line() == STOP_LINE
    stop_s = next(event.time_s for event in rig.sim.motion_log if event.time_s > frozen_s)
    assert stop_s - frozen_s <= KEY_TIMEOUT_S + KEY_REPEAT_S


def test_a_key_that_does_not_drive_does_not_keep_the_robot_going() -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.press("w", then_s=0.1)
    rig.hold("x", KEY_TIMEOUT_S + 0.2)
    assert rig.sim.track_speeds_m_per_s() == STOPPED


def test_the_key_timeout_can_be_set() -> None:
    rig = Rig(key_timeout_s=0.3)
    rig.run_for(0.3)
    rig.press("w", then_s=0.2)
    assert rig.sim.track_speeds_m_per_s() == (S, S)
    rig.run_for(0.2)
    assert rig.sim.track_speeds_m_per_s() == STOPPED


@pytest.mark.parametrize("key_timeout_s", [0.0, -1.0, 5.1, float("nan")])
def test_a_key_timeout_outside_its_range_is_refused(key_timeout_s: float) -> None:
    with pytest.raises(ValueError):
        Rig(key_timeout_s=key_timeout_s)


@pytest.mark.parametrize(
    "sequence",
    [
        "\x1b[1;2A",  # Shift+Up, Down, Right, Left
        "\x1b[1;2B",
        "\x1b[1;2C",
        "\x1b[1;2D",
        "\x1b[1;5A",  # Ctrl+Up
        "\x1b[1;3D",  # Alt+Left
        "\x1b\x1b[A",  # Alt+Up on some terminals
        "\x1bOP",  # F1 to F4
        "\x1bOQ",
        "\x1bOR",
        "\x1bOS",
        "\x1b[15~",  # F5, F6, F12
        "\x1b[17~",
        "\x1b[24~",
        "\x1b[[A",  # F1 on the Linux console
        "\x1b[3~",  # Delete, Home, End
        "\x1b[H",
        "\x1b[F",
        "\x1bw",  # Alt+w, Alt+d
        "\x1bd",
    ],
)
def test_shift_arrows_function_keys_and_other_escape_sequences_do_nothing(sequence: str) -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.press(sequence)
    assert rig.speeds_received() == {STOPPED} and not rig.client.status().armed


def test_an_escape_sequence_split_across_two_reads_does_nothing() -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.keys += ["\x1b[1;2", "A"]  # Shift+Up, cut by the read buffer
    rig.run_for(0.5)
    assert rig.speeds_received() == {STOPPED}


def test_a_lone_escape_does_not_swallow_the_next_key() -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.keys += ["\x1b", "", "w"]  # Esc, a quiet read, then a drive key
    rig.run_for(0.5)
    assert rig.sim.track_speeds_m_per_s() == (S, S)


@pytest.mark.parametrize("typed", ["\x1b ", "\x1b[ ", "\x1b[1;2A "])
def test_space_stops_even_right_after_an_escape(typed: str) -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.press("w", then_s=0.2)
    rig.press(typed, then_s=0.2)
    assert rig.sim.track_speeds_m_per_s() == STOPPED and rig.last_track_line() == STOP_LINE


def test_a_lease_stop_counts_as_an_unwanted_stop() -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.press("w", then_s=0.2)
    rig.clock.advance(0.6)  # the loop stalls for longer than the 0.5 s lease
    rig.run_for(0.05)
    assert rig.sim.track_speeds_m_per_s() == STOPPED and rig.last_track_line() == STOP_LINE
    assert rig.teleop.unwanted_stops == {"lease_expired": 1}
    rig.hold("w", 1.0)
    assert rig.sim.track_speeds_m_per_s() == STOPPED  # a held key does not restart it


def test_a_key_held_through_a_stall_does_not_hide_the_expired_lease() -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.hold("w", 0.3)
    rig.clock.advance(0.6)  # the loop stalls for longer than the 0.5 s lease
    rig.hold("w", 1.0)  # the key was held all along: the next read already has it
    assert rig.sim.track_speeds_m_per_s() == STOPPED and rig.last_track_line() == STOP_LINE
    assert rig.teleop.unwanted_stops == {"lease_expired": 1}
    rig.press("r")
    rig.press("w")
    assert rig.sim.track_speeds_m_per_s() == (S, S)


def test_space_and_q_are_not_unwanted_stops() -> None:
    rig = Rig()
    rig.run_for(0.3)
    rig.press("w")
    rig.press(" ")
    rig.press("w")
    rig.keys.append("q")
    rig.teleop.run()
    assert not rig.teleop.unwanted_stops
    assert (
        rig.teleop.summary()
        == f"Unwanted stops: 0 in {rig.teleop.minutes:.1f} min (0.00 per minute)"
    )


def test_summary_gives_count_rate_and_reasons() -> None:
    rig = Rig()
    rig.teleop.unwanted_stops.update(link_lost=2, lease_expired=1)
    rig.teleop.minutes = 2.0
    assert (
        rig.teleop.summary()
        == "Unwanted stops: 3 in 2.0 min (1.50 per minute): lease_expired 1, link_lost 2"
    )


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


def test_run_sets_the_session_length_in_minutes() -> None:
    rig = Rig()
    rig.keys = [""] * 6000 + ["q"]  # 6000 quiet reads of 0.01 s each: one minute
    rig.teleop.run()
    assert rig.teleop.minutes == pytest.approx(1.0, abs=0.01)
