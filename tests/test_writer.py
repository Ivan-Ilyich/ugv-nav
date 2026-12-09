"""LinkRecorder: the rows it writes when a send fails or feedback is invalid (no hardware)."""

from __future__ import annotations

import csv
import io

import pytest

from ugv_nav.recording.writer import CSV_FIELDS, LinkRecorder
from ugv_nav.ugv01.protocol import STOP, encode_command
from ugv_nav.ugv01.sim import ManualClock, SimulatedUGV01


def make_recorder() -> tuple[SimulatedUGV01, LinkRecorder, io.StringIO]:
    clock = ManualClock(100.0)
    sim = SimulatedUGV01(clock, echo=False)
    csv_file = io.StringIO()
    return sim, LinkRecorder(sim, csv_file, clock), csv_file


def rows(csv_file: io.StringIO) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(csv_file.getvalue())))


def test_a_failed_send_is_recorded_and_the_error_still_reaches_the_caller() -> None:
    sim, recorder, csv_file = make_recorder()
    sim.set_disconnected(True)
    with pytest.raises(OSError):
        recorder.write_line(encode_command(STOP))
    [row] = rows(csv_file)
    assert row["event"] == "send_failed"
    assert (row["left_m_per_s"], row["right_m_per_s"]) == ("0.0", "0.0")
    assert row["line"] == '{"T":1,"L":0.0,"R":0.0}'


def test_invalid_feedback_is_recorded_as_invalid() -> None:
    sim, recorder, csv_file = make_recorder()
    sim.inject_output(b'{"T":1001,"L":9.0,"R":0.0,"v":12.0}\r\n')  # 9 m/s is not plausible
    assert recorder.read_line(0.0) is not None
    [row] = rows(csv_file)
    assert row["event"] == "invalid_feedback"
    assert tuple(rows(csv_file)[0]) == CSV_FIELDS
