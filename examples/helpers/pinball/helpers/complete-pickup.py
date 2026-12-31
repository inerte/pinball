#!/usr/bin/env python3
from pathlib import Path
from urllib.request import Request, urlopen

pickup = Path("pickup-id").read_text()
with urlopen(Request(f"http://127.0.0.1:8080/pickups/{pickup}/complete", method="POST")):
    pass
