# UGV Nav

[![CI](https://github.com/Ivan-Ilyich/ugv-nav/actions/workflows/ci.yml/badge.svg)](https://github.com/Ivan-Ilyich/ugv-nav/actions/workflows/ci.yml)

Author: Christos Natsios

<img src="docs/images/robot.jpg" alt="The UGV01 robot with the Jetson, power bank and RealSense camera mounted" width="400">

From bottom to top: the tracked base, the power bank in the printed tray, the Jetson
in its case, and the D435i camera on a clamp arm.

Python code that drives a small tracked robot (a Waveshare UGV01) over Wi-Fi and
makes sure it stops when something goes wrong. It is the first part of a
self-driving robot project, described [further down](#the-goal). The tests need
no robot: `uv run pytest -q`.

## What exists today (2 December 2026)

- **An adapter for the robot's controller board** (`src/ugv_nav/ugv01/`,
  [protocol notes](docs/ugv01-protocol.md)). It caps the speed, lets every command
  expire after 0.5 s (its lease), makes a stop always win, and needs an explicit
  re-arm before the robot moves again. It reaches the board over Wi-Fi (HTTP); a
  serial route is written but not tried on the robot. A simulated board stands in
  for the robot in the tests.
- **Driving from the keyboard (teleop)**, with every command and reply recorded
  to a CSV. The robot stops when no drive key has arrived for 1.0 s. After a
  stop the operator did not ask for (link loss, an expired lease, a fault), it
  stays stopped until the operator re-arms it with a key. Written and tested in
  the simulator; not yet run on the robot.
- **One drive on the real robot**, on the floor, straight ahead at 0.05 m/s
  (6 November, [results](docs/hardware.md#first-guarded-drive-6-november-2026)).
  The drive ran, and three ways of stopping were timed, one trial each:

  | What stopped the tracks | Time until the speed reading was still |
  | --- | --- |
  | The host sent a stop | 0.26 s to the first still reading. The tool printed 1.33 s, because two stray readings came later; nothing was seen to move |
  | The command's lease ran out, so the client sent a stop | 0.26 s |
  | The host went silent, so only the board's own 3 s timeout (its heartbeat) could act | 3.26 s after the last command |

  0.78 % of the Wi-Fi requests failed; one aborted a step safely.
- **Camera checks.** The D435i streams colour, depth and motion (IMU) data on the
  Jetson. A 20-minute streaming test held 30 fps with no lost frames at ~50 °C and
  ~5 W ([results](docs/hardware.md#soak-test-2-october-2026)). The camera tools are
  bench scripts without tests. The camera is now mounted on the robot with a clamp
  arm, but not yet recorded while driving.
- **Power on the robot.** The Jetson now runs from the UGREEN PB205 power bank, so
  the robot has no cable to the wall. The bank's voltage and runtime are not
  measured yet.
- **Not yet:** teleop on the robot, a turn, a stop distance, the 0.10 m/s speed, a
  real Wi-Fi loss, camera recording, perception, navigation, and the power bank's
  runtime. Everything changed since the 6 November drive (the 1.5 s link
  rule, the 0.2 s request timeout, teleop) is tested in simulation only.
- **Next:** one teleop drive on the floor, with a turn and a recorded log.
  Everything else comes after.

## Run the tests

Python 3.12 and [uv](https://docs.astral.sh/uv/), with the pinned `uv.lock`:

    uv run pytest -q     # 257 tests, all against the simulated board or fakes
    uv run mypy          # strict; covers src/, tests/ and the two robot tools
    uv run ruff check .
    uv run ruff format --check .

GitHub runs the same four checks on every push.

## Where things are

- `src/ugv_nav/ugv01/`: the adapter and the simulated board.
- `src/ugv_nav/cli/teleop.py`: keyboard driving over Wi-Fi. Run it on the Jetson
  in an SSH terminal: `PYTHONPATH=src .venv/bin/python -m ugv_nav.cli.teleop
  --http <board address>`. Hold an arrow or WASD key to drive, space stops, q
  quits. Letting go stops the robot after 1.0 s, and the next drive key goes
  again. After a stop you did not ask for (link loss, an expired lease, a fault)
  the drive keys do nothing until you press r to re-arm. It writes
  `recordings/teleop_<UTC>/link.csv` and prints how many stops per minute the
  operator did not ask for.
- `tools/ugv01_probe.py`: read-only check of the board over Wi-Fi (`--http`); the
  serial route (`--port`) has not been tried on the robot.
- `tools/ugv01_drive_check.py`: the three timed stops, each after a typed
  confirmation.
- `tools/realsense_check.py`, `tools/jetson_soak.py`: camera check and streaming
  test. Bench scripts for the Jetson; their frame checks
  (`src/ugv_nav/sensors/frames.py`) are tested, the camera code itself is not.
  The mount scripts in `hardware/` have no tests.

Plain Python, no ROS; the planned modules are in [CLAUDE.md](CLAUDE.md). Raw data,
weights and credentials stay out of git.

## The goal

A small tracked robot that drives itself to a goal in a measured, supervised area
(first a room, then a balcony), avoids obstacles and no-go regions, and stops on
command or when control or sensor input is lost. It uses geometry only (camera
depth, track speeds, gyro): no machine learning. Driving to a goal is not built
yet.

## Future work

The classical robot is meant to be the baseline for a later MSc project. That
project would add one learned component, for example deciding from the camera
image which ground the robot can drive on, and measure whether it beats the
geometry-only version on the same routes. None of it is in this repo.

## Hardware

Waveshare UGV01 tracked robot (stock controller and drivetrain), NVIDIA Jetson Orin
Nano Super 8 GB, RealSense D435i camera, UGREEN PB205 power bank (powers the
Jetson) and a printed mount modelled in Python
([`hardware/jetson-bank-mount/`](hardware/jetson-bank-mount/)). Development on a
MacBook Pro M4 (48 GB); the Jetson is flashed from a ThinkPad P50 (Ubuntu).

## More

[Architecture](docs/architecture.md), [setup](docs/setup.md), [results](docs/results.md),
[code tour](docs/code-tour.md), [log](docs/log.md), [hardware results](docs/hardware.md), [plan](docs/plan.md),
[code reuse](docs/reuse.md), [conventions](AGENTS.md), [decisions](CLAUDE.md).
A personal project, developed with an AI coding assistant. MIT licence ([LICENSE](LICENSE)).
