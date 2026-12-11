# Setup

How to get from a fresh checkout to driving the robot. The dated details behind
each step are in [hardware.md](hardware.md) and [log.md](log.md).

## 1. On a laptop (no robot needed)

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/).

    git clone https://github.com/Ivan-Ilyich/ugv-nav.git
    cd ugv-nav
    uv run pytest -q
    uv run mypy
    uv run ruff check .

All tests use the simulated board, so this is enough to work on the code.

## 2. The robot's controller board (Waveshare UGV01)

1. Insert three 18650 cells (flat-top, unprotected) in the marked orientation.
   Check them for dents first.
2. Switch on. The board starts its own Wi-Fi access point (`UGV`).
3. Join that access point from a laptop. The board answers at
   `http://192.168.4.1/js?json=<command>`; try `{"T":130}` for a feedback reply.
4. Put the board on your home 2.4 GHz network with command `T:407` (mode 3,
   access point plus station). Change the access point password while you do.
   Then note the board's address on the home network.

Protocol notes: [ugv01-protocol.md](ugv01-protocol.md).

## 3. The Jetson (Orin Nano Super, JetPack 7.2.1)

1. Flash JetPack with NVIDIA SDK Manager from an Ubuntu 22.04 PC, booting from
   the NVMe drive ([details](hardware.md#jetson-configuration-4-september-2026)).
2. Put it on the home Wi-Fi with power saving off, and log in over SSH with a key.
3. Copy the repo to `~/ugv-nav` and make the environment:

        /usr/bin/python3 -m venv ~/ugv-nav/.venv
        ~/ugv-nav/.venv/bin/pip install "pyserial>=3.5,<4"

4. Read-only check of the board (moves nothing):

        cd ~/ugv-nav
        PYTHONPATH=src .venv/bin/python tools/ugv01_probe.py --http <board address>

   Expect valid `T:1001` replies and no failed requests.

## 4. The camera (RealSense D435i)

Needed only for the camera tools; the driving code does not use it yet.

1. Plug it into a Jetson USB-A port with its own cable, no hub. `lsusb -t`
   should show `5000M` (USB 3).
2. Build librealsense 2.58.1 from source with the RSUSB backend and the Python
   bindings, into `~/ugv-nav/opt/` (exact build flags:
   [log.md, 1 October](log.md)). The packaged version has no IMU on this
   kernel.
3. Install the udev rules from the source tree
   (`config/99-realsense-libusb.rules`) and reload them.
4. Camera firmware 5.17.3.10. Do not install 5.17.4.24 or newer with SDK 2.58.1.
5. Check: `PYTHONPATH=src .venv/bin/python tools/realsense_check.py`.

## 5. Power and mounting

The Jetson runs from a UGREEN PB205 power bank in a printed tray
([mount](../hardware/jetson-bank-mount/README.md)). Check the voltage and
polarity of any plug before it goes into the Jetson (9 to 20 V DC, centre
positive). Shut the Jetson down with `sudo shutdown now`, not by pulling power.

## 6. Drive

On the floor only, with clear space around the robot. In an SSH terminal on the
Jetson:

    cd ~/ugv-nav
    PYTHONPATH=src .venv/bin/python -m ugv_nav.cli.teleop --http <board address>

Hold an arrow or WASD key to drive, space stops, q quits, r re-arms after an
unwanted stop. The session is saved to `recordings/teleop_<UTC>/link.csv`.
