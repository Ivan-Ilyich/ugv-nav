"""Frame checks used by the camera tools (no camera needed)."""

from __future__ import annotations

import pytest

from ugv_nav.sensors.frames import FrameCounter, stamp_problem

START_MS = 1_000_000.0


@pytest.mark.parametrize(
    ("stamp_ms", "now_ms", "problem"),
    [
        (START_MS + 10.0, START_MS + 30.0, None),  # normal: stamped a little before arrival
        (START_MS - 20.0, START_MS + 30.0, None),  # within the start margin
        (START_MS - 5_000.0, START_MS + 30.0, "stale_at_start"),  # from an earlier session
        (START_MS + 2_000.0, START_MS + 30.0, "future_stamped"),  # far ahead of its arrival
        (START_MS + 900.0, START_MS + 30.0, None),  # ahead, but under the 1 s limit
    ],
)
def test_stamp_problem(stamp_ms: float, now_ms: float, problem: str | None) -> None:
    assert stamp_problem(stamp_ms, START_MS, now_ms) == problem


def test_steady_frames_have_no_gaps_or_restarts() -> None:
    counter = FrameCounter()
    for number in range(10):
        counter.add(number, number * 33.3)
    assert counter.take() == {"frames": 10, "gaps": 0, "resets": 0, "max_interval_ms": 33.3}


def test_skipped_frame_numbers_are_counted_as_gaps() -> None:
    counter = FrameCounter()
    for number in (1, 2, 5, 6, 9):  # 3, 4, 7 and 8 missing
        counter.add(number, number * 10.0)
    result = counter.take()
    assert result["gaps"] == 4 and result["resets"] == 0
    assert result["max_interval_ms"] == 30.0


def test_a_counter_restart_is_counted_once_and_is_not_a_gap() -> None:
    counter = FrameCounter()
    for number, stamp_ms in ((7, 0.0), (8, 33.0), (0, 190.0), (1, 223.0)):
        counter.add(number, stamp_ms)
    result = counter.take()
    assert (result["resets"], result["gaps"]) == (1, 0)
    assert result["max_interval_ms"] == 157.0


def test_a_gap_across_two_intervals_is_still_counted() -> None:
    counter = FrameCounter()
    counter.add(1, 0.0)
    counter.add(2, 33.0)
    assert counter.take()["gaps"] == 0
    counter.add(5, 133.0)  # 3 and 4 missing, just after the interval ended
    assert counter.take() == {"frames": 1, "gaps": 2, "resets": 0, "max_interval_ms": 100.0}
