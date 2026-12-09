# Results

Every measurement so far, in one place. Each row links to the full record.
Measured on real hardware unless it says otherwise.

| Date | What | Result | Trials | Full record |
| --- | --- | --- | --- | --- |
| 4 Sep 2026 | Jetson baseline | Boots from NVMe, CUDA smoke test passes, idle 48.5–50.3 °C, ~4.5 W | 1 | [hardware.md](hardware.md#jetson-configuration-4-september-2026) |
| 1 Oct 2026 | Jetson over Wi-Fi | SSH with no cable survives a reboot; 20 ms ping with power saving off | 1 | [hardware.md](hardware.md#checkpoint-usb-independent-ssh-then-d435i-enumeration) |
| 1 Oct 2026 | Camera streams | Depth, colour and IMU stream with the RSUSB build; depth and colour ~30 fps | 3 × 10 s | [hardware.md](hardware.md#streaming-setup-follows-enumeration) |
| 2 Oct 2026 | Camera soak | 20 min at 30 fps, no lost frames, max 50 °C, ~5.2 W | 1 × 20 min | [hardware.md](hardware.md#soak-test-2-october-2026) |
| 19 Oct 2026 | Board over Wi-Fi, read-only | 14 requests, 0 failed; round trip median ~18 ms, max 101 ms | 1 | [hardware.md](hardware.md#ugv01-first-contact-19-october-2026) |
| 19 Oct 2026 | Board tilt reading | Agrees with its accelerometer within 0.24° (limit 2°) | 5 | [hardware.md](hardware.md#ugv01-first-contact-19-october-2026) |
| 6 Nov 2026 | Stop by the host | 0.26 s to still tracks, at 0.05 m/s | 1 | [hardware.md](hardware.md#first-guarded-drive-6-november-2026) |
| 6 Nov 2026 | Stop by lease expiry | 0.26 s to still tracks, at 0.05 m/s | 1 | [hardware.md](hardware.md#first-guarded-drive-6-november-2026) |
| 6 Nov 2026 | Stop by the board's heartbeat | 3.26 s after the last command | 1 | [hardware.md](hardware.md#first-guarded-drive-6-november-2026) |
| 6 Nov 2026 | Wi-Fi request failures | 68 of 8,760 (0.78 %), in bursts; feedback gaps up to 0.72 s | 1 session | [hardware.md](hardware.md#first-guarded-drive-6-november-2026) |
| 9 Dec 2026 | Tests (simulation) | 257 pass; mypy strict and ruff clean; run on every push | — | [CI](https://github.com/Ivan-Ilyich/ugv-nav/actions/workflows/ci.yml) |

## Known problems

- In the host-stop trial, the tool printed 1.33 s because of two stray speed
  readings after the stop. Nothing was seen to move; 0.26 s is the real time.
- The first try of the heartbeat trial aborted when one request timed out. The
  rule then was too strict; it was relaxed on 10 November.
- The board's pitch reads about +10° on a level robot. Cause unknown.
- One trial per stop is not enough to give a spread. Repeats come with the stop
  distance test.

## Not measured yet

Teleop on the robot, a turn, stop distance, the 0.10 m/s speed, a real Wi-Fi
loss, camera recording while driving, and the power bank's runtime.
