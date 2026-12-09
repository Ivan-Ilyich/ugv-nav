# UGV Nav — project notes for Claude

Read this first. More detail: `README.md` (overview and status), `docs/hardware.md`
(measurements), `docs/ugv01-protocol.md` (robot controller), `docs/plan.md` (later
stages and future work), `docs/log.md` (history), `AGENTS.md` (coding rules).

## What we're building

A small ground robot (Waveshare UGV01, Jetson Orin Nano, RealSense D435i) that
drives itself to a goal in a defined area, avoiding obstacles and no-go regions.
This repo is the **classical (geometry-only) robot, with no ML** (decided 9 Dec
2026): ML is kept for a later MSc project that would compare one learned part
(for example visual traversability) against it. Test area: my room, then my
balcony.

## How we work (decided 30 September 2026)

- **Progress over paperwork.** Do the small step, record it in a few lines, move
  on. Build only what the next result needs.
- **Keep everything simple (decided 6 Nov 2026).** Commits, comments, docs,
  reports and code: plain language, short sentences, no jargon unless it is
  the right word and nothing simpler exists. No over-analysis, no extra
  concepts, no edge cases nobody asked about, unless there is an obvious and
  good reason, and then say the reason in one line. A report to the owner
  should fit on one screen: what was done, what was found, what is next.
  Reviewers at Hull will read this repo; write for them.
- Where `AGENTS.md` or `docs/plan.md` are more cautious, **this file wins**.
- **Purpose:** the repo is evidence of Python programming for an MSc application
  (University of Hull). A reviewer may ask the owner to explain the code. Keep it
  readable, tested and honestly described.
- `~/dev/amp` (AMP, the project this one grew out of) is a **read-only
  reference**; its documents are history, not rules.
- **Privacy:** machine access (IPs, hostnames, users, SSH key paths) is in
  `CLAUDE.local.md`. Keep it out of tracked files, commits and PRs, together with
  credentials, MACs, serials, private messages, purchase documents and the AMP
  vault; commit only sanitized summaries.
- Commit finished work in small logical commits; don't push unless asked. Raw
  recordings, datasets and weights stay out of git.
- **End of every task (decided 2 Oct 2026):** check `git diff --check`, secrets and
  untracked files; update "Next steps" and the vault (below); say whether it is a
  good moment to `/clear` (it is when nothing needed exists only in the
  conversation).
- **Learning vault (`vault/`, gitignored; decided 2 Oct 2026).** I am new to
  everything except software and want to understand it. After each session update
  `vault/Tasks/` (status/owner/scheduled/completed drive the dashboard), today's
  `vault/Daily/` note, `vault/Results/` for new results and `vault/Learn/<Area>/`
  for new jargon (format: `vault/Templates/Concept.md`). Plain words,
  `[[Exact Title]]` links, no addresses, serials or passwords.

## Protect the hardware

The robot is small and slow, so people are not at risk, except at the balcony edge.
No heavyweight safety process; the care goes into **not damaging components**.

- **Power:** check voltage and polarity before connecting any supply or barrel
  plug to the Jetson (9–20 V DC, centre positive) or the UGV board. Insert the
  18650s in the marked orientation. No damaged or dented cells.
- **Falls:** drive on the floor only, never on a desk or table.
- **Balcony:** first block every gap the robot could fit through or drive off, and
  drive there only after stop and timeout behaviour is verified indoors. A fall
  can hurt someone below.
- **Stalls:** don't hold the motors stalled against a wall at high command for long.
- **Jetson:** use `sudo shutdown now` rather than pulling power, to protect the
  NVMe filesystem. Keep the fan running and airflow clear.
- **Firmware:** before flashing the ESP32 or camera, note the version and how to
  restore it.
- **Cables:** don't force USB-C or barrel plugs; avoid hot-swapping things into
  the UGV's power path. The camera's own USB cable is the only suitable one.

## Evaluation standard (paper-quality)

- **Split data by recording session, not by frame;** neighbouring frames are
  near-duplicates.
- **Freeze the test set** before any tuning; tune thresholds on validation only.
- **Keep an "unknown" class** rather than forcing uncertain pixels into "traversable".
- **Compare against a simple non-ML baseline,** varying only the ML component.
- **Set numeric pass/fail limits before each test** (on the robot: stop method,
  speed cap, acceptable stop time and distance). Never mark a step done from
  simulation.
- **Record enough to reproduce:** date, git revision, config, data/model versions,
  seeds, session ids, artifact hashes, commands, measurements and limits. Keep
  plans, earlier reports and new measurements apart.
- **Report failures and negative results plainly,** with numbers and examples.
  "ML didn't help" is an acceptable result.

## Plan (decided 24 November 2026)

Next: one teleop drive on the floor, with a turn and a recorded log. Everything
else comes after it.

