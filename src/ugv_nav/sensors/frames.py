"""Pure checks on camera frames: which timestamps to trust, and gaps in frame numbers.

The camera tools in ``tools/`` use these. Nothing here imports the camera SDK, so
the checks are tested without a camera.

Timestamps are milliseconds on the host's wall clock (the camera's "global time").
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

START_MARGIN_MS: Final = 50.0
"""A sample stamped up to this much before the session start still counts (clock-mapping error)."""

FUTURE_LIMIT_MS: Final = 1000.0
"""Real samples arrive at most ~20 ms before their stamp; anything 1 s ahead is a bad stamp."""

StampProblem = Literal["stale_at_start", "future_stamped"]


def stamp_problem(stamp_ms: float, session_start_ms: float, now_ms: float) -> StampProblem | None:
    """Why a sample's timestamp cannot be trusted, or None if it can.

    ``stale_at_start``: stamped before the session started. After a restart the
    IMU first delivers samples from earlier sessions.
    ``future_stamped``: stamped more than ``FUTURE_LIMIT_MS`` after it arrived.
    """
    if stamp_ms < session_start_ms - START_MARGIN_MS:
        return "stale_at_start"
    if stamp_ms > now_ms + FUTURE_LIMIT_MS:
        return "future_stamped"
    return None


@dataclass
class FrameCounter:
    """Counts frames, missing frame numbers, counter restarts and the longest gap.

    Feed it each frame's number and timestamp in arrival order. ``take()`` returns the
    counts since the last ``take()`` and starts a new interval. The last frame is kept,
    so a gap that spans two intervals is still counted.
    """

    frames: int = 0
    missing: int = 0
    """Frame numbers skipped: 5 then 8 means 6 and 7 are missing."""
    restarts: int = 0
    """Times the frame number did not go up (the camera restarted its counter)."""
    longest_interval_ms: float = 0.0
    last_number: int | None = None
    last_stamp_ms: float | None = None

    def add(self, number: int, stamp_ms: float) -> None:
        """Count one frame."""
        if self.last_number is not None:
            step = number - self.last_number
            if step > 1:
                self.missing += step - 1
            elif step <= 0:
                self.restarts += 1
        if self.last_stamp_ms is not None:
            self.longest_interval_ms = max(self.longest_interval_ms, stamp_ms - self.last_stamp_ms)
        self.frames += 1
        self.last_number, self.last_stamp_ms = number, stamp_ms

    def take(self) -> dict[str, float]:
        """The counts since the last ``take()``; then start counting again."""
        out = {
            "frames": self.frames,
            "gaps": self.missing,
            "resets": self.restarts,
            "max_interval_ms": round(self.longest_interval_ms, 1),
        }
        self.frames = self.missing = self.restarts = 0
        self.longest_interval_ms = 0.0
        return out
