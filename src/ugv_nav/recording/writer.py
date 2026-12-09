"""Session folders and the link CSV.

``LinkRecorder`` wraps a ``Transport``: it passes every line through and writes
one CSV row per line sent and per T:1001 read, stamped with the host monotonic
clock. It originates nothing, so the motors stay behind the client's guard.

CSV columns: ``t_monotonic_s``, ``event`` (``sent``, ``send_failed``,
``feedback``, ``invalid_feedback``), ``left_m_per_s`` and ``right_m_per_s``
(commanded for a sent T:1, measured for feedback, empty otherwise) and ``line``
(the raw JSON).
"""

from __future__ import annotations

import csv
import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final, TextIO

from ugv_nav.ugv01.protocol import (
    BaseFeedback,
    CommandType,
    SourceMode,
    parse_feedback_line,
)

if TYPE_CHECKING:
    from ugv_nav.ugv01.transport import Transport

RECORDINGS_DIR: Final = Path(__file__).resolve().parents[3] / "recordings"
"""``recordings/`` at the repo root: this file is ``src/ugv_nav/recording/writer.py``, three folders down."""
LINK_CSV_NAME: Final = "link.csv"
CSV_FIELDS: Final = ("t_monotonic_s", "event", "left_m_per_s", "right_m_per_s", "line")


def new_session_dir(out_dir: Path, name: str, now: datetime) -> Path:
    """Create and return ``out_dir/<name>_<UTC time>``. Never reuses an earlier session's folder."""
    path = out_dir / f"{name}_{now:%Y%m%dT%H%M%SZ}"
    path.mkdir(parents=True, exist_ok=False)
    return path


def _speeds(line: bytes) -> tuple[float | None, float | None]:
    """L and R of a T:1 line; (None, None) for any other command."""
    message = json.loads(line)
    if message.get("T") == CommandType.SPEED_CTRL:
        return message["L"], message["R"]
    return None, None


class LinkRecorder:
    """A ``Transport`` that records what crossed the link to a CSV, flushed row by row."""

    def __init__(self, inner: Transport, csv_file: TextIO, clock: Callable[[], float]) -> None:
        self._inner = inner
        self._file = csv_file
        self._writer = csv.writer(csv_file)
        self._clock = clock
        self._writer.writerow(CSV_FIELDS)

    @property
    def source_mode(self) -> SourceMode:
        """The wrapped transport's mode."""
        return self._inner.source_mode

    def write_line(self, line: bytes) -> None:
        """Send first and record after, so a recording error can never hold back a STOP."""
        sent_s = self._clock()
        try:
            self._inner.write_line(line)
        except OSError:
            self._row(sent_s, "send_failed", line, *_speeds(line))
            raise
        self._row(sent_s, "sent", line, *_speeds(line))

    def read_line(self, timeout_s: float) -> bytes | None:
        """Return the next board line, recording any T:1001 in it."""
        line = self._inner.read_line(timeout_s)
        if line is not None:
            received_s = self._clock()
            for message in parse_feedback_line(
                line, received_monotonic_s=received_s, source=self.source_mode
            ):
                if isinstance(message, BaseFeedback):
                    event = "feedback" if message.valid else "invalid_feedback"
                    self._row(received_s, event, line, message.left_m_per_s, message.right_m_per_s)
        return line

    def close(self) -> None:
        """Close the wrapped transport. The caller owns the CSV file."""
        self._inner.close()

    def _row(
        self,
        t_s: float,
        event: str,
        line: bytes,
        left: float | None = None,
        right: float | None = None,
    ) -> None:
        raw = line.decode("ascii", "replace").strip()
        self._writer.writerow([f"{t_s:.6f}", event, left, right, raw])
        self._file.flush()