## Architecture (decided 13 October 2026): plain Python, no ROS

One package, `src/ugv_nav/`; `tools/` and CLIs call into it. ROS 2 would cost weeks
on two OS versions for nothing a reviewer can see.

```
ugv_nav/
  ugv01/        protocol, transport, guard (lease/stop/re-arm), client, sim   [exists]
  sensors/      realsense.py — frames keyed by (number, timestamp), IMU sync
  recording/    writer.py [exists], reader.py, manifest (JSON)
  perception/   obstacles.py — depth → ground plane → obstacle grid
  nav/          pose.py (odometry + gyro), planner.py (go-to-goal, stop/steer),
                loop.py (sense → plan → bounded command at a fixed rate)
  cli/          teleop [exists], record, replay, drive
```

Make units, frame, timestamp, source (hardware or simulation) and validity explicit;
use monotonic time for deadlines. The guard is the only path to the motors; physical
control needs bounded, validated commands, stop priority, and timeout and link-loss
handling. Perception and planning are pure functions over data, so they run the same
on replay and live; replay and simulation never move the robot. Stale sensor data or
pose, and unknown space, are treated as unsafe. One config file per test.

## State

See "What exists today" in `README.md`; dated history in `docs/log.md`.

## Next steps

1. **Teleop on the robot** (`ugv_nav.cli.teleop`, run
   command in `README.md`): one drive on the floor at 0.05 m/s with a turn, which
   also confirms left/right. Keep the recorded `link.csv`, note the unwanted stops
   per minute it prints, and record the result in `docs/hardware.md` and the README.

After that:

2. **Stop distance**, at least 1 m clear ahead: repeat the drive check at 0.05 m/s and
   measure stop distance with a tape. Then the 0.10 m/s cap (change `DRIVE_SPEED_M_PER_S`).
   Retry an aborted step with `--steps`. Run command: `docs/hardware.md`.
3. **Client:** test a real Wi-Fi loss and reconnect (the 1.5 s link timeout and the
   0.2 s request timeout), and find out why 0.78 % of HTTP requests fail.
4. **Camera:** mount the D435i on the robot (done, 2 December). Next, record it into
   the teleop session folder (`sensors/`). A recording counts when its replay matches frame counts and
   feedback events and shows dropped or stale data. Then depth → "obstacle ahead" →
   stop, on a recording first, then live.
5. **Power:** run the Jetson from the bank (done, 2 December). Next, measure the
   bank's runtime with the Jetson and camera running, and check the voltage it
   delivers (`sudo tegrastats` or the bank's own display).
6. Find out why the board's pitch reads about +10° on a level robot.
7. Measure the Jetson case's bottom-hole depth, then tighten the case screws.

## After the teleop drive

Code clean-up left from the 14 November review, with no change in behaviour:

- `tools/ugv01_drive_check.py`: use `LinkRecorder` and the stop code in `src/` in
  place of its own copies; add `--speed`.
- Camera tools: split `capture` and `soak`, share the stale-sample filter, test the
  frame-gap counting, declare numpy and pyrealsense2, and start `tegrastats` inside
  the `try`.
- Mount scripts: read the sizes from `mount.py`, make `checks()` assert, and drop or
  document `render.py`.
- Unused code: `MotionGuard.config`, `ClientStatus.lines_read`, the simulator's
  `T:143` switch.
- Names: "wheel" in the code against "track" in the notes; `_heartbeat_latched`;
  `SimulatedUGV01._advance`; `UGV01Client._now`, which also writes STOP.
- A one-line reason for each bare limit (`ClientConfig`, `MIN_LEASE_S`, `MAX_LEASE_S`,
  the HTTP timeout range, `parents[3]` in `writer.py`).
- Shorten the docstrings that carry history (`client.py`, `transport.py`, the drive
  check). Decide whether to keep `SerialTransport`.
- `ruff format` with a set line length, in a commit of its own.
- Tests still missing: STOP resent while feedback shows motion; a drive key with no
  link; the CSV's `send_failed` and `invalid_feedback` rows; that `run()` sets
  `minutes`.

Then full go-to-goal in the room: from a start mark to a goal mark (~3–4 m), stopping or
steering around one or two boxes. Pose from the board's track speeds (from its
encoders) + gyro yaw (dead reckoning): check the speeds are good enough
([feedback](docs/ugv01-protocol.md#feedback-the-adapter-parses)), average the gyro
at start-up and subtract it, and distrust `r`/`p` after a blocking command
([readings](docs/hardware.md#ugv01-first-contact-19-october-2026)). Done when
obstacles at known distances are detected within a stated error, pose error over a
3 m straight run is measured with a tape, and ≥10 trials give a table of success,
interventions, time and final position error, failures included.

Then the balcony and better pose if needed: `docs/plan.md`. No ML in this repo.
