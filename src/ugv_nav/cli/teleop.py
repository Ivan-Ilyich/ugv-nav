"""Drive the UGV01 from the keyboard over Wi-Fi, and record the link. THIS MOVES THE MOTORS.

Run it on the Jetson, in an SSH terminal:

    cd ~/ugv-nav
    PYTHONPATH=src .venv/bin/python -m ugv_nav.cli.teleop --http <board address>

Keys: arrows or WASD drive (forward, back, turn left or right in place), space
stops, q quits. A drive key keeps the robot going until another key; a stop of
any kind (space, link loss) clears it. Motion goes only through ``UGV01Client``,
so the speed cap (0.10 m/s), the 0.5 s command lease and the 1.5 s link timeout
all apply. After a stop the robot moves again only on a new drive key, which
re-arms the client.

Every line sent and every T:1001 read goes to ``recordings/teleop_<UTC>/link.csv``.
At exit it prints how many link-loss stops there were, and how many per minute.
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
from ugv_nav.ugv01.client import ClientConfig, UGV01Client
from ugv_nav.ugv01.guard import StopReason
from ugv_nav.ugv01.protocol import DEFAULT_SPEED_CAP_M_PER_S
from ugv_nav.ugv01.transport import HttpTransport

CLIENT_CONFIG: Final = ClientConfig(speed_cap_m_per_s=DEFAULT_SPEED_CAP_M_PER_S)
DEFAULT_SPEED_M_PER_S: Final = 0.05
"""The speed tested on the floor so far; the stop distance at the 0.10 m/s cap is not measured yet."""

TICK_S: Final = 0.01
"""Loop period: how long each wait for a key lasts. The client itself writes at most every 0.1 s."""

FINAL_STOP_S: Final = 1.5
"""How long the exit path keeps ticking, so a STOP lost to a Wi-Fi hiccup is resent."""

ARROWS: Final = {"\x1b[A": "w", "\x1b[B": "s", "\x1b[D": "a", "\x1b[C": "d"}
"""Arrow keys as the terminal sends them, mapped to the WASD key with the same job."""

HELP: Final = """\
UGV01 keyboard teleop. THIS MOVES THE MOTORS. Before driving:
  - robot on the floor (never a desk), with room around it;
  - no browser tab open on the board's web page: it resends its last T:1 every 1.5 s;
  - hand on the power switch: the firmware has no latched emergency stop.
Left/right turning is not yet confirmed on the robot.
Keys: arrows or WASD drive, space stops, q quits (Ctrl+C also stops)."""


def keys_in(text: str) -> list[str]:
    """Split what the terminal sent into keys: arrows become w/a/s/d, letters are lower-cased."""
    keys: list[str] = []
    index = 0
    while index < len(text):
        arrow = text[index : index + 3]
        if arrow in ARROWS:
            keys.append(ARROWS[arrow])
            index += 3
        else:
            keys.append(text[index].lower())
            index += 1
    return keys


def checked_speed(speed_m_per_s: float) -> float:
    """Return ``speed_m_per_s`` if it is in (0, cap]; raise ValueError otherwise."""
    if not 0.0 < speed_m_per_s <= DEFAULT_SPEED_CAP_M_PER_S:
        raise ValueError(f"speed must be in (0, {DEFAULT_SPEED_CAP_M_PER_S}] m/s, got {speed_m_per_s!r}")
    return speed_m_per_s


def speed_arg(text: str) -> float:
    """argparse type for ``--speed``."""
    try:
        return checked_speed(float(text))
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
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``read_keys(timeout_s)`` waits up to ``timeout_s`` and returns what was typed ("" if nothing)."""
        self._client = client
        self._read_keys = read_keys
        self._drive_keys = drive_keys(checked_speed(speed_m_per_s))
        self._sleep = sleep
        self._clock = clock
        self._target: tuple[float, float] | None = None
        """Track speeds the operator asked for, or None while stopped."""
        self.link_loss_stops = 0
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
        for key in keys_in(self._read_keys(TICK_S)):
            if key == "q":
                return False
            if key == " ":
                self._stop()
            elif key in self._drive_keys:
                self._drive(self._drive_keys[key])
        if self._target is not None:
            self._client.send_wheel_speeds(*self._target)  # renews the 0.5 s lease
        status = self._client.tick()
        if self._target is not None and not status.armed:
            self._target = None  # never resume on its own: the next drive key re-arms
            if status.stop_reason is StopReason.LINK_LOST:
                self.link_loss_stops += 1
                print(f"Link lost: stopped ({self.link_loss_stops} so far). Press a drive key to go on.")
            else:
                print(f"Stopped: {status.stop_reason}. Press a drive key to go on.")
        return True

    def summary(self) -> str:
        """The link-loss count and rate, for the exit message."""
        rate = self.link_loss_stops / self.minutes if self.minutes > 0 else 0.0
        return f"Link-loss stops: {self.link_loss_stops} in {self.minutes:.1f} min ({rate:.2f} per minute)"

    def _drive(self, speeds: tuple[float, float]) -> None:
        if not self._client.arm():
            print("Not driving: no fresh feedback from the board.")
            return
        self._target = speeds
        self._client.send_wheel_speeds(*speeds)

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
    parser.add_argument("--out-dir", type=Path, default=RECORDINGS_DIR, help="where the session folder goes")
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
        client = UGV01Client(LinkRecorder(HttpTransport(args.http), csv_file, time.monotonic), CLIENT_CONFIG)
        teleop = Teleop(client, read_keys=read_keys, speed_m_per_s=args.speed)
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
