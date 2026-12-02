#!/usr/bin/env python3
"""Build the daily dashboard (dashboard.html) from local and online sources.

Each section is collected by its own function. If one fails, its card shows
an error and the rest of the page still builds.
"""
import json
import os
import re
import sys
import traceback
from pathlib import Path
from urllib.parse import quote

import tomli

from vault_io import read_note

ROOT = Path(__file__).resolve().parent


def demo_config():
    with open(ROOT / "config.toml", "rb") as f:
        cfg = tomli.load(f)
    cfg["name"] = "Demo User"
    cfg["obsidian"].update(vault_path=str(ROOT / "demo" / "vault"), vault_name="Demo Vault")
    cfg["canvas"]["ics_url"] = "https://canvas.example.com/demo.ics"
    cfg["portfolio"]["file"] = "portfolio.sample.csv"
    cfg["recruiting"].update(sheet_id="demo", my_emails=["demo.user@example.com"])
    cfg.setdefault("icloud", {})["address"] = ""
    return cfg


def load_env():
    """Read KEY=value lines from .env. Real environment variables win."""
    path = ROOT / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def is_demo():
    return "--demo" in sys.argv or os.environ.get("DASHBOARD_MODE", "").lower() == "demo"


def load_config():
    if is_demo():                                      # never read .env or real data in demo mode
        return demo_config()
    load_env()
    with open(ROOT / "config.toml", "rb") as f:
        cfg = tomli.load(f)
    e = os.environ.get
    cfg["name"] = e("DASHBOARD_NAME", "there")
    cfg["obsidian"]["vault_path"] = e("OBSIDIAN_VAULT_PATH", "")
    cfg["obsidian"]["vault_name"] = e("OBSIDIAN_VAULT_NAME", "")
    cfg["canvas"]["ics_url"] = e("CANVAS_ICS_URL", "")
    cfg["insiders"]["sec_user_agent"] = e("SEC_USER_AGENT", "")
    cfg["recruiting"]["sheet_id"] = e("TRACKER_SHEET_ID", "")
    cfg["recruiting"]["my_emails"] = [x.strip() for x in e("MY_EMAILS", "").split(",") if x.strip()]
    cfg.setdefault("icloud", {})["address"] = e("ICLOUD_ADDRESS", "")
    return cfg


def safe(name, fn, *args):
    """Run one section; return {"ok": True, "items": ...} or {"ok": False, "error": ...}."""
    try:
        return {"ok": True, "items": fn(*args)}
    except Exception as e:
        print(f"[{name}] FAILED: {e}", file=sys.stderr)
        traceback.print_exc()
        return {"ok": False, "error": str(e)}


# ---------- Obsidian tasks ----------

TASK_RE = re.compile(r"^\s*[-*]\s+\[ \]\s+(.+)$")


def get_obsidian_tasks(cfg):
    ob = cfg["obsidian"]
    vault = Path(ob["vault_path"]).expanduser()
    if not vault.is_dir():
        raise FileNotFoundError(f"Vault not found at {vault}")
    try:
        next(vault.iterdir(), None)
    except PermissionError:
        raise PermissionError("macOS blocked access to the vault: see README, 'Privacy permission'")
    if not any(vault.rglob("*.md")):
        raise PermissionError("No notes visible in the vault: macOS may be blocking access (see README)")
    skip = set(ob.get("skip_folders", []))
    tasks = []
    for md in sorted(vault.rglob("*.md")):
        rel = md.relative_to(vault)
        if rel.parts[0] in skip:
            continue
        for n, line in enumerate(read_note(md, encoding="utf-8", errors="replace").splitlines()):
            m = TASK_RE.match(line)
            if m:
                note = str(rel.with_suffix(""))
                tasks.append({
                    "file": str(rel), "line": n, "raw": line,
                    "text": m.group(1).strip(),
                    "note": rel.stem,
                    "folder": rel.parts[0] if len(rel.parts) > 1 else "",
                    "url": f"obsidian://open?vault={quote(ob['vault_name'])}&file={quote(note)}",
                })
    return tasks


# ---------- Google (Calendar + Gmail) ----------

SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/spreadsheets.readonly",
]


def google_creds():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    load_env()
    token_path = ROOT / os.environ.get("GOOGLE_TOKEN_FILE", "token.json")
    cred_path = ROOT / os.environ.get("GOOGLE_CREDENTIALS_FILE", "credentials.json")
    creds = None
    if token_path.exists():
        granted = json.loads(token_path.read_text()).get("scopes") or []
        creds = Credentials.from_authorized_user_file(str(token_path), granted or SCOPES)
    if creds and not set(SCOPES) <= set(creds.scopes or []):
        creds = None                                   # a permission was added: sign in again
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    else:
        if not cred_path.exists():
            raise FileNotFoundError(f"Google credentials file missing: {cred_path}")
        if not sys.stdin.isatty() and "--login" not in sys.argv:
            raise RuntimeError("Google sign-in needed: run ./run.sh once by hand")
        flow = InstalledAppFlow.from_client_secrets_file(str(cred_path), SCOPES)
        creds = flow.run_local_server(port=0)
    token_path.write_text(creds.to_json())
    return creds


def get_calendar(cfg, creds):
    from datetime import datetime, time, timedelta
    from zoneinfo import ZoneInfo
    from googleapiclient.discovery import build

    tz = ZoneInfo(cfg["timezone"])
    start = datetime.combine(datetime.now(tz).date(), time.min, tz)
    end = start + timedelta(days=1)
    svc = build("calendar", "v3", credentials=creds, cache_discovery=False)
    res = svc.events().list(calendarId="primary", timeMin=start.isoformat(),
                            timeMax=end.isoformat(), singleEvents=True,
                            orderBy="startTime").execute()
    events = []
    for ev in res.get("items", []):
        s = ev["start"]
        if "dateTime" in s:
            t = datetime.fromisoformat(s["dateTime"]).astimezone(tz)
            when = t.strftime("%-I:%M %p")
        else:
            when = "All day"
        events.append({"time": when, "title": ev.get("summary", "(no title)"),
                       "url": ev.get("htmlLink", "")})
    return events


def get_classes(cfg):
    """Today's classes from schedule.toml (optional; Canvas and Calendar don't include class times)."""
    from datetime import date, datetime
    from zoneinfo import ZoneInfo
    path = ROOT / "schedule.toml"
    if not path.exists():
        return []
    with open(path, "rb") as f:
        classes = tomli.load(f).get("class", [])
    today = datetime.now(ZoneInfo(cfg["timezone"])).date()
    day = today.strftime("%a")
    out = []
    for c in classes:
        if day not in c.get("days", []):
            continue
        if c.get("start_date") and today < date.fromisoformat(c["start_date"]):
            continue
        if c.get("end_date") and today > date.fromisoformat(c["end_date"]):
            continue
        t = datetime.strptime(c["start"], "%H:%M")
        out.append({"time": t.strftime("%-I:%M %p"), "title": c["name"], "url": "",
                    "course": c.get("room", ""), "sort": c["start"]})
    return sorted(out, key=lambda c: c["sort"])


