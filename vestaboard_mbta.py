#!/usr/bin/env python3
"""Kendal Green (Fitchburg Line) timetable -> Vestaboard.

Row layout, 22 cells:
  time(5) tile(1) train(4) tile(1) destination(9) tile(1) delay-or-X(1)
Delayed 10+ minutes (the tile slides one place left, the name loses a letter):
  time(5) tile(1) train(4) tile(1) destination(8) tile(1) delay(2)

Tile color (all tiles in a row): green on time, orange delayed 2+ min, red cancelled.
Last cell(s): blank on time, 2-9 / 10-99 minutes late, "X" cancelled.

"Today" is the board's day: 04:00 ET to the next 04:00 ET. Trains after
midnight still belong to the day before; the next day's trains appear only
once the clock passes 04:00.

Usage:
  vestaboard_mbta.py                  update the board
  vestaboard_mbta.py --dry            print the board, send nothing
  vestaboard_mbta.py --demo-xmas      put a sample XMAS row (first train, hearts) on the board
  vestaboard_mbta.py --dry --at "2026-12-20 00:30"   pretend it is that Boston time
                                      (live delays are ignored in --at mode)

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
DAY_STARTS_HOUR = 4  # the board's day rolls over at 04:00 ET
LATE_MIN = 2  # minutes late before a train counts as delayed
# Cab car numbers (what the MBTA feed reports as each train's vehicle) of the two
# holiday-lit sets: 1060 with cabs 1800 + 1723, and 1029 with cab 1801 (second end not yet known).
# A train led by any of them shows XMAS in place of its train number.
# Override for testing: XMAS_CABS="1818,1719" python3 vestaboard_mbta.py --dry
XMAS_CABS = set(os.environ.get("XMAS_CABS", "1800,1723,1801").replace(" ", "").split(","))

CODES = {" ": 0, ":": 50, ".": 56, "+": 46}
for i, ch in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ", start=1):
    CODES[ch] = i
for i, ch in enumerate("123456789", start=27):
    CODES[ch] = i
CODES["0"] = 36
TILE = {"R": 63, "O": 64, "G": 66}
HEART = 62  # a heart on boards sold since mid-2026; older flagship boards show a degree sign here


def get_json(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def mbta(path, **params):
    return get_json(MBTA + path + "?" + urllib.parse.urlencode(params))


def parse(ts):
    return datetime.fromisoformat(ts) if ts else None


def dest_name(headsign, width=9):
    h = (headsign or "").upper().split("/")[0].strip()
    if h == "NORTH STATION":
        h = "N.STATION"
    h = "".join(c for c in h if c in CODES)
    return h[:width].ljust(width)


def train_no(name):
    n = "".join(c for c in (name or "") if c.isdigit())[-4:]
    return n.rjust(4)


def service_day(now):
    """Service date (a date) and the instant that service day ends."""
    start = (now - timedelta(hours=DAY_STARTS_HOUR)).date()
    end = datetime.combine(start + timedelta(days=1), datetime.min.time(), tzinfo=ET).replace(hour=DAY_STARTS_HOUR)
    return start, end


def fetch_departures(now, use_predictions=True):
    day, day_end = service_day(now)
    sched = mbta("/schedules", **{
        "filter[stop]": STOP, "filter[route]": ROUTE, "filter[date]": day.isoformat(),
        "include": "trip", "sort": "departure_time", "page[limit]": 300,
    })
    trips = {t["id"]: t["attributes"] for t in sched.get("included", []) if t["type"] == "trip"}

    deps = {}
    for s in sched["data"]:
        when = parse(s["attributes"]["departure_time"])
        if when is None:  # train ends here; nobody boards
            continue
        tid = s["relationships"]["trip"]["data"]["id"]
        deps[tid] = {"sched": when, "exp": when, "cancelled": False}

    if use_predictions:
        pred = mbta("/predictions", **{"filter[stop]": STOP, "filter[route]": ROUTE, "include": "trip"})
        for t in pred.get("included", []):
            if t["type"] == "trip":
                trips.setdefault(t["id"], t["attributes"])
        for p in pred["data"]:
            a = p["attributes"]
            d = deps.get(p["relationships"]["trip"]["data"]["id"])
            if d is None:  # not part of today's service day (e.g. tomorrow's first train)
                continue
            when = parse(a["departure_time"]) or parse(a["arrival_time"])
            if a["schedule_relationship"] in ("CANCELLED", "SKIPPED"):
                d["cancelled"] = True
            elif when is not None:
                d["exp"] = when
        # Which cab car is leading each train right now? (flag the holiday-lit sets)
        veh = mbta("/vehicles", **{"filter[route]": ROUTE})
        for v in veh["data"]:
            tid = (v["relationships"]["trip"]["data"] or {}).get("id")
            if tid in deps and v["attributes"]["label"] in XMAS_CABS:
                deps[tid]["xmas"] = True

    out = []
    for tid, d in deps.items():
        if d["sched"] >= day_end:
            continue
        if d["exp"] < now - timedelta(seconds=30) and not (d["cancelled"] and d["sched"] >= now):
            continue  # already left
        t = trips.get(tid, {})
        late = round((d["exp"] - d["sched"]).total_seconds() / 60)
        out.append({
            "key": d["exp"], "sched": d["sched"], "late": late, "cancelled": d["cancelled"],
            "name": t.get("name"), "headsign": t.get("headsign"), "xmas": d.get("xmas", False),
        })
    out.sort(key=lambda r: r["key"])
    return out[:6]


def row_cells(r):
    late = r["late"]
    if r["cancelled"]:
        color, tail, wide = "R", "X", False
    elif late >= LATE_MIN:
        color, wide = "O", late >= 10
        tail = str(min(late, 99))
    else:
        color, tail, wide = "G", " ", False
    t = TILE[color]
    text_time = r["sched"].strftime("%H:%M")
    train = "XMAS" if r.get("xmas") else train_no(r["name"])
    if wide:  # 2-digit delay: tile moves left, name loses its last letter
        dest, tail_cells = dest_name(r["headsign"], 8), [CODES[c] for c in tail]
        cells = ([CODES[c] for c in text_time] + [t] + [CODES[c] for c in train] + [t]
                 + [CODES[c] for c in dest] + [t] + tail_cells)
    else:
        dest = dest_name(r["headsign"], 9)
        cells = ([CODES[c] for c in text_time] + [t] + [CODES[c] for c in train] + [t]
                 + [CODES[c] for c in dest] + [t] + [CODES[tail]])
    if r.get("xmas"):  # hearts on either side of XMAS; the last tile still shows the status color
        cells[5] = cells[10] = HEART
    assert len(cells) == 22, (len(cells), r)
    return cells, (text_time, color, train, dest, tail)


def no_trains_layout():
    msg = "NO MORE TRAINS TODAY"
    layout = [[0] * 22 for _ in range(6)]
    for i, ch in enumerate(msg):
        layout[2][1 + i] = CODES[ch]
    return layout


def build(now, use_predictions=True, demo_xmas=False):
    rows = fetch_departures(now, use_predictions)
    if not rows:
        return no_trains_layout(), None
    if demo_xmas:  # show what a lit train looks like; the next normal run restores the board
        rows[0]["xmas"] = True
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
    if preview is None:
        print("NO MORE TRAINS TODAY")
        return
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
    dry = "--dry" in sys.argv
    use_predictions = True
    now = datetime.now(ET)
    if "--at" in sys.argv:
        now = datetime.strptime(sys.argv[sys.argv.index("--at") + 1], "%Y-%m-%d %H:%M").replace(tzinfo=ET)
        use_predictions = False
        dry = True  # never send a pretend-time board
    layout, preview = build(now, use_predictions, demo_xmas="--demo-xmas" in sys.argv)
    print(f"{now:%Y-%m-%d %H:%M} ET, service day {service_day(now)[0]}")
    show(preview)
    if dry:
        return 0
    tok = token()
    if current_layout(tok) == layout:
        print("board already shows this; not sending")
        return 0
    return push(tok, layout)


if __name__ == "__main__":
    sys.exit(main())
