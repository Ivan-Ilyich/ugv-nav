"""Recording: one folder per session under the gitignored ``recordings/``.

- ``writer``: ``LinkRecorder``, a CSV of every line sent to the board and every
  T:1001 it returned, with host monotonic timestamps.

The camera recording will write into the same session folder.
"""