def get_gmail(cfg, creds):
    from email.utils import parseaddr, parsedate_to_datetime
    from zoneinfo import ZoneInfo
    from googleapiclient.discovery import build

    tz = ZoneInfo(cfg["timezone"])
    svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
    res = svc.users().messages().list(userId="me", labelIds=["INBOX", "UNREAD"],
                                      maxResults=cfg["gmail"]["max_emails"]).execute()
    mails = []
    for m in res.get("messages", []):
        msg = svc.users().messages().get(userId="me", id=m["id"], format="metadata",
                                         metadataHeaders=["From", "Subject", "Date"]).execute()
        h = {x["name"]: x["value"] for x in msg["payload"]["headers"]}
        name, addr = parseaddr(h.get("From", ""))
        try:
            when = parsedate_to_datetime(h["Date"]).astimezone(tz).strftime("%b %-d, %-I:%M %p")
        except Exception:
            when = ""
        mails.append({"sender": name or addr, "subject": h.get("Subject", "(no subject)"),
                      "time": when,
                      "url": f"https://mail.google.com/mail/u/0/#inbox/{msg['threadId']}"})
    return mails


# ---------- Canvas (.ics feed) ----------

DONE_PATH = ROOT / "data" / "done_assignments.json"


def load_done():
    try:
        return json.loads(DONE_PATH.read_text())
    except Exception:
        return {}


def mark_done_assignments(section):
    """Flag Canvas items you ticked on the dashboard (stored locally; Canvas isn't changed)."""
    if section.get("ok") and section.get("items"):
        done = load_done()
        for c in section["items"]:
            c["done"] = c["uid"] in done
    return section


def get_canvas(cfg):
    """Return Canvas events from now to N days ahead, or None if no URL is set."""
    from datetime import date, datetime, timedelta
    from zoneinfo import ZoneInfo
    import icalendar
    import recurring_ical_events
    import requests

    url = cfg.get("canvas", {}).get("ics_url", "").strip()
    if not url:
        return None
    tz = ZoneInfo(cfg["timezone"])
    resp = requests.get(url, timeout=20)
    resp.raise_for_status()
    cal = icalendar.Calendar.from_ical(resp.content)
    now = datetime.now(tz)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=cfg["canvas"].get("days_ahead", 7) + 1)
    items = []
    for ev in recurring_ical_events.of(cal).between(start, end):
        dt = ev.get("DTSTART").dt
        all_day = not isinstance(dt, datetime)
        if all_day:
            dt = datetime.combine(dt, datetime.min.time(), tz)
        else:
            dt = dt.astimezone(tz)
        title = str(ev.get("SUMMARY", "(untitled)"))
        course = ""
        if title.endswith("]") and "[" in title:      # Canvas puts the course in [brackets]
            title, course = title[: title.rindex("[")].strip(), title[title.rindex("[") + 1:-1]
        items.append({
            "date": dt.date().isoformat(),
            "day": dt.strftime("%a %b %-d"),
            "time": "All day" if all_day else dt.strftime("%-I:%M %p"),
            "sort": dt.isoformat(),
            "title": title, "course": course,
            "today": dt.date() == now.date(),
            "url": str(ev.get("URL", "")),
            "uid": str(ev.get("UID", "")) or f"{title}|{dt.date().isoformat()}",
            "days_left": (dt.date() - now.date()).days,
        })
    items.sort(key=lambda x: x["sort"])
    return items


# ---------- Portfolio (portfolio.csv + Yahoo Finance prices) ----------

def yahoo_quote(ticker):
    import requests
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}",
                     params={"range": "5d", "interval": "1d"},
                     headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
    r.raise_for_status()
    meta = r.json()["chart"]["result"][0]["meta"]
    price = meta["regularMarketPrice"]
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    pct = meta.get("regularMarketChangePercent")
    if pct is None and prev:
        pct = (price / prev - 1) * 100
    return price, pct or 0.0


def get_portfolio(cfg):
    import csv
    from concurrent.futures import ThreadPoolExecutor
    pf = cfg.get("portfolio", {})
    path = ROOT / pf.get("file", "portfolio.csv")
    if not path.exists():
        return None
    rows = [r for r in csv.DictReader(open(path, newline="")) if r.get("ticker", "").strip()]
    tickers = [r["ticker"].strip().upper() for r in rows if r["ticker"].strip().upper() != "CASH"]
    with ThreadPoolExecutor(8) as ex:
        quotes = dict(zip(tickers, ex.map(lambda t: _try(yahoo_quote, t), tickers)))
    holdings, missing = [], []
    for r in rows:
        t = r["ticker"].strip().upper()
        shares, cost = float(r["shares"]), float(r["cost_basis"])
        if t == "CASH":
            holdings.append({"ticker": "CASH", "shares": None, "price": None, "value": shares,
                             "cost": cost, "day_pct": 0.0, "day_usd": 0.0})
            continue
        q = quotes.get(t)
        if not q:
            missing.append(t)
            continue
        price, pct = q
        value = price * shares
        holdings.append({"ticker": t, "shares": shares, "price": price, "value": value, "cost": cost,
                         "day_pct": pct, "day_usd": value - value / (1 + pct / 100)})
    total = sum(h["value"] for h in holdings)
    for h in holdings:
        h["gain"] = h["value"] - h["cost"]
        h["gain_pct"] = (h["gain"] / h["cost"] * 100) if h["cost"] else 0.0
        h["weight"] = h["value"] / total * 100 if total else 0.0
    holdings.sort(key=lambda h: -h["value"])
    cost = sum(h["cost"] for h in holdings)
    day = sum(h["day_usd"] for h in holdings)
    summary = {"value": total, "cost": cost, "gain": total - cost,
               "gain_pct": (total / cost - 1) * 100 if cost else 0.0,
               "day_usd": day, "day_pct": day / (total - day) * 100 if total - day else 0.0,
               "missing": missing, "history": record_history(total)}
    return {"summary": summary, "holdings": holdings}


def _try(fn, *a):
    try:
        return fn(*a)
    except Exception as e:
        print(f"[portfolio] price lookup failed for {a}: {e}", file=sys.stderr)
        return None


def record_history(total):
    """Keep one value per day in data/portfolio_history.csv and return all of it."""
    from datetime import date
    path = ROOT / "data" / "portfolio_history.csv"
    path.parent.mkdir(exist_ok=True)
    hist = {}
    if path.exists():
        for line in path.read_text().splitlines()[1:]:
            d, v = line.split(",")
            hist[d] = float(v)
    hist[date.today().isoformat()] = round(total, 2)
    path.write_text("date,value\n" + "".join(f"{d},{v}\n" for d, v in sorted(hist.items())))
    return sorted(hist.items())


# ---------- Insider trades (SEC EDGAR Form 4, free) ----------

SEC_CODES = {"P": "Bought", "S": "Sold"}     # open-market trades only; awards/tax/exercises are noise


def sec_get(url, cfg):
    import time
    import requests
    ua = cfg.get("insiders", {}).get("sec_user_agent", "ai-dashboard personal use")
    for attempt in range(3):
        r = requests.get(url, headers={"User-Agent": ua}, timeout=20)
        if r.status_code == 429:
            time.sleep(1 + attempt)
            continue
        r.raise_for_status()
        return r
    r.raise_for_status()


