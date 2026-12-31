#!/usr/bin/env python3
import json
from pathlib import Path
from urllib.request import Request, urlopen

with urlopen(Request("http://127.0.0.1:8080/pickups", method="POST")) as response:
    Path("pickup-id").write_text(json.load(response)["id"])
