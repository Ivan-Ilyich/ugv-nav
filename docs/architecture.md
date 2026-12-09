# Architecture

How the code is built today, and how a key press becomes a motor command.
Plain Python, no ROS. Planned modules are listed in `CLAUDE.md`.

## The parts

```mermaid
flowchart LR
    K[Keyboard over SSH] --> T[Teleop<br>cli/teleop.py]
    T --> C[UGV01Client<br>ugv01/client.py]
    C --> G[MotionGuard<br>ugv01/guard.py]
    C --> P[protocol<br>ugv01/protocol.py]
    C --> R[LinkRecorder<br>recording/writer.py]
    R --> H[HttpTransport<br>ugv01/transport.py]
    H -- "HTTP GET over Wi-Fi" --> B[UGV01 board]
    R --> CSV[(link.csv)]
    S[SimulatedUGV01<br>ugv01/sim.py] -. "stands in for the board in tests" .- H
```

| Module | Job | Touches hardware? |
| --- | --- | --- |
| `ugv01/protocol.py` | Turns commands into JSON lines and board replies into typed data. Never raises on bad input. | No |
| `ugv01/guard.py` | Decides what the robot may do *now*: one command with a 0.5 s lease, or stop. | No |
| `ugv01/client.py` | The loop: read feedback, check the link, send the guard's output at 10 Hz. | No, only through a transport |
| `ugv01/transport.py` | The link to the board: `HttpTransport` (Wi-Fi, used) and `SerialTransport` (USB, not tried on the robot). | Yes |
| `ugv01/sim.py` | A fake board with the same interface, for tests. | No |
| `recording/writer.py` | Wraps a transport and writes every line sent and every feedback read to a CSV. | No |
| `cli/teleop.py` | Keyboard driving. | Through the client |

All modules except the transports are plain functions or classes with no I/O.
Time is passed in from outside, so tests can control the clock and never sleep.

## One drive key, step by step

1. The operator holds `w`. `Teleop.step()` reads the key every 10 ms.
2. It calls `client.arm()`, which only succeeds if fresh feedback shows the link
   is up, then `client.send_wheel_speeds(0.05, 0.05)`.
3. The client hands the command to `MotionGuard.submit()`. The guard checks the
   speed cap (0.10 m/s) and holds the command for 0.5 s (its lease).
4. On each `client.tick()`, the client asks the guard for its output and sends
   it as `{"T":1,"L":0.05,"R":0.05}`, at most once per 0.1 s. It also asks for
   feedback with `{"T":130}`.
5. `HttpTransport` turns each line into one HTTP GET. The board's reply (track
   speeds, battery voltage, tilt) comes back as the response.
6. `LinkRecorder` writes both to `link.csv` on the way through.
7. While the key is held, teleop renews the lease. When it is let go, the robot
   stops after 1.0 s.

## How the robot stops

Several layers, so that no single failure leaves the robot driving:

| What goes wrong | What stops the robot | Where |
| --- | --- | --- |
| Operator presses space or q | `client.stop()` sends STOP at once | `teleop.py`, `client.py` |
| No drive key for 1.0 s (for example a frozen SSH session) | Teleop stops | `teleop.py` |
| Host stops sending new commands | The 0.5 s lease runs out and the client sends STOP | `guard.py` |
| No valid feedback for 1.5 s (Wi-Fi trouble) | The client marks the link down, stops and disarms | `client.py` |
| A command is invalid (too fast, not a number) | Rejected, not clamped, and the guard disarms | `guard.py`, `protocol.py` |
| The clock goes backwards | Treated as a fault: stop and disarm | `guard.py`, `client.py` |
| The host crashes or Wi-Fi is gone | The board's own 3 s timeout (heartbeat) stops the tracks | Firmware |

After any stop the operator did not ask for, the robot stays stopped until the
operator presses `r` to re-arm. An old command can never come back by itself.

Measured on the real robot (6 November 2026, one trial each): host stop and
lease stop both took 0.26 s; the board's heartbeat took 3.26 s. See
[results](results.md).

## Tests

Every module above has tests in `tests/`. They run against the simulated board
or small fakes, so no robot is needed: `uv run pytest -q`. GitHub runs them,
with mypy and ruff, on every push.
