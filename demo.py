"""Demo mode: build the dashboard from synthetic data, with no accounts or network.

Everything here is made up. It replaces the functions that reach outside this folder,
then runs the same processing and page code as live mode.
"""
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import build_dashboard as bd
import recruiting

DEMO = Path(__file__).resolve().parent / "demo"
FIX = DEMO / "fixtures"


def fixture(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def canvas_items(cfg):
    today = datetime.now(ZoneInfo(cfg["timezone"])).date()
    items = []
    for i, c in enumerate(fixture("canvas.json")):
        d = today + timedelta(days=c["days_left"])
        items.append(dict(c, date=d.isoformat(), day=d.strftime("%a %b %-d"), time="All day", sort=d.isoformat(),
                          today=c["days_left"] == 0, url="https://example.com/", uid=f"demo-{i}", done=False))
    return items


def insider_items():
    return [dict(r, date=(date.today() - timedelta(days=r.pop("days_ago"))).isoformat(), url="https://example.com/")
            for r in [dict(x) for x in fixture("sec_form4.json")]]


def shift_dates(rows):
    """Fixture dates are written as 2000-01-DD; move them so DD=03 is two days ago."""
    import re
    base = date.today() - timedelta(days=2)
    fix = lambda m: (base + timedelta(days=int(m.group(1)) - 3)).isoformat()
    return [[re.sub(r"2000-01-(\d\d)", fix, c) for c in r] for r in rows]


def sheet(cfg, creds):
    raw = fixture("tracker_sheet.json")
    raw["applied"] = shift_dates(raw["applied"])
    return {"applied": recruiting.parse_applied(raw["applied"]), "pipeline": recruiting.parse_pipeline(raw["pipeline"]),
            "fetched_at": "demo", "stale": False}


def calendar_events(cfg, creds, start, end):
    tz = ZoneInfo(cfg["timezone"])
    t = datetime.now(tz).replace(minute=0, second=0, microsecond=0)
    ev = lambda title, when, guest: {"summary": title, "htmlLink": "https://example.com/",
                                     "start": {"dateTime": when.isoformat()},
                                     "end": {"dateTime": (when + timedelta(hours=1)).isoformat()},
                                     "attendees": [{"email": guest}]}
    return [ev("DEMO: Interview with Acme Capital", t + timedelta(days=2), "recruiter@example.com"),
            ev("DEMO: Phone screen with Example Bank", t - timedelta(days=3), "hr@example.org")]


def build(cfg):
    recruiting.get_sheet = sheet
    recruiting._calendar_events = calendar_events
    recruiting._sent_to_domain = lambda *a: False
    recruiting.load_verify = lambda: None
    recruiting.recruiter_mail_gmail = lambda *a: [dict(m, when=date.today().isoformat())
                                                  for m in fixture("recruiter_mail.json")]
    recruiting.recruiter_mail_icloud = lambda *a: []
    prices = fixture("prices.json")
    bd.yahoo_quote = lambda t: tuple(prices[t])
    today = date.today()
    bd.record_history = lambda total: [((today - timedelta(days=n)).isoformat(), round(total - n * 111.11, 2))
                                       for n in range(6, -1, -1)]
    ok = lambda items: {"ok": True, "items": items}
    data = {"tasks": bd.safe("tasks", bd.get_obsidian_tasks, cfg), "calendar": ok(fixture("calendar.json")),
            "gmail": ok(fixture("gmail.json")), "canvas": ok(canvas_items(cfg)),
            "portfolio": bd.safe("portfolio", bd.get_portfolio, cfg), "insiders": ok(insider_items())}
    data["recruiting"] = recruiting.collect(cfg, object(), bd.safe)
    data["briefing"] = ok(fixture("briefing.json"))
    return data