def parse_form4(xml_text):
    import xml.etree.ElementTree as ET
    root = ET.fromstring(xml_text)
    g = lambda el, path: (el.findtext(path) or "").strip()
    owner = g(root, "reportingOwner/reportingOwnerId/rptOwnerName")
    rel = root.find("reportingOwner/reportingOwnerRelationship")
    role = ""
    if rel is not None:
        role = g(rel, "officerTitle") or ("Director" if g(rel, "isDirector") in ("1", "true") else
                                          "10% owner" if g(rel, "isTenPercentOwner") in ("1", "true") else "")
    out = []
    for t in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        code = g(t, "transactionCoding/transactionCode")
        if code not in SEC_CODES:
            continue
        try:
            shares = float(g(t, "transactionAmounts/transactionShares/value") or 0)
            price = float(g(t, "transactionAmounts/transactionPricePerShare/value") or 0)
        except ValueError:
            continue
        out.append({"owner": owner.title(), "role": role, "action": SEC_CODES[code],
                    "date": g(t, "transactionDate/value"), "shares": shares, "value": shares * price})
    return out


def get_insiders(cfg, portfolio_section):
    """Open-market insider buys/sells in the stocks you hold, from the last N days of Form 4 filings."""
    from datetime import date, timedelta
    ins = cfg.get("insiders", {})
    if not ins.get("enabled", True) or not portfolio_section.get("ok") or not portfolio_section.get("items"):
        return None
    days = ins.get("days", 30)
    since = (date.today() - timedelta(days=days)).isoformat()
    tickers = [h["ticker"] for h in portfolio_section["items"]["holdings"] if h["ticker"] != "CASH"]
    cache_dir = ROOT / "data" / "sec_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cik_file = cache_dir / "company_tickers.json"
    if not cik_file.exists() or (date.today() - date.fromtimestamp(cik_file.stat().st_mtime)).days > 7:
        cik_file.write_text(sec_get("https://www.sec.gov/files/company_tickers.json", cfg).text)
    ciks = {v["ticker"].upper(): v["cik_str"] for v in json.loads(cik_file.read_text()).values()}
    trades = []
    for t in tickers:
        cik = ciks.get(t.replace(".", "-"))
        if not cik:
            continue                                   # ETFs and foreign companies don't file Form 4
        sub = sec_get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", cfg).json()["filings"]["recent"]
        n = 0
        for form, fdate, acc, doc in zip(sub["form"], sub["filingDate"], sub["accessionNumber"], sub["primaryDocument"]):
            if fdate < since or n >= ins.get("max_filings_per_stock", 25):
                break
            if form != "4":
                continue
            n += 1
            cached = cache_dir / f"{acc}.json"
            if cached.exists():
                rows = json.loads(cached.read_text())
            else:
                xml_doc = doc.split("/")[-1]           # primaryDocument points at a styled view; raw XML sits beside it
                url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{xml_doc}"
                try:
                    rows = parse_form4(sec_get(url, cfg).text)
                except Exception as e:
                    print(f"[insiders] skipped {t} {acc}: {e}", file=sys.stderr)
                    continue
                cached.write_text(json.dumps(rows))
            link = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/"
            trades += [dict(r, ticker=t, filed=fdate, url=link) for r in rows]
    # one row per person / stock / day / direction (filings often split one sale into many lines)
    grouped = {}
    for r in trades:
        k = (r["ticker"], r["owner"], r["action"], r["date"] or r["filed"])
        g = grouped.setdefault(k, dict(r, shares=0.0, value=0.0))
        g["shares"] += r["shares"]
        g["value"] += r["value"]
    out = sorted(grouped.values(), key=lambda r: (r["date"] or r["filed"], r["value"]), reverse=True)
    return out


def insiders_for_ai(section):
    if not section.get("ok") or not section.get("items"):
        return section
    summ = {}
    for r in section["items"]:
        d = summ.setdefault(r["ticker"], {"bought_usd": 0, "sold_usd": 0, "people": set()})
        d["bought_usd" if r["action"] == "Bought" else "sold_usd"] += round(r["value"])
        d["people"].add(r["owner"])
    return {"ok": True, "note": "public SEC Form 4 open-market trades by company insiders, last 30 days",
            "items": {t: {"bought_usd": v["bought_usd"], "sold_usd": v["sold_usd"], "insiders": len(v["people"])}
                      for t, v in summ.items()}}


def portfolio_for_ai(section):
    """Only percentages go to Claude, never share counts or dollar amounts."""
    if not section.get("ok") or not section.get("items"):
        return section
    s = section["items"]["summary"]
    return {"ok": True, "items": {
        "portfolio_day_change_pct": round(s["day_pct"], 2),
        "portfolio_total_return_pct": round(s["gain_pct"], 2),
        "holdings_day_change_pct": {h["ticker"]: round(h["day_pct"], 2)
                                    for h in section["items"]["holdings"] if h["ticker"] != "CASH"}}}


# ---------- AI briefing (claude -p) ----------

BRIEF_PROMPT = """You are writing a morning briefing for {name}, a finance student.
Below is today's data as JSON (calendar, unread emails, Obsidian tasks, Canvas deadlines).
Some sections may have "ok": false; ignore those.

Reply with ONLY a JSON object, no other text, in exactly this shape:
{{"bullets": {{"meetings": "...", "due": "...", "reply": "...", "recruiting": "...", "markets": "..."}},
  "priorities": ["...", "...", "..."]}}

- meetings: one short sentence about today's schedule (say so if it's empty).
- due: one short sentence about what's due in the next few days.
- reply: one short sentence naming the emails that actually need a reply or action
  (ignore newsletters, news alerts and marketing).
- recruiting: one short sentence from the "recruiting" data, e.g. "2 follow-ups due, Visa re-check tomorrow,
  no recruiter mail". Mention interviews, missing thank-you notes and closed postings first if there are any.
- markets: one or two short sentences on the portfolio's day move, any holding that moved more than 3%,
  and notable insider buying (insider sales are usually routine, mention only unusually large ones).
  Empty string if there is no portfolio data. Facts only, no buy/sell advice or predictions.
- priorities (top level, NOT inside bullets): the 3 most important things to do today, each under 15 words.
Duplicate tasks may appear in several notes; treat them as one.

DATA:
{data}
"""


def find_claude():
    import shutil
    return shutil.which("claude") or str(Path.home() / ".local/bin/claude")


def get_briefing(cfg, data):
    import subprocess
    slim = {k: v for k, v in data.items() if k not in ("briefing", "portfolio", "insiders", "recruiting")}
    if "recruiting" in data:
        import recruiting
        slim["recruiting"] = recruiting.for_ai(data["recruiting"])
    if "insiders" in data:
        slim["insiders"] = insiders_for_ai(data["insiders"])
    cv = data.get("canvas", {})
    if cv.get("ok") and cv.get("items"):
        slim["canvas"] = {"ok": True, "items": [c for c in cv["items"] if not c.get("done")]}
    if "portfolio" in data:
        slim["portfolio"] = portfolio_for_ai(data["portfolio"])
    prompt = BRIEF_PROMPT.format(name=cfg["name"], data=json.dumps(slim, ensure_ascii=False))
    out = subprocess.run(
        [find_claude(), "-p", "--model", cfg["briefing"].get("model", "sonnet")],
        input=prompt, capture_output=True, text=True,
        timeout=cfg["briefing"].get("timeout_seconds", 60), cwd=ROOT,
    )
    if out.returncode != 0:
        raise RuntimeError(f"claude exited {out.returncode}: {out.stderr.strip()[:300]}")
    text = out.stdout
    brief, _ = json.JSONDecoder().raw_decode(text[text.index("{"):])   # ignore anything after the JSON
    if "priorities" not in brief and isinstance(brief.get("bullets"), dict):
        brief["priorities"] = brief["bullets"].pop("priorities", None)   # model sometimes nests it
    if not isinstance(brief.get("priorities"), list) or "bullets" not in brief:
        raise ValueError("unexpected briefing format")
    return brief


