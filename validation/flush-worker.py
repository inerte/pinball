"""Stand in for QEMU to exercise mock control failures without a guest image."""
import json
import sys

config = json.loads(input())
responses = {
    "lookup": {"hits": []},
    "boot": {"mockControl": config["control"]},
    "estimate": {"estimated_bytes": None},
    "lock_build": {"status": "build"},
}
for line in sys.stdin:
    command = json.loads(line)["command"]
    print(json.dumps({"result": responses.get(command, {})}), flush=True)
