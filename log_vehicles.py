#!/usr/bin/env python3
"""Append a snapshot of every Commuter Rail train to log/vehicles.csv.

One row per vehicle per run: when, line, cab car number, train number,
destination, direction, status, nearest stop, position.
The MBTA feed's vehicle label is the CAB CAR number (the car with the driver's cab),
not the locomotive. Used to find out which cab car led which train at a given time.

Usage: log_vehicles.py [--out path]   (default: log/vehicles.csv next to this file)
"""
import csv
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "log", "vehicles.csv")
if "--out" in sys.argv:
    OUT = sys.argv[sys.argv.index("--out") + 1]
FIELDS = ["logged_utc", "line", "cab_car", "train", "headsign", "direction", "status", "stop_id", "lat", "lon", "revenue", "feed_updated_utc"]

q = urllib.parse.urlencode({"filter[route_type]": 2, "include": "trip"})
with urllib.request.urlopen("https://api-v3.mbta.com/vehicles?" + q, timeout=30) as r:
    d = json.loads(r.read().decode())

trips = {t["id"]: t["attributes"] for t in d.get("included", []) if t["type"] == "trip"}
now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
rows = []
for v in d["data"]:
    a, rel = v["attributes"], v["relationships"]
    trip = trips.get((rel["trip"]["data"] or {}).get("id"), {})
    rows.append({
        "logged_utc": now,
        "line": (rel["route"]["data"] or {}).get("id", ""),
        "cab_car": a["label"],
        "train": trip.get("name", ""),
        "headsign": trip.get("headsign", ""),
        "direction": a["direction_id"],
        "status": a["current_status"],
        "stop_id": (rel["stop"]["data"] or {}).get("id", ""),
        "lat": a["latitude"],
        "lon": a["longitude"],
        "revenue": a["revenue"],
        "feed_updated_utc": (datetime.fromisoformat(a["updated_at"]).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                             if a["updated_at"] else ""),
    })

os.makedirs(os.path.dirname(OUT), exist_ok=True)
new_file = not os.path.exists(OUT)
with open(OUT, "a", newline="") as f:
    w = csv.DictWriter(f, fieldnames=FIELDS)
    if new_file:
        w.writeheader()
    w.writerows(rows)
print(f"logged {len(rows)} vehicles to {OUT}")
