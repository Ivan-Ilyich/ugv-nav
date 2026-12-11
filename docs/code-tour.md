# Code tour

A reading order for the code, with the one idea to take from each file. About
two hours with the tests open beside the code. The picture of how the parts fit
is in [architecture.md](architecture.md).

## Reading order

### 1. `src/ugv_nav/ugv01/protocol.py`: what goes over the wire

- Commands are one JSON object per line, for example `{"T":1,"L":0.05,"R":0.05}`
  (left and right track speed in m/s). The allowed `T` codes are listed in
  `CommandType`; only those can be sent.
- `encode_command()` refuses a speed above the cap instead of clamping it. A
  wrong number is a bug, and a bug should stop the robot, not drive it slower.
- `parse_feedback_line()` pulls JSON out of any text and never raises, because
  the board mixes JSON with debug text.
- Units are in the names: `_m_per_s`, `_s`, `_deg`, `_v`.

Tests: `tests/test_protocol.py`.

### 2. `src/ugv_nav/ugv01/guard.py`: the safety rules, with no I/O

- `MotionGuard` holds at most one command, valid for 0.5 s (the lease). After
  that it outputs STOP.
- Every way of stopping disarms it, and drops the command. Moving again needs
  `arm()` and a new command, so an old command can never come back.
- It never reads a clock: the caller passes `now_s`. That is why the tests can
  check exact timings without waiting.

Tests: `tests/test_guard.py`. Read these next to the code; they are the rules
written as examples.

### 3. `src/ugv_nav/ugv01/transport.py`: the only part that touches the robot

- `Transport` is an interface (a `Protocol` class): write a line, read a line,
  close.
- `HttpTransport` turns each line into one HTTP GET to the board over Wi-Fi,
  with a 0.2 s timeout. Two failed requests (0.4 s) still fit inside the 0.5 s
  lease.
- `SerialTransport` is the USB route. It is written and tested but not used on
  the robot, because the mount covers the Jetson's pins.

Tests: `tests/test_transport.py`, `tests/test_http_transport.py`.

### 4. `src/ugv_nav/ugv01/sim.py`: a fake board

- `SimulatedUGV01` has the same interface as a transport, and behaves like the
  real firmware in the ways the code depends on, including the 3 s heartbeat.
- `ManualClock` is a clock the tests move by hand.

### 5. `src/ugv_nav/ugv01/client.py`: the loop that joins them

- `tick()` does four things: read feedback, check the link (no valid feedback
  for 1.5 s means the link is down), ask the guard what to send, send it at most
  10 times a second.
- A transport error is recorded, never raised. The link is judged only by
  whether feedback keeps arriving.
- When the link comes back, it sends STOP at once, because stops sent during the
  outage never arrived.

Tests: `tests/test_client_sim.py` runs the client against the fake board.

### 6. `src/ugv_nav/recording/writer.py`: the log

- `LinkRecorder` wraps a transport. It passes every line through and writes a
  CSV row for each. It sends first and records after, so a disk problem can
  never hold back a STOP.

### 7. `src/ugv_nav/cli/teleop.py`: keyboard driving

- `Teleop.step()` runs every 10 ms: read keys, renew the lease while a drive key
  is held, stop when no drive key arrives for 1.0 s.
- After a stop the operator did not ask for, drive keys are ignored until `r`.
  So a held key cannot restart the robot by itself.
- `main()` sets up the terminal, the transport, the recorder and the client.
  `read_keys` and `clock` are passed in, so the tests drive it with fake keys.

Tests: `tests/test_teleop.py`.

### 8. `tools/`: scripts run by hand on the Jetson

- `ugv01_probe.py`: read-only check of the board.
- `ugv01_drive_check.py`: the three timed stops of 6 November. It records
  with the same `LinkRecorder` as teleop, and ends with the same
  `stop_and_resend()` from `client.py`.
- `realsense_check.py`, `jetson_soak.py`: camera checks. The parts that need no
  camera (which timestamps to trust, counting missing frames) are in
  `src/ugv_nav/sensors/frames.py`, tested in `tests/test_frames.py`.

## Patterns used throughout

- **Time is passed in.** Nothing reads the clock directly except at the top
  (`main()`). This makes timing testable.
- **Frozen dataclasses** for data (`TrackSpeedCommand`, `BaseFeedback`,
  `ClientConfig`). Limits are checked in `__post_init__`, so a bad config fails
  at start, not halfway through a drive.
- **Reject, don't fix.** A bad command or reading is refused, not clamped or
  guessed.
- **Strict types.** `mypy --strict` passes on `src/`, `tests/` and the two robot
  tools.

## Questions a reviewer may ask

- *Why HTTP and not serial?* The printed mount covers the Jetson's pin header,
  so the link to the board is Wi-Fi. HTTP is the board's own Wi-Fi interface.
- *Why a lease?* If the host stops sending (crash, bug, lost Wi-Fi), the robot
  stops within 0.5 s without anyone having to notice.
- *What if Wi-Fi is lost?* The host cannot reach the board, so the board's own
  3 s heartbeat stops the tracks. Measured: 3.26 s.
- *Why no ROS?* One small robot and one developer. Plain Python is faster to set
  up, test and explain. ROS 2 would cost weeks for nothing a reviewer can see.
- *How do you know the tests test anything?* Each stop rule in the table in
  [architecture.md](architecture.md) has tests that check it against the fake
  board. Two drive-check tests could never fail and were fixed (commit
  `bc1b7f7`).
- *What is not done?* Teleop on the robot, a turn, stop distance, camera
  recording, perception and navigation. See [results](results.md).