def save_brief_note(cfg, data):
    """Write 'Daily Brief YYYY-MM-DD.md' into the vault's inbox folder."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    ob = cfg["obsidian"]
    today = datetime.now(ZoneInfo(cfg["timezone"])).date().isoformat()
    folder = Path(ob["vault_path"]).expanduser() / ob.get("brief_folder", "00 Inbox")
    path = folder / f"Daily Brief {today}.md"
    b = data["briefing"]
    lines = [f"# Daily Brief {today}", ""]
    if b["ok"]:
        bl = b["items"]["bullets"]
        lines += ["## Briefing", f"- **Meetings:** {bl.get('meetings','')}",
                  f"- **Due soon:** {bl.get('due','')}", f"- **Needs a reply:** {bl.get('reply','')}"]
        if bl.get("recruiting"):
            lines += [f"- **Recruiting:** {bl['recruiting']}"]
        if bl.get("markets"):
            lines += [f"- **Markets:** {bl['markets']}"]
        lines += [
                  "", "## Top 3 priorities"]
        lines += [f"{i}. {p}" for i, p in enumerate(b["items"]["priorities"][:3], 1)]
    else:
        lines += ["Briefing unavailable."]
    cv = data.get("canvas", {})
    if cv.get("ok") and cv.get("items"):
        lines += ["", "## Class deadlines"] + [f"- {c['day']}: {c['title']} ({c['course']})" for c in cv["items"]]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


# ---------- HTML page ----------

CSS = """
:root{--bg:#0b0714;--bg2:#1a0f2e;--card:rgba(255,255,255,.045);--card2:rgba(255,255,255,.07);--line:rgba(255,255,255,.09);
--ink:#f4f0ff;--muted:#a99fc4;--accent:#a970ff;--accent2:#6d3cff;--pink:#e255d0;--cyan:#3fd6e8;--green:#4ade80;--warn:#ff7a9a;
--glow:0 0 0 1px rgba(169,112,255,.25),0 10px 40px -10px rgba(120,60,255,.45)}
@media (prefers-color-scheme:light){:root{--bg:#f3efff;--bg2:#e6dcff;--card:rgba(255,255,255,.75);--card2:#fff;--line:rgba(80,40,160,.12);
--ink:#1c1233;--muted:#6b5f88;--accent:#7a3cff;--accent2:#5b2ee6;--pink:#c2309f;--cyan:#0f9fb3;--green:#16a34a;--warn:#d6305a;
--glow:0 0 0 1px rgba(122,60,255,.18),0 10px 30px -12px rgba(122,60,255,.35)}}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;color:var(--ink);font:14.5px/1.45 "Inter",-apple-system,BlinkMacSystemFont,system-ui,sans-serif;
background:radial-gradient(900px 600px at 85% -10%,rgba(150,70,255,.35),transparent 60%),
radial-gradient(700px 500px at -10% 110%,rgba(226,85,208,.18),transparent 60%),linear-gradient(160deg,var(--bg2),var(--bg) 55%);background-attachment:fixed}
.wrap{max-width:1240px;margin:0 auto;padding:30px 22px 44px}
header{display:flex;justify-content:space-between;align-items:flex-end;flex-wrap:wrap;gap:12px;margin-bottom:22px}
h1{font-size:30px;margin:0;letter-spacing:-.02em;font-weight:700}
.sub{color:var(--muted);font-size:13.5px}
.pill{background:var(--card2);border:1px solid var(--line);border-radius:999px;padding:7px 14px;font-size:12.5px;color:var(--muted)}
.pill b{color:var(--ink);font-weight:600}
.dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--green);box-shadow:0 0 8px var(--green);margin-right:7px;vertical-align:1px}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin-bottom:16px}
.stat{position:relative;overflow:hidden;background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 18px;backdrop-filter:blur(14px)}
.stat::after{content:"";position:absolute;right:-30px;top:-30px;width:110px;height:110px;border-radius:50%;background:var(--c);opacity:.22;filter:blur(28px)}
.stat .ic{width:32px;height:32px;border-radius:9px;display:grid;place-items:center;background:color-mix(in srgb,var(--c) 22%,transparent);color:var(--c);font-size:16px;margin-bottom:12px}
.stat .lbl{color:var(--muted);font-size:13px}
.stat .val{font-size:28px;font-weight:700;letter-spacing:-.02em}
.stat .hint{font-size:12px;color:var(--c)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(360px,1fr));gap:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:18px 20px;backdrop-filter:blur(14px)}
.card.wide{grid-column:1/-1}
.card.hero{background:linear-gradient(135deg,rgba(109,60,255,.32),rgba(226,85,208,.14) 60%,var(--card));box-shadow:var(--glow);border-color:rgba(169,112,255,.35)}
h2{font-size:15px;font-weight:600;margin:0 0 12px;display:flex;justify-content:space-between;align-items:center;letter-spacing:-.01em}
h2 .n{font-size:12px;font-weight:600;color:var(--accent);background:color-mix(in srgb,var(--accent) 16%,transparent);border-radius:999px;padding:2px 9px}
ul{list-style:none;margin:0;padding:0}
li{padding:9px 0;border-top:1px solid var(--line);display:flex;gap:12px}
li:first-child{border-top:0}
.t{color:var(--muted);font-variant-numeric:tabular-nums;min-width:80px;flex-shrink:0;font-size:13px;padding-top:1px}
a{color:inherit;text-decoration:none}
a:hover .main{color:var(--accent)}
.main{display:block;transition:color .15s}
.meta{display:block;color:var(--muted);font-size:12.5px}
.empty{color:var(--muted);font-style:italic;margin:0}
.err{color:var(--warn);font-size:13px;margin:6px 0 0}
.brief{display:grid;grid-template-columns:1.6fr 1fr;gap:22px}
.brief p{margin:0 0 12px}
.lab{display:block;color:var(--accent);font-weight:600;font-size:11.5px;text-transform:uppercase;letter-spacing:.08em;margin-bottom:2px}
.prio{background:rgba(0,0,0,.18);border:1px solid var(--line);border-radius:14px;padding:14px 16px}
@media (prefers-color-scheme:light){.prio{background:rgba(255,255,255,.6)}}
ol{margin:4px 0 0;padding:0;list-style:none;counter-reset:p}
ol li{border:0;padding:6px 0;counter-increment:p;align-items:flex-start}
ol li::before{content:counter(p);flex-shrink:0;width:22px;height:22px;border-radius:7px;display:grid;place-items:center;font-size:12px;font-weight:700;color:#fff;background:linear-gradient(135deg,var(--accent2),var(--pink))}
.chip{background:color-mix(in srgb,var(--accent) 16%,transparent);color:var(--accent);border-radius:6px;padding:1px 7px;font-size:11.5px;white-space:nowrap}
.today{color:var(--warn);font-weight:600}
.tools{display:flex;flex-wrap:wrap;gap:10px}
.tools a{background:var(--card2);border:1px solid var(--line);border-radius:12px;padding:9px 16px;font-weight:500;transition:all .15s}
.tools a:hover{border-color:var(--accent);color:var(--accent);box-shadow:var(--glow)}
.tabs{display:inline-flex;gap:4px;background:var(--card);border:1px solid var(--line);border-radius:999px;padding:4px;margin-bottom:18px}
.tabs a{padding:7px 18px;border-radius:999px;color:var(--muted);font-weight:600;font-size:13.5px}
.tabs a.on{color:#fff;background:linear-gradient(135deg,var(--accent2),var(--pink));box-shadow:var(--glow)}
.up{color:var(--green)}.down{color:var(--warn)}
.scroll{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums;font-size:13.5px}
th{text-align:right;color:var(--muted);font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.05em;padding:8px 10px;border-bottom:1px solid var(--line)}
td{text-align:right;padding:9px 10px;border-bottom:1px solid var(--line);white-space:nowrap}
th:first-child,td:first-child{text-align:left}
tbody tr:hover{background:var(--card2)}
.bar{display:inline-block;width:60px;height:6px;border-radius:3px;background:var(--line);margin-right:8px;vertical-align:middle;overflow:hidden}
.bar i{display:block;height:100%;background:linear-gradient(90deg,var(--accent2),var(--pink))}
.donut{display:flex;gap:18px;align-items:center;flex-wrap:wrap}
.legend{flex:1;min-width:150px}.legend li{padding:4px 0;border:0;align-items:center;gap:8px}
.sw{width:10px;height:10px;border-radius:3px;flex-shrink:0}
svg.line{width:100%;height:180px;display:block}
.axis{display:flex;justify-content:space-between;color:var(--muted);font-size:12px;margin-top:6px}
ul.tasks li,ul.assign li{align-items:flex-start}
ul.flags .box{flex-shrink:0;width:16px;height:16px;margin-top:2px;border-radius:5px;border:1.5px solid var(--muted)}
.ins-chips{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px}
.ins-chip{background:var(--card2);border:1px solid var(--line);border-radius:10px;padding:5px 10px;font-size:12.5px}
.ticker{overflow:hidden;margin:0 0 18px;border:1px solid var(--line);border-radius:14px;background:var(--card);backdrop-filter:blur(14px);
-webkit-mask-image:linear-gradient(90deg,transparent,#000 6%,#000 94%,transparent);mask-image:linear-gradient(90deg,transparent,#000 6%,#000 94%,transparent)}
.ticker .track{display:inline-flex;white-space:nowrap;animation:scroll linear infinite;padding:10px 0}
.ticker:hover .track{animation-play-state:paused}
.ticker.calm{padding:10px 18px;-webkit-mask-image:none;mask-image:none}
.tk{padding:0 26px;font-size:13.5px;border-right:1px solid var(--line)}
.tk b{color:var(--accent);margin-right:6px}.tk em{font-style:normal;color:var(--muted);margin-left:6px}
.tk.hot em{color:var(--warn);font-weight:600}
@keyframes scroll{from{transform:translateX(0)}to{transform:translateX(-50%)}}
@media (prefers-reduced-motion:reduce){.ticker .track{animation:none;flex-wrap:wrap;white-space:normal}.ticker .track>span[aria-hidden]{display:none!important}}
.tick{flex-shrink:0;width:20px;height:20px;margin-top:1px;border-radius:6px;border:1.5px solid var(--accent);background:transparent;cursor:pointer;padding:0;transition:all .15s}
.tick:hover{background:color-mix(in srgb,var(--accent) 25%,transparent);box-shadow:var(--glow)}
li.busy{opacity:.5;pointer-events:none}
li.done .tick{background:linear-gradient(135deg,var(--accent2),var(--pink));border-color:transparent}
li.done .main{text-decoration:line-through;color:var(--muted)}
.btn{cursor:pointer;font:inherit;font-size:12.5px;color:var(--ink)}.btn:hover{border-color:var(--accent);color:var(--accent)}
.toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:var(--card2);border:1px solid var(--accent);box-shadow:var(--glow);
border-radius:12px;padding:10px 16px;font-size:13.5px;backdrop-filter:blur(14px);z-index:9}
.toast a{color:var(--accent);font-weight:600;text-decoration:underline}
@media (max-width:860px){.stats{grid-template-columns:repeat(2,1fr)}}
@media (max-width:720px){.brief{grid-template-columns:1fr}.grid{grid-template-columns:1fr}}
"""


def esc(s):
    import html
    return html.escape("" if s is None else str(s), quote=True)


def card(title, section, render_items, empty="Nothing here.", wide=False, count=True):
    cls = "card wide" if wide else "card"
    if not section.get("ok"):
        body = f'<p class="err">Couldn\'t load this section: {esc(section.get("error"))}</p>'
        n = ""
    else:
        items = section.get("items")
        n = f'<span class="n">{len(items)}</span>' if count and items else ""
        body = render_items(items) if items else f'<p class="empty">{esc(empty)}</p>'
    return f'<section class="{cls}"><h2>{esc(title)}{n}</h2>{body}</section>'


def link(url, inner):
    return f'<a href="{esc(url)}">{inner}</a>' if url else inner


def server_token():
    """Shared secret between the page and server.py, so other websites can't tick your tasks."""
    import secrets
    if is_demo():
        return "demo"
    path = ROOT / "data" / ".server_token"
    path.parent.mkdir(exist_ok=True)
    if not path.exists():
        path.write_text(secrets.token_hex(16))
        path.chmod(0o600)
    return path.read_text().strip()


DC = ' data-count="tasks"'
DONE_CLS = ' class="done"'

TASKS_JS = """<script>
(function(){
  var TOKEN = document.body.dataset.token, live = location.protocol.indexOf('http') === 0;
  var toast = document.getElementById('toast'), timer;
  function say(html, ms){ toast.innerHTML = html; toast.hidden = false; clearTimeout(timer);
    timer = setTimeout(function(){ toast.hidden = true; }, ms || 6000); }
  function call(path, body){
    return fetch(path, {method:'POST', headers:{'Content-Type':'application/json','X-Token':TOKEN}, body:JSON.stringify(body||{})})
      .then(function(r){ return r.json().then(function(j){ if(!r.ok) throw new Error(j.error || r.status); return j; }); });
  }
  function count(){ var n = document.querySelectorAll('ul.tasks li:not(.done)').length;
    document.querySelectorAll('[data-count=tasks]').forEach(function(e){ e.textContent = n; }); }
  document.querySelectorAll('ul.tasks .tick').forEach(function(b){
    b.addEventListener('click', function(){
      var li = b.closest('li');
      if(!live){ say('Ticking needs the helper: open <a href="http://localhost:8765/">localhost:8765</a>'); return; }
      li.classList.add('busy');
      call('/api/task', {file: li.dataset.file, line: +li.dataset.line, raw: li.dataset.raw, done: true}).then(function(){
        li.classList.remove('busy'); li.classList.add('done'); count();
        var u = document.createElement('a'); u.href = '#'; u.textContent = 'Undo';
        say('Marked done in Obsidian. '); toast.appendChild(u);
        u.onclick = function(e){ e.preventDefault();
          call('/api/task', {file: li.dataset.file, line: +li.dataset.line, raw: li.dataset.raw, done: false})
            .then(function(){ li.classList.remove('done'); count(); say('Undone.', 2500); })
            .catch(function(err){ say('Could not undo: ' + err.message); }); };
      }).catch(function(err){ li.classList.remove('busy'); say('Not changed: ' + err.message); });
    });
  });
  document.querySelectorAll('ul.assign .tick').forEach(function(b){
    b.addEventListener('click', function(){
      var li = b.closest('li'), done = !li.classList.contains('done');
      if(!live){ say('Ticking needs the helper: open <a href="http://localhost:8765/">localhost:8765</a>'); return; }
      li.classList.add('busy');
      call('/api/assignment', {uid: li.dataset.uid, done: done}).then(function(){
        li.classList.remove('busy'); li.classList.toggle('done', done);
        say(done ? 'Assignment marked done. It drops off the banner on the next refresh. Click the box again to undo.' : 'Marked as not done.', 4000);
      }).catch(function(err){ li.classList.remove('busy'); say('Not changed: ' + err.message); });
    });
  });
  var rb = document.getElementById('refresh');
  if(rb){ if(!live){ rb.hidden = true; } else rb.addEventListener('click', function(){
    rb.disabled = true; rb.textContent = 'Refreshing…';
    call('/api/refresh').then(function(){ location.reload(); })
      .catch(function(err){ rb.disabled = false; rb.textContent = 'Refresh'; say('Refresh failed: ' + err.message); });
  }); }
})();
</script>"""

TABS_JS = """<script>
(function(){
  function show(name){
    document.querySelectorAll('.tab').forEach(function(t){t.hidden = t.id !== 'tab-' + name;});
    document.querySelectorAll('.tabs a').forEach(function(a){a.classList.toggle('on', a.dataset.tab === name);});
  }
  document.querySelectorAll('.tabs a').forEach(function(a){
    a.addEventListener('click', function(e){e.preventDefault(); history.replaceState(null, '', '#' + a.dataset.tab); show(a.dataset.tab);});
  });
  var h = location.hash.slice(1);
  show(document.getElementById('tab-' + h) ? h : 'today');
})();
</script>"""

PALETTE = ["#a970ff", "#e255d0", "#3fd6e8", "#4ade80", "#ffb547", "#ff7a9a", "#6d8bff", "#c9a7ff"]


def money(x, sign=False):
    s = f"{abs(x):,.2f}"
    return (("+" if x >= 0 else "−") if sign else ("−" if x < 0 else "")) + "$" + s


def pct(x):
    return f"{'+' if x >= 0 else '−'}{abs(x):.2f}%"


def updown(x):
    return "up" if x >= 0 else "down"


def donut_svg(holdings, top=7):
    import math
    items = holdings[:top]
    rest = sum(h["weight"] for h in holdings[top:])
    parts = [(h["ticker"], h["weight"]) for h in items] + ([("Other", rest)] if rest > 0.01 else [])
    r, c = 70, 2 * math.pi * 70
    off, segs, legend = 0.0, [], []
    for i, (name, w) in enumerate(parts):
        col = PALETTE[i % len(PALETTE)] if name != "Other" else "var(--muted)"
        length = c * w / 100
        segs.append(f'<circle r="{r}" cx="90" cy="90" fill="none" stroke="{col}" stroke-width="22" '
                    f'stroke-dasharray="{max(length - 2, 0.1):.2f} {c:.2f}" stroke-dashoffset="{-off:.2f}" '
                    f'transform="rotate(-90 90 90)"><title>{esc(name)} {w:.1f}%</title></circle>')
        legend.append(f'<li><span class="sw" style="background:{col}"></span><span class="main">{esc(name)}</span>'
                      f'<span class="meta" style="margin-left:auto">{w:.1f}%</span></li>')
        off += length
    return ('<div class="donut"><svg viewBox="0 0 180 180" width="180" height="180" role="img" aria-label="Holdings split">'
            + "".join(segs) + '</svg><ul class="legend">' + "".join(legend) + "</ul></div>")


def line_svg(history):
    if len(history) < 2:
        return ('<p class="empty">The value chart starts today. It adds one point each morning, '
                'so you will see a line from tomorrow.</p>')
    w, h, pad = 640, 180, 8
    vals = [v for _, v in history]
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1
    pts = [(pad + i * (w - 2 * pad) / (len(vals) - 1), h - pad - (v - lo) / span * (h - 2 * pad)) for i, v in enumerate(vals)]
    path = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(pts))
    area = path + f" L{pts[-1][0]:.1f},{h} L{pts[0][0]:.1f},{h} Z"
    dots = "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="var(--accent)"><title>{d}: {money(v)}</title></circle>'
                   for (x, y), (d, v) in zip(pts, history))
    return (f'<svg viewBox="0 0 {w} {h}" class="line" preserveAspectRatio="none" role="img" aria-label="Portfolio value over time">'
            '<defs><linearGradient id="fade" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#a970ff" stop-opacity=".35"/>'
            '<stop offset="1" stop-color="#a970ff" stop-opacity="0"/></linearGradient></defs>'
            f'<path d="{area}" fill="url(#fade)"/><path d="{path}" fill="none" stroke="var(--accent)" stroke-width="2.5"/>{dots}</svg>'
            f'<div class="axis"><span>{esc(history[0][0])}</span><span>{money(lo)} – {money(hi)}</span><span>{esc(history[-1][0])}</span></div>')


def compact_usd(x):
    return f"${x/1e6:.1f}M" if x >= 1e6 else f"${x/1e3:.0f}K" if x >= 1e3 else f"${x:,.0f}"


def render_insiders(section, limit=15):
    if section.get("ok") and section.get("items") is None:
        return ""
    if not section.get("ok"):
        return f'<section class="card wide"><h2>Insider trades</h2><p class="err">Couldn\'t load: {esc(section.get("error"))}</p></section>'
    items = section["items"]
    if not items:
        return ('<section class="card wide"><h2>Insider trades · last 30 days</h2>'
                '<p class="empty">No open-market insider buys or sells in your stocks.</p></section>')
    by = {}
    for r in items:
        d = by.setdefault(r["ticker"], [0.0, 0.0])
        d[0 if r["action"] == "Bought" else 1] += r["value"]
    chips = "".join(
        f'<span class="ins-chip"><b>{esc(t)}</b>'
        + (f' <span class="up">▲ {compact_usd(b)}</span>' if b else "")
        + (f' <span class="down">▼ {compact_usd(sv)}</span>' if sv else "") + "</span>"
        for t, (b, sv) in sorted(by.items(), key=lambda kv: -(kv[1][0] + kv[1][1])))
    rows = "".join(
        f'<tr><td>{esc(r["date"] or r["filed"])}</td><td><b>{esc(r["ticker"])}</b></td>'
        f'<td style="text-align:left">{link(r["url"], f"""<span class="main">{esc(r["owner"])}</span>""")}<span class="meta">{esc(r["role"])}</span></td>'
        f'<td class="{"up" if r["action"] == "Bought" else "down"}">{esc(r["action"])}</td>'
        f'<td>{r["shares"]:,.0f}</td><td>{compact_usd(r["value"])}</td></tr>'
        for r in items[:limit])
    more = f'<p class="meta" style="margin-top:8px">Showing the {limit} most recent of {len(items)}.</p>' if len(items) > limit else ""
    return ('<section class="card wide"><h2>Insider trades in your stocks · last 30 days<span class="n">'
            f'{len(items)}</span></h2><div class="ins-chips">{chips}</div>'
            '<div class="scroll"><table><thead><tr><th style="text-align:left">Date</th><th>Stock</th>'
            '<th style="text-align:left">Insider</th><th>Action</th><th>Shares</th><th>Value</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>{more}'
            '<p class="meta" style="margin-top:8px">Source: SEC Form 4 filings (open-market buys and sells only). '
            'Most insider sales are pre-planned (10b5-1 plans) or for taxes, so they usually say little. '
            'Insider <em>buys</em> are rarer. ETFs and non-US companies (e.g. ASML) don\'t file Form 4.</p></section>')


def render_portfolio(section, insiders=None):
    if section.get("ok") and section.get("items") is None:
        return ""                                   # no portfolio.csv: no tab
    if not section.get("ok"):
        return (f'<div class="tab" id="tab-portfolio" hidden><section class="card">'
                f'<p class="err">Couldn\'t load the portfolio: {esc(section.get("error"))}</p></section></div>')
    s, hs = section["items"]["summary"], section["items"]["holdings"]
    tiles = [("$", "Total value", money(s["value"]), "incl. cash", "var(--accent)"),
             ("↕", "Today", money(s["day_usd"], True), pct(s["day_pct"]), "var(--green)" if s["day_usd"] >= 0 else "var(--warn)"),
             ("↗", "Total gain/loss", money(s["gain"], True), pct(s["gain_pct"]), "var(--green)" if s["gain"] >= 0 else "var(--warn)"),
             ("◎", "Invested", money(s["cost"]), f"{len(hs) - 1} positions", "var(--cyan)")]
    stats = '<div class="stats">' + "".join(
        f'<div class="stat" style="--c:{c}"><div class="ic">{i}</div><div class="lbl">{esc(l)}</div>'
        f'<div class="val">{esc(v)}</div><div class="hint">{esc(h)}</div></div>' for i, l, v, h, c in tiles) + "</div>"
    movers = sorted([h for h in hs if h["ticker"] != "CASH"], key=lambda h: -abs(h["day_pct"]))[:5]
    movers_html = "<ul>" + "".join(
        f'<li><span class="main" style="min-width:64px">{esc(h["ticker"])}</span>'
        f'<span class="{updown(h["day_pct"])}" style="margin-left:auto">{pct(h["day_pct"])}</span></li>' for h in movers) + "</ul>"
    rows = "".join(
        f'<tr><td><b>{esc(h["ticker"])}</b></td>'
        f'<td>{"" if h["shares"] is None else format(h["shares"], "g")}</td>'
        f'<td>{"" if h["price"] is None else money(h["price"])}</td>'
        f'<td>{money(h["value"])}</td>'
        f'<td class="{updown(h["day_pct"])}">{"" if h["ticker"] == "CASH" else pct(h["day_pct"])}</td>'
        f'<td class="{updown(h["gain"])}">{"" if h["ticker"] == "CASH" else money(h["gain"], True)}</td>'
        f'<td class="{updown(h["gain"])}">{"" if h["ticker"] == "CASH" else pct(h["gain_pct"])}</td>'
        f'<td><span class="bar"><i style="width:{min(h["weight"] * 4, 100):.1f}%"></i></span>{h["weight"]:.1f}%</td></tr>'
        for h in hs)
    table = ('<div class="scroll"><table><thead><tr><th>Ticker</th><th>Shares</th><th>Price</th><th>Value</th>'
             '<th>Today</th><th>Gain/loss</th><th>Return</th><th>Weight</th></tr></thead><tbody>' + rows + "</tbody></table></div>")
    note = (f'<p class="err">No price found for: {esc(", ".join(s["missing"]))}. Those are left out of the totals.</p>'
            if s["missing"] else "")
    return (f'<div class="tab" id="tab-portfolio" hidden>{stats}<div class="grid">'
            f'<section class="card wide hero"><h2>Portfolio value</h2>{line_svg(s["history"])}</section>'
            f'<section class="card"><h2>Holdings split</h2>{donut_svg(hs)}</section>'
            f'<section class="card"><h2>Biggest moves today</h2>{movers_html}</section>'
            f'<section class="card wide"><h2>Positions<span class="n">{len(hs)}</span></h2>{table}{note}'
            '<p class="meta" style="margin-top:10px">Prices from Yahoo Finance at build time (may be delayed). '
            'Shares and cost come from portfolio.csv: update it when you buy or sell.</p></section>'
            f'{render_insiders(insiders or {"ok": True, "items": None})}'
            "</div></div>")


def due_label(days):
    return "due today" if days <= 0 else "due tomorrow" if days == 1 else f"due in {days} days"


def render_ticker(cv):
    """Scrolling banner of open Canvas assignments with countdowns."""
    if not cv.get("ok") or not cv.get("items"):
        return ""
    items = [c for c in cv["items"] if not c.get("done")]
    if not items:
        return '<div class="ticker calm"><span class="tk">✓ All caught up on class work this week</span></div>'
    def one(c):
        urgent = " hot" if c["days_left"] <= 1 else ""
        code = c["course"].split(" - ")[0].replace("FA26: ", "").split(" Sec")[0] if c["course"] else ""
        return (f'<span class="tk{urgent}"><b>{esc(code)}</b> {esc(c["title"])} '
                f'<em>{esc(due_label(c["days_left"]))}</em></span>')
    run = "".join(one(c) for c in items)
    secs = max(20, 7 * len(items))
    return (f'<div class="ticker" aria-label="Upcoming assignments"><div class="track" style="animation-duration:{secs}s">'
            f'{run}<span aria-hidden="true" style="display:contents">{run}</span></div></div>')


def render_html(cfg, data):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo(cfg["timezone"]))
    hour = now.hour
    greet = "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"

    # Schedule = Google Calendar events + Canvas items dated today
    cal, cv = data["calendar"], data["canvas"]
    sched = {"ok": cal.get("ok") or cv.get("ok"), "error": cal.get("error"), "items": []}
    if cal.get("ok"):
        sched["items"] += [dict(e, src="Calendar") for e in cal["items"]]
    cls = data.get("classes", {})
    if cls.get("ok") and cls.get("items"):
        sched["ok"] = True
        sched["items"] += [dict(c, src="Class") for c in cls["items"]]
    if cv.get("ok") and cv.get("items"):
        sched["items"] += [dict(c, src="Canvas") for c in cv["items"] if c["today"]]
    schedule = card("Today's schedule", sched, lambda items: "<ul>" + "".join(
        f'<li><span class="t">{esc(e["time"])}</span>{link(e.get("url"), f"""<span><span class="main">{esc(e["title"])}</span><span class="meta">{esc(e.get("course") or e["src"])}</span></span>""")}</li>'
        for e in items) + "</ul>", empty="Nothing scheduled today.", count=False)
    if cal.get("ok") is False:
        schedule = schedule.replace("</section>", f'<p class="err">Google Calendar: {esc(cal.get("error"))}</p></section>', 1)

    # Briefing
    b = data["briefing"]
    if b.get("ok"):
        bl, pr = b["items"]["bullets"], b["items"]["priorities"][:3]
        brief_body = ('<div class="brief"><div>'
                      f'<p><span class="lab">Meetings</span>{esc(bl.get("meetings"))}</p>'
                      f'<p><span class="lab">Due soon</span>{esc(bl.get("due"))}</p>'
                      f'<p><span class="lab">Needs a reply</span>{esc(bl.get("reply"))}</p>'
                      + (f'<p><span class="lab">Recruiting</span>{esc(bl["recruiting"])}</p>' if bl.get("recruiting") else "")
                      + (f'<p><span class="lab">Markets</span>{esc(bl["markets"])}</p>' if bl.get("markets") else "")
                      + '</div>'
                      '<div class="prio"><span class="lab">Top 3 priorities</span><ol>'
                      + "".join(f"<li>{esc(p)}</li>" for p in pr) + "</ol></div></div>")
    else:
        brief_body = '<p class="empty">Briefing unavailable.</p>'
    briefing = f'<section class="card wide hero"><h2>✦ AI briefing</h2>{brief_body}</section>'

    gmail = card("Unread email", data["gmail"], lambda items: "<ul>" + "".join(
        f'<li><span class="t">{esc(m["time"].split(", ")[-1])}</span>{link(m["url"], f"""<span><span class="main">{esc(m["subject"])}</span><span class="meta">{esc(m["sender"])} · {esc(m["time"])}</span></span>""")}</li>'
        for m in items) + "</ul>", empty="Inbox zero. Nice.")

    if cv.get("ok") and cv.get("items") is None:
        deadlines = ""          # no Canvas URL configured: skip the card entirely
    else:
        deadlines = card(f'Class deadlines · next {cfg["canvas"].get("days_ahead", 7)} days', cv, lambda items: '<ul class="assign">' + "".join(
            f'<li data-uid="{esc(c["uid"])}"{DONE_CLS if c.get("done") else ""}><button class="tick" title="Mark done" aria-label="Mark done"></button>'
            f'<span class="t{" today" if c["today"] else ""}">{"Today" if c["today"] else esc(c["day"])}</span>{link(c.get("url"), f"""<span><span class="main">{esc(c["title"])}</span><span class="meta">{esc(c["course"])}</span></span>""")}</li>'
            for c in items) + "</ul>", empty="Nothing due. Enjoy it.")

    tasks = card("Tasks from Obsidian", data["tasks"], lambda items: '<ul class="tasks">' + "".join(
        f'<li data-file="{esc(t["file"])}" data-line="{t["line"]}" data-raw="{esc(t["raw"])}">'
        f'<button class="tick" title="Mark done" aria-label="Mark done"></button>'
        f'{link(t["url"], f"""<span><span class="main">{esc(t["text"])}</span><span class="meta">{esc(t["note"])} <span class="chip">{esc(t["folder"])}</span></span></span>""")}</li>'
        for t in items) + "</ul>", empty="No open tasks.", wide=True)

    tools = [("Gmail", "https://mail.google.com/"), ("Google Calendar", "https://calendar.google.com/"),
             ("Google Drive", "https://drive.google.com/"),
             ("Obsidian", f"obsidian://open?vault={quote(cfg['obsidian']['vault_name'])}")]
    if cfg.get("canvas", {}).get("ics_url"):
        from urllib.parse import urlparse
        tools.append(("Canvas", f"https://{urlparse(cfg['canvas']['ics_url']).netloc}/"))
    tools_html = '<section class="card wide"><h2>Connected tools</h2><div class="tools">' + "".join(
        f'<a href="{esc(u)}">{esc(n)}</a>' for n, u in tools) + "</div></section>"

    def count(sec):
        return len(sec.get("items") or []) if sec.get("ok") else "–"
    due_soon = [c for c in (cv.get("items") or []) if cv.get("ok") and not c.get("done")]
    tiles = [("◷", "Today's events", count(sched), "on your schedule", "var(--cyan)"),
             ("◆", "Due this week", len(due_soon) if cv.get("ok") else "–",
              f"{sum(1 for c in due_soon if c['today'])} due today" if cv.get("ok") else "Canvas off", "var(--pink)"),
             ("✉", "Unread email", count(data["gmail"]), "in your inbox", "var(--accent)"),
             ("✓", "Open tasks", count(data["tasks"]), "across your vault", "var(--green)")]
    stats = '<div class="stats">' + "".join(
        f'<div class="stat" style="--c:{c}"><div class="ic">{i}</div><div class="lbl">{esc(l)}</div>'
        f'<div class="val"{DC if l == "Open tasks" else ""}>{esc(v)}</div><div class="hint">{esc(h)}</div></div>' for i, l, v, h, c in tiles) + "</div>"

    ticker = render_ticker(cv)
    portfolio_tab = render_portfolio(data.get("portfolio", {}), data.get("insiders"))
    import recruiting
    recruiting_tab = recruiting.render_tab(cfg, data["recruiting"], esc, card, link) if "recruiting" in data else ""
    tabs_nav = ('<nav class="tabs"><a href="#today" data-tab="today" class="on">Today</a>'
                + ('<a href="#portfolio" data-tab="portfolio">Portfolio</a>' if portfolio_tab else "")
                + ('<a href="#recruiting" data-tab="recruiting">Recruiting</a>' if recruiting_tab else "") + "</nav>")

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark"><title>Today · {esc(now.strftime('%b %-d'))}</title>
<style>{CSS}</style></head><body data-token="{esc(server_token())}"><div class="wrap">
<header><div><h1>{greet}, {esc(cfg['name'])}</h1><div class="sub">{esc(now.strftime('%A, %B %-d, %Y'))} · here\'s your day</div></div>
<div style="display:flex;gap:8px;align-items:center"><button id="refresh" class="pill btn">Refresh</button><div class="pill"><span class="dot"></span>Last updated <b>{esc(now.strftime('%-I:%M %p'))}</b></div></div></header>
{ticker}{tabs_nav}<div class="tab" id="tab-today">{stats}<div class="grid">{briefing}{schedule}{deadlines}{gmail}{tasks}{tools_html}</div></div>
{portfolio_tab}{recruiting_tab}
<div id="toast" class="toast" hidden></div>
</div>{TABS_JS}{TASKS_JS}</body></html>"""


def open_dashboard(out):
    """Open via the local helper if it's running (so tasks can be ticked), else the file."""
    import subprocess
    import urllib.request
    url = "http://localhost:8765/"
    try:
        urllib.request.urlopen(url, timeout=2)
    except Exception:
        url = str(out)
    subprocess.run(["open", url])


