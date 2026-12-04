"""A fake audio player: reads all of stdin, then appends one JSON line to
$FAKE_PLAYER_LOG with what it "played" and when."""

import json
import os
import sys
import time

start = time.time()
raw = sys.stdin.buffer.read()
data = raw.decode("utf-8", "replace")
time.sleep(float(os.environ.get("FAKE_PLAYER_DELAY", "0")))
if os.environ.get("FAKE_PLAYER_EXIT"):
    print("fake player: device unavailable", file=sys.stderr)
    sys.exit(int(os.environ["FAKE_PLAYER_EXIT"]))
with open(os.environ["FAKE_PLAYER_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"played": data, "bytes": len(raw), "head": raw[:4].decode("latin-1"), "args": sys.argv[1:], "start": start, "end": time.time()}) + "\n")
