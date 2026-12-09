# Plan after go-to-goal

Written **29 September 2026**; updated **9 December 2026**. The near steps (teleop,
stop distance, camera, go-to-goal in the room) are in `CLAUDE.md`, which wins here.
This file covers what comes after them.

## Later steps

- **Pose**, if dead reckoning is not good enough: AprilTags or visual-inertial
  odometry (cuVSLAM, RTAB-Map). Measure drift against known locations. No GNSS or
  lidar.
- **Balcony:** bounded driving, once the balcony rule in `CLAUDE.md` is met.
- **Tools:** librealsense for capture (and its
  [recording format](https://github.com/realsenseai/librealsense/blob/master/doc/record-and-playback.md)),
  NumPy and OpenCV for geometry.

## Future work: the MSc project

This repo holds the classical (geometry-only) robot and no ML. A proposed MSc
project would add one learned component, for example visual traversability (which
ground can this robot drive on?), and compare it with this classical version on
the same routes. Nothing of that is designed or built here.
