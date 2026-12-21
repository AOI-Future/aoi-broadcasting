"""Docker healthcheck for the CH3 loop streamer.

Healthy only while ffmpeg's -progress output time keeps advancing: stream.py
touches the heartbeat file each time it does. A running but stuck ffmpeg
is reported unhealthy (stream.py itself restarts it after LOOP_STALL_TIMEOUT).
"""
import os
import sys
import time

path = os.environ.get("LOOP_HEARTBEAT_FILE", "/tmp/loop_heartbeat")
max_age = int(os.environ.get("LOOP_HEALTH_MAX_AGE", "60"))
try:
    sys.exit(0 if time.time() - os.path.getmtime(path) < max_age else 1)
except OSError:
    sys.exit(1)
