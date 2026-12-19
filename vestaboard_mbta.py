#!/usr/bin/env python3
"""Kendal Green (Fitchburg Line) timetable -> Vestaboard.

Row layout, 22 cells:
  time(5) tile(1) train(4) tile(1) destination(9) tile(1) delay-or-X(1)

Tile color (all three tiles in a row): green on time, orange delayed 2+ min,
red cancelled. Last cell: blank on time, digit 2-9 minutes late, "+" for 10+,
"X" cancelled.

Usage:
  vestaboard_mbta.py --dry    print the board, send nothing
  vestaboard_mbta.py          send to the board (only between 05:00 and 22:00 ET)
  vestaboard_mbta.py --force  send even outside those hours

Token: env VESTABOARD_TOKEN, else /home/davswett/vestaboard.key. Never printed.
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
MBTA = "https://api-v3.mbta.com"
STOP = "place-FR-0132"  # Kendal Green
ROUTE = "CR-Fitchburg"
VB = "https://cloud.vestaboard.com/"
KEY_FILE = "/home/davswett/vestaboard.key"
OPEN_HOUR, CLOSE_HOUR = 5, 22
LATE_MIN = 2  # minutes late before a train counts as delayed

CODES = {" ": 0, ":": 50, ".": 56, "+": 46}
for i, ch in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ", start=1):
    CODES[ch] = i
for i, ch in enumerate("123456789", start=27):
    CODES[ch] = i
CODES["0"] = 36
TILE = {"R": 63, "O": 64, "G": 66}


def get_json(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def mbta(path, **params):
    return get_json(MBTA + path + "?" + urllib.parse.urlencode(params))


def parse(ts):
    return datetime.fromisoformat(ts) if ts else None


def dest_name(headsign):
    h = (headsign or "").upper().split("/")[0].strip()
    if h == "NORTH STATION":
        h = "N.STATION"
    h = "".join(c for c in h if c in CODES)
    return h[:9].ljust(9)


def train_no(name):
    n = "".join(c for c in (name or "") if c.isdigit())[-4:]
    return n.rjust(4)


def fetch_departures(now):
    today = now.strftime("%Y-%m-%d")
    min_time = (now - timedelta(minutes=15)).strftime("%H:%M")
    sched = mbta("/schedules", **{
        "filter[stop]": STOP, "filter[route]": ROUTE, "filter[date]": today,
        "filter[min_time]": min_time, "include": "trip", "sort": "departure_time",
    })
    pred = mbta("/predictions", **{"filter[stop]": STOP, "filter[route]": ROUTE, "include": "trip"})

    trips = {}
    for doc in (sched, pred):
        for t in doc.get("included", []):
            if t["type"] == "trip":
                trips[t["id"]] = t["attributes"]

    deps = {}
    for s in sched["data"]:
        a = s["attributes"]
        when = parse(a["departure_time"])
        if when is None:  # train ends here; nobody boards
            continue
        tid = s["relationships"]["trip"]["data"]["id"]
        deps[tid] = {"sched": when, "exp": when, "cancelled": False}
    for p in pred["data"]:
        a = p["attributes"]
        tid = p["relationships"]["trip"]["data"]["id"]
        when = parse(a["departure_time"]) or parse(a["arrival_time"])
        cancelled = a["schedule_relationship"] in ("CANCELLED", "SKIPPED")
        d = deps.get(tid)
        if d is None:
            if when is None:
                continue
            d = deps[tid] = {"sched": when, "exp": when, "cancelled": False}
        if cancelled:
            d["cancelled"] = True
        elif when is not None:
            d["exp"] = when

    out = []
    for tid, d in deps.items():
        if d["exp"] < now - timedelta(seconds=30) and not (d["cancelled"] and d["sched"] >= now):
            continue  # already left
        t = trips.get(tid, {})
        late = round((d["exp"] - d["sched"]).total_seconds() / 60)
        out.append({
            "key": d["exp"], "sched": d["sched"], "late": late, "cancelled": d["cancelled"],
            "train": train_no(t.get("name")), "dest": dest_name(t.get("headsign")),
        })
    out.sort(key=lambda r: r["key"])
    return out[:6]


def row_cells(r):
    if r["cancelled"]:
        color, tail = "R", "X"
    elif r["late"] >= LATE_MIN:
        color, tail = "O", ("+" if r["late"] >= 10 else str(r["late"]))
    else:
        color, tail = "G", " "
    t = TILE[color]
    text_time = r["sched"].strftime("%H:%M")
    cells = ([CODES[c] for c in text_time] + [t] + [CODES[c] for c in r["train"]] + [t]
             + [CODES[c] for c in r["dest"]] + [t] + [CODES[tail]])
    assert len(cells) == 22, (len(cells), r)
    return cells, (text_time, color, r["train"], r["dest"], tail)


def build(now):
    rows = fetch_departures(now)
    layout, preview = [], []
    for r in rows:
        c, p = row_cells(r)
        layout.append(c)
        preview.append(p)
    while len(layout) < 6:
        layout.append([0] * 22)
        preview.append(None)
    return layout, preview


def show(preview):
    for p in preview:
        if p is None:
            print("(blank)")
        else:
            time, color, train, dest, tail = p
            print(f"{time} [{color}] {train} [{color}] {dest} [{color}] {tail}")


def token():
    t = os.environ.get("VESTABOARD_TOKEN")
    if not t and os.path.exists(KEY_FILE):
        t = open(KEY_FILE).read()
    if not t or not t.strip():
        sys.exit("No Vestaboard token (set VESTABOARD_TOKEN or create " + KEY_FILE + ")")
    return t.strip()


def current_layout(tok):
    try:
        d = get_json(VB, {"X-Vestaboard-Token": tok, "Content-Type": "application/json"})
        return json.loads(d["currentMessage"]["layout"])
    except Exception as e:  # reading is only an optimisation
        print("could not read current board:", type(e).__name__)
        return None


def push(tok, layout):
    req = urllib.request.Request(
        VB, data=json.dumps({"characters": layout}).encode(),
        headers={"X-Vestaboard-Token": tok, "Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            print("pushed: HTTP", r.status, r.read().decode())
            return 0
    except urllib.error.HTTPError as e:
        print("push failed: HTTP", e.code, e.read().decode())
        return 1


def main():
    now = datetime.now(ET)
    dry = "--dry" in sys.argv
    if not dry and "--force" not in sys.argv and not (OPEN_HOUR <= now.hour < CLOSE_HOUR):
        print(f"{now:%H:%M} ET is outside {OPEN_HOUR:02d}:00-{CLOSE_HOUR:02d}:00, not updating")
        return 0
    layout, preview = build(now)
    print(f"{now:%Y-%m-%d %H:%M} ET")
    show(preview)
    if dry:
        return 0
    if not any(any(r) for r in layout):
        print("no upcoming trains; leaving the board as is")
        return 0
    tok = token()
    if current_layout(tok) == layout:
        print("board already shows this; not sending")
        return 0
    return push(tok, layout)


if __name__ == "__main__":
    sys.exit(main())
