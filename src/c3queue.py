import csv
import datetime
import io
import os
import sqlite3
from collections import defaultdict
from contextlib import closing

import aiohttp_jinja2
import jinja2
import pygal
from aiohttp import web
from dateutil import parser
from zoneinfo import ZoneInfo

DATA_PATH = ""
DB_PATH = ""
C3SECRET = os.environ.get("C3QUEUE_SECRET")
LATEST = datetime.time(23, 59, 59)
STALE_MINUTES = 60
FASTER_MINUTES = 5
ENTRANCES = ("Mitte", "Ost")
ENTRANCE_MAPS = {
    "Mitte": "https://www.openstreetmap.org/node/3993459264",
    "Ost": "https://www.openstreetmap.org/node/3993459263",
}
CHART_DAYS = (26, 27)  # Not rendering junk data from later days
tz = ZoneInfo("Europe/Berlin")
EVENTS = {
    "33C3": "#01a89e",
    "34C3": "#a10632",
    "35C3": "#00A357",
    "36C3": "#fe5000",
    "37C3": "#ffffff",
    "38C3": "#ff5053",
    "39C3": "#9673ff",
    "40C3": "#75B54B",
}
# Entrances of one event have the same colour but different line style
DASHES = [None, "6,4", "2,3"]


def get_event(year):
    if isinstance(year, str):
        year = int(year)
    if year < 2020:
        return f"{year - 1983}C3"
    return f"{year - 1986}C3"


def truncate_time(t):
    return t.replace(second=0, microsecond=0)


def get_effective_date(dt):
    """Get the effective date, treating times before 4am as belonging to the previous day."""
    if dt.hour < 4:
        return (dt - datetime.timedelta(days=1)).date()
    return dt.date()


def merge_pings(ping1, ping2):
    previous_merges = ping1.get("contains", 1)
    ping1["duration"] = round(
        ((ping1["duration"] * previous_merges) + ping2["duration"])
        / (previous_merges + 1),
        1,
    )
    ping1["contains"] = previous_merges + 1
    return ping1


def get_duration(entry):
    return round((entry["pong"] - entry["ping"]).seconds / 60, 1)