def main_demo():
    import subprocess
    import demo
    cfg = load_config()
    out = ROOT / "dashboard.demo.html"
    out.write_text(render_html(cfg, demo.build(cfg)), encoding="utf-8")
    print(f"Demo page written to {out}", file=sys.stderr)
    if "--open" in sys.argv:
        subprocess.run(["open", str(out)])


def main():
    if is_demo():
        return main_demo()
    cfg = load_config()
    data = {"tasks": safe("tasks", get_obsidian_tasks, cfg)}
    g = safe("google", google_creds)
    if g["ok"]:
        data["calendar"] = safe("calendar", get_calendar, cfg, g["items"])
        data["gmail"] = safe("gmail", get_gmail, cfg, g["items"])
    else:
        data["calendar"] = data["gmail"] = g
    data["classes"] = safe("classes", get_classes, cfg)
    data["canvas"] = mark_done_assignments(safe("canvas", get_canvas, cfg))
    data["portfolio"] = safe("portfolio", get_portfolio, cfg)
    data["insiders"] = safe("insiders", get_insiders, cfg, data["portfolio"])
    import recruiting
    data["recruiting"] = recruiting.collect(cfg, g["items"] if g["ok"] else None, safe)
    data["briefing"] = safe("briefing", get_briefing, cfg, data)
    note = safe("brief note", save_brief_note, cfg, data)
    print(f"Brief note: {note.get('items') or note.get('error')}", file=sys.stderr)
    out = ROOT / "dashboard.html"
    out.write_text(render_html(cfg, data), encoding="utf-8")
    print(f"Wrote {out}", file=sys.stderr)
    if "--open" in sys.argv:
        open_dashboard(out)
    if "--json" in sys.argv:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    return data


if __name__ == "__main__":
    sys.modules["build_dashboard"] = sys.modules["__main__"]     # demo.py patches this module
    main()