def structure_data(data, filtered_events=None):
    result = defaultdict(lambda: defaultdict(list))
    entrances = defaultdict(set)
    for entry in data:
        ping = get_effective_date(entry["ping"])
        event = get_event(ping.year)
        if filtered_events and event not in filtered_events:
            continue
        if ping.day not in CHART_DAYS:
            continue
        # Normalize to reference date so different years align on the same x-axis
        # Times before 4am go on "day 2" so they sort after late-night times
        hour = entry["ping"].hour
        minute = (entry["ping"].minute // 5) * 5
        day = 2 if hour < 4 else 1
        point = {
            "ping": datetime.datetime(2000, 1, day, hour, minute),
            "duration": get_duration(entry),
        }
        entrances[event].add(entry["location"] or "")
        series = result[ping.day][(event, entry["location"] or "")]
        if series and series[-1]["ping"] == point["ping"]:
            merge_pings(series[-1], point)
        else:
            series.append(point)
    return {
        "data": result,
        "entrances": {event: sorted(names) for event, names in entrances.items()},
    }


def monotone_interpolate(x, y, precision=250, **kwargs):
    """Smooth curve that never leaves the range of the two measurements it connects.

    Steffen's method: https://ui.adsabs.harvard.edu/abs/1990A&A...239..443S
    """
    n = len(x) - 1
    h = [x2 - x1 for x1, x2 in zip(x, x[1:])]
    s = [(y2 - y1) / step if step else 0 for y1, y2, step in zip(y, y[1:], h)]
    m = [0] * (n + 1)
    for i in range(1, n):
        if s[i - 1] * s[i] > 0:
            p = (s[i - 1] * h[i] + s[i] * h[i - 1]) / (h[i - 1] + h[i])
            m[i] = min(abs(s[i - 1]), abs(s[i]), abs(p) / 2) * (1 if p > 0 else -1) * 2
    for i in range(n + 1):
        yield x[i], y[i]
        if i == n or not h[i]:
            continue
        for step in range(1, precision):
            t = step / precision
            yield (
                x[i] + t * h[i],
                y[i]
                + m[i] * h[i] * t
                + (3 * s[i] - 2 * m[i] - m[i + 1]) * h[i] * t**2
                + (m[i] + m[i + 1] - 2 * s[i]) * h[i] * t**3,
            )


pygal.interpolate.INTERPOLATIONS["monotone"] = monotone_interpolate


def get_now():
    return datetime.datetime.now(tz)


def get_current(data, now):
    event = list(EVENTS.keys())[-1]
    today = get_effective_date(now)
    this_year = get_event(today.year) == event and today.month == 12
    result = {
        "event": event,
        "running": this_year and today.day in CHART_DAYS,
        "upcoming": this_year and today.day < CHART_DAYS[0],
        "now": now,
        "day": today.day - 26,
        "entrances": [],
        "same": False,
    }
    if not result["running"]:
        return result
    latest = {}
    for entry in data:
        if get_effective_date(entry["ping"]) != today:
            continue
        known = latest.get(entry["location"])
        if not known or entry["pong"] > known["pong"]:
            latest[entry["location"]] = entry
    names = list(ENTRANCES) + sorted(
        (name for name in latest if name not in ENTRANCES),
        key=lambda name: name or "",
    )
    for name in names:
        entrance = {
            "name": name,
            "map": ENTRANCE_MAPS.get(name),
            "duration": None,
            "time": None,
            "age": None,
            "state": "none",
            "faster": False,
        }
        if name in latest:
            pong = latest[name]["pong"]
            age = max(int((now - pong).total_seconds() // 60), 0)
            entrance.update(
                duration=round(get_duration(latest[name])),
                time=pong,
                age=age,
                state="stale" if age > STALE_MINUTES else "fresh",
            )
        result["entrances"].append(entrance)
    entrances = sorted(result["entrances"], key=lambda e: e["duration"] or 0)
    if len(entrances) > 1 and all(e["state"] == "fresh" for e in entrances):
        if entrances[1]["duration"] - entrances[0]["duration"] >= FASTER_MINUTES:
            entrances[0]["faster"] = True
        else:
            result["same"] = True
    return result


def load_current():
    now = get_now()
    return get_current(parse_data(since="{}-12-25".format(now.year)), now)


@aiohttp_jinja2.template("stats.html")
async def stats(request):
    try:
        filtered_events = request.query.getall("events")
    except KeyError:
        filtered_events = list(EVENTS.keys())[-2:]
    data = parse_data()
    current = get_current(data, get_now())
    data = structure_data(data, filtered_events=filtered_events)
    charts = []
    for day_number in sorted(list(data["data"])):
        values = data["data"][day_number]
        series = sorted(list(values))
        line_chart = pygal.DateTimeLine(
            x_label_rotation=40,
            interpolate="monotone",
            title="Day {}".format(day_number - 26),
            width=480,
            height=340,
            truncate_legend=40,
            legend_at_bottom=True,
            style=pygal.style.DarkStyle(
                background="transparent",
                plot_background="#10260d",
                foreground="#7EAE83",
                foreground_strong="#DFEED5",
                foreground_subtle="#3B5831",
                colors=[EVENTS.get(event, "#888888") for event, _ in series],
            ),
            js=["/static/pygal-tooltips.min.js"],
        )
        line_chart.value_formatter = lambda x: "{} minutes".format(x)
        line_chart.x_value_formatter = lambda x: x.strftime("%H:%M")
        for event, location in series:
            dash = DASHES[data["entrances"][event].index(location) % len(DASHES)]
            line_chart.add(
                "{} {}".format(event, location).strip(),
                [(d["ping"], d["duration"]) for d in values[(event, location)]],
                stroke_style={"dasharray": dash} if dash else None,
            )
        charts.append(
            {
                "svg": line_chart.render(is_unicode=True),
                "today": current["running"] and day_number - 26 == current["day"],
            }
        )

    # Hiding individual lines only works when there is a Line chart present on the page
    # yeah, I don't know either
    chart = pygal.Line(height=0, js=["/static/pygal-tooltips.min.js"], title="IGNORE")
    return {
        "charts": charts,
        "ignored_chart": chart.render(is_unicode=True),
        "current": current,
        "event": current["event"],
        "events": EVENTS,
        "filtered_events": filtered_events,
        "entrances": data["entrances"],
    }


@aiohttp_jinja2.template("live.html")
async def live(request):
    current = load_current()
    return {"current": current, "event": current["event"]}


async def current(request):
    result = load_current()
    result["now"] = result["now"].isoformat(timespec="seconds")
    for entrance in result["entrances"]:
        if entrance["time"]:
            entrance["time"] = entrance["time"].isoformat(timespec="seconds")
    return web.json_response(result, headers={"Cache-Control": "no-cache"})


async def pong(request):
    if (
        "Authorization" not in request.headers
        or request.headers["Authorization"] != C3SECRET
    ):
        return aiohttp_jinja2.render_template("405.html", request, {})
    try:
        data = await request.post()
    except Exception:
        return aiohttp_jinja2.render_template("405.html", request, {})
    if "ping" in data and "pong" in data:
        try:
            ping = parser.parse(data["ping"])
            pong = parser.parse(data["pong"])
        except Exception:
            return aiohttp_jinja2.render_template("405.html", request, {})
        else:
            location = data.get("location")
            location = location.strip() if isinstance(location, str) else None
            write_line(ping, pong, location or None)
            return web.Response(status=201)
    return aiohttp_jinja2.render_template("405.html", request, {"data": data})


async def data(request):
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["ping", "pong", "location"])
    writer.writerows(query("SELECT ping, pong, location FROM pings ORDER BY id"))
    return web.Response(text=output.getvalue())


def ensure_tz(dt):
    if not dt.tzinfo:
        dt = dt.replace(tzinfo=datetime.UTC)
    return dt.astimezone(tz)


def query(sql, args=()):
    with closing(sqlite3.connect(DB_PATH)) as db, db:
        return db.execute(sql, args).fetchall()


def parse_data(since=""):
    return [
        {
            "ping": ensure_tz(parser.parse(ping)),
            "pong": ensure_tz(parser.parse(pong)),
            "location": location,
        }
        for ping, pong, location in query(
            "SELECT ping, pong, location FROM pings WHERE ping >= ? ORDER BY id",
            (since,),
        )
    ]


def write_line(ping, pong, location=None):
    query(
        "INSERT INTO pings (ping, pong, location) VALUES (?, ?, ?)",
        (ping.isoformat(), pong.isoformat(), location),
    )


def read_csv(path):
    with open(path, newline="") as d:
        for row in csv.reader(d):
            if len(row) < 2 or row[0] == "ping":
                continue
            try:
                day = get_effective_date(ensure_tz(parser.parse(row[0]))).day
                parser.parse(row[1])
            except Exception:
                print("Skipping CSV row that does not parse: {}".format(row))
                continue
            if day not in CHART_DAYS:
                continue
            yield row[0], row[1], (row[2].strip() if len(row) > 2 else "") or None


def setup_db():
    global DATA_PATH, DB_PATH
    DATA_PATH = os.environ.get(
        "C3QUEUE_DATA", os.path.join(os.path.dirname(__file__), "c3queue.csv")
    )
    DB_PATH = os.environ.get(
        "C3QUEUE_DB", os.path.splitext(DATA_PATH)[0] + ".sqlite3"
    )
    with closing(sqlite3.connect(DB_PATH, isolation_level=None)) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                db.execute(
                    "CREATE TABLE pings (id INTEGER PRIMARY KEY, ping TEXT NOT NULL, pong TEXT NOT NULL, location TEXT)"
                )
                if os.path.exists(DATA_PATH):
                    db.executemany(
                        "INSERT INTO pings (ping, pong, location) VALUES (?, ?, ?)",
                        read_csv(DATA_PATH),
                    )
                db.execute("PRAGMA user_version = 1")
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise


async def main(argv=None):
    app = web.Application()
    app.add_routes([web.get("/", stats)])
    app.add_routes([web.get("/live", live)])
    app.add_routes([web.get("/current.json", current)])
    app.add_routes([web.post("/pong", pong)])
    app.add_routes([web.get("/data", data)])
    app.add_routes(
        [web.static("/static", os.path.join(os.path.dirname(__file__), "static"))]
    )
    aiohttp_jinja2.setup(app, loader=jinja2.PackageLoader("c3queue", "templates"))
    setup_db()
    return app
