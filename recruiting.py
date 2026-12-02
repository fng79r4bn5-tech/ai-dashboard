"""Internship recruiting section of the dashboard.

Reads (never writes) an application-tracker Google Sheet, a few vault
notes, Gmail and Calendar. Each card's data comes from its own function, so one
failing card doesn't break the others.
"""
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from vault_io import read_note

ROOT = Path(__file__).resolve().parent
SHEET_CACHE = ROOT / "data" / "sheet_cache.json"

STAGES = ["APPLIED", "PASSED SCREEN", "INTERVIEW", "FINAL ROUND", "OFFER"]
PIPELINE_SECTIONS = ["ACT THIS WEEK", "OPENS SOON", "OPEN NOW", "OPENS IN 1-2 MONTHS", "OPENS LATER"]


# ---------- Google Sheet (read-only, cached) ----------

def _rows_to_dicts(rows, first_col):
    """Find the header row by its text (row 1 holds counters), return rows below it as dicts."""
    for i, r in enumerate(rows):
        if r and r[0].strip().upper() == first_col:
            header = [h.strip().upper() for h in r]
            return header, rows[i + 1:]
    raise ValueError(f"couldn't find the header row starting with {first_col}")


def parse_applied(rows):
    header, body = _rows_to_dicts(rows, "COMPANY")
    out = []
    for r in body:
        if not any(c.strip() for c in r):
            continue
        d = {h: (r[j].strip() if j < len(r) else "") for j, h in enumerate(header)}
        if d.get("COMPANY"):
            out.append(d)
    return out


def parse_pipeline(rows):
    header, body = _rows_to_dicts(rows, "STATUS")
    out, section = [], ""
    for r in body:
        cells = [c.strip() for c in r]
        if not any(cells):
            continue
        if cells[0].upper() in PIPELINE_SECTIONS and not any(cells[1:]):
            section = cells[0].upper()
            continue
        d = {h: (cells[j] if j < len(cells) else "") for j, h in enumerate(header)}
        d["SECTION"] = section
        if d.get("COMPANY"):
            out.append(d)
    return out


def get_sheet(cfg, creds):
    """Read both tabs. On failure, fall back to the last good read, marked stale."""
    from googleapiclient.discovery import build
    sid = cfg["recruiting"]["sheet_id"]
    try:
        svc = build("sheets", "v4", credentials=creds, cache_discovery=False)
        res = svc.spreadsheets().values().batchGet(
            spreadsheetId=sid, ranges=["'Applied'", "'Pipeline'"]).execute()
        applied_rows, pipeline_rows = (v.get("values", []) for v in res["valueRanges"])
        data = {"applied": parse_applied(applied_rows), "pipeline": parse_pipeline(pipeline_rows),
                "fetched_at": datetime.now().isoformat(timespec="minutes"), "stale": False}
        SHEET_CACHE.parent.mkdir(exist_ok=True)
        SHEET_CACHE.write_text(json.dumps(data))
        SHEET_CACHE.chmod(0o600)
        return data
    except Exception as e:
        if SHEET_CACHE.exists():
            data = json.loads(SHEET_CACHE.read_text())
            data["stale"], data["stale_reason"] = True, str(e)[:200]
            print(f"[recruiting] Sheet unreachable, using cache from {data['fetched_at']}: {e}", file=sys.stderr)
            return data
        raise


# ---------- Date parsing for the Sheet's free-text dates ----------

def parse_date(s, today=None):
    """'2026-10-14', 'by 2026-10-14', 'before 2026-08-17', '10/14', 'Oct 27, 2026' -> date, else None."""
    today = today or date.today()
    s = (s or "").strip()
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        return date(int(m[1]), int(m[2]), int(m[3]))
    m = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", s)
    if m:
        y = int(m[3]) if m[3] else today.year
        y = y + 2000 if y < 100 else y
        return date(y, int(m[1]), int(m[2]))
    m = re.search(r"\b([A-Z][a-z]{2})[a-z]*\.? (\d{1,2})(?:, (\d{4}))?", s)
    if m:
        try:
            return datetime.strptime(f"{m[1]} {m[2]} {m[3] or today.year}", "%b %d %Y").date()
        except ValueError:
            return None
    return None


# ---------- Card 1: Pipeline ----------

def pipeline_summary(sheet):
    apps = sheet["applied"]
    counts = {s: 0 for s in STAGES + ["REJECTED", "OTHER"]}
    for a in apps:
        st = a.get("STAGE", "").upper()
        counts[st if st in counts else "OTHER"] += 1
    reached = lambda i: sum(counts[s] for s in STAGES[i:])          # at this stage or later
    total = len(apps)
    screen, interview = reached(1), reached(2)
    return {
        "total": total, "rejected": counts["REJECTED"], "active": total - counts["REJECTED"],
        "by_stage": {k: v for k, v in counts.items() if v or k in STAGES},
        "applied_to_screen": screen / total * 100 if total else 0.0,
        "screen_to_interview": interview / screen * 100 if screen else None,
        "stale": sheet.get("stale", False), "fetched_at": sheet.get("fetched_at"),
    }


# ---------- Card 2: Follow-ups due ----------

def followups_due(sheet, today=None):
    today = today or date.today()
    out = []
    for a in sheet["applied"]:
        if a.get("STAGE", "").upper() == "REJECTED":
            continue
        due = parse_date(a.get("FOLLOW UP BY"), today)
        if due and due <= today:
            out.append({"company": a["COMPANY"], "role": a.get("ROLE", ""), "due": due.isoformat(),
                        "days_over": (today - due).days, "next_step": a.get("NEXT STEP", "")})
    return sorted(out, key=lambda x: x["due"])


# ---------- Card 3: Act this week ----------

def act_this_week(sheet, verify=None):
    closed = {c["req"]: c for c in (verify or {}).get("closed", [])}
    out = []
    for p in sheet["pipeline"]:
        if p["SECTION"] not in ("ACT THIS WEEK", "OPEN NOW"):
            continue
        hit = next((c for req, c in closed.items() if req and (req in p.get("ROLE", "") or req in p.get("LINK", ""))), None)
        out.append({"section": p["SECTION"], "status": p.get("STATUS", ""), "company": p["COMPANY"],
                    "role": p.get("ROLE", ""), "location": p.get("LOCATION", ""), "timing": p.get("TIMING", ""),
                    "link": p.get("LINK", ""), "closed": bool(hit), "closed_note": hit["line"] if hit else ""})
    return out


# ---------- Card 4: Re-checks (from internship-pipeline.md) ----------

def rechecks(cfg, today=None):
    today = today or date.today()
    vault = Path(cfg["obsidian"]["vault_path"]).expanduser()
    note = vault / cfg["recruiting"].get("pipeline_note", "01 Projects/internship-pipeline.md")
    text = read_note(note, encoding="utf-8")
    m = re.search(r"^## Re-check schedule\s*$(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not m:
        raise ValueError("no '## Re-check schedule' section in internship-pipeline.md")
    out = []
    for line in m.group(1).splitlines():
        b = re.match(r"\s*-\s+\*\*(.+?):\*\*\s*(.*)", line)
        if not b:
            continue
        label, what = b.group(1).strip(), b.group(2).strip()
        d = parse_date(label, today)
        if not d:                                          # month only, e.g. "November" -> the 1st
            try:
                mo = datetime.strptime(label[:3], "%b").month
                y = today.year + (1 if mo < today.month else 0)
                d = date(y, mo, 1)
            except ValueError:
                continue
        elif d < today - timedelta(days=180):               # "01/05" written in October means next January
            d = d.replace(year=d.year + 1)
        out.append({"label": label, "date": d.isoformat(), "days": (d - today).days, "what": what})
    return sorted(out, key=lambda x: x["date"])


# ---------- Card 7: Open flags (from internship-search-handoff.md) ----------

def open_flags(cfg):
    vault = Path(cfg["obsidian"]["vault_path"]).expanduser()
    note = vault / cfg["recruiting"].get("handoff_note", "03 Resources/internship-search-handoff.md")
    text = read_note(note, encoding="utf-8")
    m = re.search(r"\*\*Open flags:\*\*\s*(.+)", text)
    if not m:
        raise ValueError("no '**Open flags:**' line in internship-search-handoff.md")
    body = m.group(1).strip().rstrip(".")
    items = []
    for part in re.split(r";\s*", body):
        part = re.sub(r"^(and\s+)", "", part.strip()).strip()
        if part:
            items.append(part[0].upper() + part[1:])
    return {"items": items, "note": note.stem}


# ---------- Card 6: Recruiter mail (SJSU Gmail + optional iCloud) ----------

def _companies(sheet):
    names = {a["COMPANY"] for a in sheet["applied"]} | {p["COMPANY"] for p in sheet["pipeline"]}
    return sorted(n for n in names if n)


def _matches(sender, subject, cfg, companies):
    rc = cfg["recruiting"]
    s, subj = sender.lower(), subject.lower()
    if any(w in subj for w in rc.get("recruiter_ignore_subjects", [])):
        return None
    addr = re.search(r"@([\w.-]+)", s)
    dom = addr.group(1) if addr else ""
    if any(dom == d or dom.endswith("." + d) for d in rc["recruiter_domains"]):
        return "ATS / job site"
    if any(w in subj for w in rc["recruiting_subject_words"]):
        for c in companies:
            first = c.lower().split()[0]
            if c.lower() in s or (len(first) > 3 and re.search(rf"\b{re.escape(first)}\b", s)):
                return c
    return None


def recruiter_mail_gmail(cfg, creds, sheet):
    from email.utils import parseaddr, parsedate_to_datetime
    from googleapiclient.discovery import build
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(cfg["timezone"])
    rc, companies = cfg["recruiting"], _companies(sheet)
    froms = [f"from:{d}" for d in rc["recruiter_domains"]] + [f'from:"{c}"' for c in companies]
    q = f"is:unread in:inbox newer_than:{rc.get('recruiter_days', 30)}d ({' OR '.join(froms)})"
    svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
    ids = svc.users().messages().list(userId="me", q=q, maxResults=50).execute().get("messages", [])
    out = []
    for m in ids:
        msg = svc.users().messages().get(userId="me", id=m["id"], format="metadata",
                                         metadataHeaders=["From", "Subject", "Date"]).execute()
        h = {x["name"]: x["value"] for x in msg["payload"]["headers"]}
        why = _matches(h.get("From", ""), h.get("Subject", ""), cfg, companies)
        if not why:
            continue
        name, addr = parseaddr(h.get("From", ""))
        try:
            when = parsedate_to_datetime(h["Date"]).astimezone(tz)
        except Exception:
            when = None
        out.append({"inbox": "SJSU", "sender": name or addr, "address": addr, "subject": h.get("Subject", ""),
                    "match": why, "when": when.isoformat() if when else "",
                    "url": f"https://mail.google.com/mail/u/0/#inbox/{msg['threadId']}"})
    return out


# iCloud Mail, read-only over IMAP. The app-specific password lives in the macOS Keychain
# (service "ai-dashboard-icloud"), never in a file. EXAMINE + BODY.PEEK never change read/unread flags.

KEYCHAIN_SERVICE = "ai-dashboard-icloud"


def icloud_login(cfg):
    import imaplib
    import subprocess
    user = cfg.get("icloud", {}).get("address", "")
    if not user:
        return None
    pw = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", user, "-w"],
                        capture_output=True, text=True)
    if pw.returncode != 0:
        return None
    imap = imaplib.IMAP4_SSL("imap.mail.me.com", 993, timeout=20)
    imap.login(user, pw.stdout.strip())
    return imap


def _imap_headers(imap, folder, criteria, limit=60):
    import email
    from email.header import decode_header, make_header
    typ, _ = imap.select(f'"{folder}"', readonly=True)        # EXAMINE: read-only
    if typ != "OK":
        raise RuntimeError(f"can't open iCloud folder {folder}")
    typ, data = imap.search(None, *criteria)
    nums = data[0].split()[-limit:]
    out = []
    for n in reversed(nums):
        typ, msg = imap.fetch(n, "(BODY.PEEK[HEADER.FIELDS (FROM TO CC SUBJECT DATE MESSAGE-ID)])")
        hdr = email.message_from_bytes(msg[0][1])
        dec = lambda v: str(make_header(decode_header(v or "")))
        out.append({k: dec(hdr.get(k)) for k in ("From", "To", "Cc", "Subject", "Date", "Message-ID")})
    return out


def recruiter_mail_icloud(cfg, sheet):
    from email.utils import parseaddr, parsedate_to_datetime
    from zoneinfo import ZoneInfo
    imap = icloud_login(cfg)
    if imap is None:
        return None                                           # not connected: card shows a setup hint
    tz, companies = ZoneInfo(cfg["timezone"]), _companies(sheet)
    since = (date.today() - timedelta(days=cfg["recruiting"].get("recruiter_days", 30))).strftime("%d-%b-%Y")
    try:
        rows = _imap_headers(imap, "INBOX", ["UNSEEN", "SINCE", since])
    finally:
        imap.logout()
    out = []
    for h in rows:
        why = _matches(h["From"], h["Subject"], cfg, companies)
        if not why:
            continue
        name, addr = parseaddr(h["From"])
        try:
            when = parsedate_to_datetime(h["Date"]).astimezone(tz).isoformat()
        except Exception:
            when = ""
        out.append({"inbox": "iCloud", "sender": name or addr, "address": addr, "subject": h["Subject"],
                    "match": why, "when": when, "url": "message:" + h["Message-ID"].strip()})
    return out


# ---------- Card 5: Interviews + thank-you check ----------

INTERVIEW_WORDS = re.compile(r"\binterview|phone screen|superday|hirevue|final round|recruiter (call|chat)\b", re.I)


def _event_company(title, companies):
    t = title.lower()
    for c in companies:
        first = c.lower().split()[0]
        if c.lower() in t or (len(first) > 3 and re.search(rf"\b{re.escape(first)}\b", t)):
            return c
    return None


def _calendar_events(cfg, creds, start, end):
    from googleapiclient.discovery import build
    svc = build("calendar", "v3", credentials=creds, cache_discovery=False)
    res = svc.events().list(calendarId="primary", timeMin=start.isoformat(), timeMax=end.isoformat(),
                            singleEvents=True, orderBy="startTime", maxResults=250).execute()
    return res.get("items", [])


def _sent_to_domain(cfg, creds, domain, after, before):
    """True if any email was sent to @domain between after and before (SJSU Gmail Sent, plus iCloud Sent)."""
    from googleapiclient.discovery import build
    svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
    q = f"in:sent to:{domain} after:{int(after.timestamp())} before:{int(before.timestamp())}"
    if svc.users().messages().list(userId="me", q=q, maxResults=1).execute().get("messages"):
        return True
    try:
        imap = icloud_login(cfg)
    except Exception as e:                                    # iCloud problem shouldn't break the Interviews card
        print(f"[recruiting] iCloud Sent not checked: {e}", file=sys.stderr)
        return False
    if imap is None:
        return False
    try:
        rows = _imap_headers(imap, "Sent Messages", ["SINCE", after.strftime("%d-%b-%Y")])
    finally:
        imap.logout()
    from email.utils import parsedate_to_datetime
    for h in rows:
        try:
            when = parsedate_to_datetime(h["Date"])
        except Exception:
            continue
        if after <= when <= before and ("@" + domain) in (h["To"] + " " + h["Cc"]).lower():
            return True
    return False


def interviews(cfg, creds, sheet):
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(cfg["timezone"])
    me = {e.lower() for e in cfg["recruiting"].get("my_emails", [])}
    companies = _companies(sheet)
    now = datetime.now(tz)
    start_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    lookback = cfg["recruiting"].get("thank_you_lookback_days", 14)
    events = _calendar_events(cfg, creds, start_today - timedelta(days=lookback), start_today + timedelta(days=8))
    upcoming, past = [], []
    for ev in events:
        title = ev.get("summary", "")
        company = _event_company(title, companies)
        if not (company or INTERVIEW_WORDS.search(title)):
            continue
        s, e = ev["start"], ev["end"]
        st = datetime.fromisoformat(s.get("dateTime") or s["date"] + "T09:00:00")
        en = datetime.fromisoformat(e.get("dateTime") or e["date"] + "T09:00:00")
        st, en = (st if st.tzinfo else st.replace(tzinfo=tz)).astimezone(tz), (en if en.tzinfo else en.replace(tzinfo=tz)).astimezone(tz)
        guests = [a["email"].lower() for a in ev.get("attendees", []) if a.get("email") and a["email"].lower() not in me]
        own = {x.split("@")[1] for x in me}
        domains = sorted({g.split("@")[1] for g in guests} - own - {"gmail.com", "icloud.com", "group.calendar.google.com"})
        item = {"title": title, "company": company or "", "start": st.isoformat(), "url": ev.get("htmlLink", ""),
                "days": (st.date() - now.date()).days, "domains": domains}
        if en <= now:
            if not domains:
                item["thank_you"] = "unknown"            # no company email on the invite to check against
            else:
                sent = any(_sent_to_domain(cfg, creds, d, en, en + timedelta(hours=24)) for d in domains)
                item["thank_you"] = "sent" if sent else ("missing" if now > en + timedelta(hours=24) else "due")
            past.append(item)
        else:
            upcoming.append(item)
    stage_rows = [{"company": a["COMPANY"], "role": a.get("ROLE", ""), "stage": a["STAGE"], "next_step": a.get("NEXT STEP", "")}
                  for a in sheet["applied"] if a.get("STAGE", "").upper() in ("INTERVIEW", "FINAL ROUND")]
    vault_name = cfg["obsidian"]["vault_name"]
    prep = cfg["recruiting"].get("prep_note", "03 Resources/interview-prep.md").rsplit(".md", 1)[0]
    from urllib.parse import quote
    return {"stage_rows": stage_rows, "upcoming": upcoming, "past": past,
            "prep_url": f"obsidian://open?vault={quote(vault_name)}&file={quote(prep)}"}


# ---------- Collect everything (each card on its own) ----------

def collect(cfg, creds, safe):
    """Returns {card_name: {"ok":..., "items"/"error":...}} plus the sheet status."""
    sheet_r = safe("recruiting sheet", get_sheet, cfg, creds) if creds else {"ok": False, "error": "Google sign-in failed"}
    sheet = sheet_r.get("items") if sheet_r["ok"] else None
    empty = {"applied": [], "pipeline": []}
    need_sheet = lambda fn, *a: safe(fn.__name__, fn, *a) if sheet else {"ok": False, "error": sheet_r.get("error")}
    verify = load_verify()
    rec = {
        "sheet": {"ok": sheet_r["ok"], "stale": bool(sheet and sheet.get("stale")),
                  "fetched_at": sheet.get("fetched_at") if sheet else None, "error": sheet_r.get("error")},
        "pipeline": need_sheet(pipeline_summary, sheet),
        "followups": need_sheet(followups_due, sheet),
        "act": need_sheet(act_this_week, sheet, verify),
        "rechecks": safe("rechecks", rechecks, cfg),
        "interviews": safe("interviews", interviews, cfg, creds, sheet or empty) if creds else {"ok": False, "error": "Google sign-in failed"},
        "mail_sjsu": safe("recruiter mail", recruiter_mail_gmail, cfg, creds, sheet or empty) if creds else {"ok": False, "error": "Google sign-in failed"},
        "mail_icloud": safe("icloud mail", recruiter_mail_icloud, cfg, sheet or empty),
        "flags": safe("open flags", open_flags, cfg),
        "verify": verify,
    }
    return rec


def for_ai(rec):
    """Short, factual recruiting summary for the morning briefing."""
    out = {}
    g = lambda k: rec[k]["items"] if rec.get(k, {}).get("ok") else None
    if g("pipeline"):
        p = g("pipeline")
        out["pipeline"] = {"total": p["total"], "active": p["active"], "rejected": p["rejected"], "by_stage": p["by_stage"]}
    if g("followups") is not None:
        out["followups_due"] = [f"{f['company']}: {f['next_step']} (due {f['due']})" for f in g("followups")]
    if g("act") is not None:
        out["apply_now"] = [f"{a['company']} {a['role']}" + (" (POSTING CLOSED)" if a["closed"] else "") for a in g("act")]
    if g("rechecks") is not None:
        out["rechecks_next_7_days"] = [f"{r['label']} ({'overdue' if r['days'] < 0 else 'today' if r['days'] == 0 else 'in ' + str(r['days']) + ' days'}): {r['what'][:80]}"
                                       for r in g("rechecks") if r["days"] <= 7]
    if g("interviews"):
        iv = g("interviews")
        out["interviews_upcoming"] = [f"{x['title']} in {x['days']} days" for x in iv["upcoming"]]
        out["thank_you_missing"] = [x["title"] for x in iv["past"] if x.get("thank_you") in ("missing", "due")]
    mail = (g("mail_sjsu") or []) + (g("mail_icloud") or [])
    out["unread_recruiter_mail"] = [f"{m['sender']}: {m['subject']}" for m in mail[:8]]
    if rec.get("sheet", {}).get("stale"):
        out["note"] = "tracker data is from a cached read: " + str(rec["sheet"].get("fetched_at"))
    return out


# ---------- Nightly posting check results (written by verify_postings.py) ----------

VERIFY_PATH = ROOT / "data" / "verify_latest.json"


def load_verify():
    try:
        return json.loads(VERIFY_PATH.read_text())
    except Exception:
        return None


# ---------- HTML ----------

def render_tab(cfg, rec, esc, card, link):
    def days_txt(d):
        return "today" if d == 0 else "tomorrow" if d == 1 else f"in {d} days" if d > 0 else f"{-d} days overdue"

    sheet = rec["sheet"]
    if sheet.get("stale"):
        banner = (f'<p class="err" style="margin:0 0 14px">Google Sheet unreachable: showing the last good read from '
                  f'{esc(sheet["fetched_at"])} (stale).</p>')
    elif not sheet["ok"]:
        banner = f'<p class="err" style="margin:0 0 14px">Couldn\'t read the tracker Sheet: {esc(sheet.get("error"))}</p>'
    else:
        banner = ""
    stale_tag = ' <span class="chip">stale</span>' if sheet.get("stale") else ""

    # 1 Pipeline
    def pipe(p):
        stages = "".join(f'<li><span class="main">{esc(k.title())}</span><span class="meta" style="margin-left:auto">{v}</span></li>'
                         for k, v in p["by_stage"].items())
        s2i = "n/a" if p["screen_to_interview"] is None else f'{p["screen_to_interview"]:.0f}%'
        return (f'<div class="stats" style="grid-template-columns:repeat(3,1fr);margin-bottom:10px">'
                + "".join(f'<div class="stat" style="--c:{c}"><div class="lbl">{l}</div><div class="val">{v}</div></div>'
                          for l, v, c in [("Total", p["total"], "var(--accent)"), ("Active", p["active"], "var(--green)"),
                                          ("Rejected", p["rejected"], "var(--warn)")])
                + f'</div><ul>{stages}</ul><p class="meta" style="margin-top:8px">Applied → screen: '
                f'<b>{p["applied_to_screen"]:.0f}%</b> · Screen → interview: <b>{s2i}</b></p>')
    c1 = card("Pipeline", rec["pipeline"], pipe, count=False).replace("<h2>Pipeline", f"<h2>Pipeline{stale_tag}", 1)

    # 2 Follow-ups due
    c2 = card("Follow-ups due", rec["followups"], lambda items: "<ul>" + "".join(
        f'<li><span class="t today">{esc(days_txt(-f["days_over"]))}</span><span><span class="main">{esc(f["company"])}</span>'
        f'<span class="meta">{esc(f["next_step"] or "No next step written")} · {esc(f["role"])}</span></span></li>'
        for f in items) + "</ul>", empty="Nothing due. No FOLLOW UP BY date has passed.")

    # 3 Act this week
    v = rec.get("verify")
    vnote = ""
    if v:
        vnote = (f'<p class="meta" style="margin-top:8px">Postings last checked {esc(v.get("ran_at", ""))}: '
                 f'{len(v.get("closed", []))} closed, {len(v.get("skipped", []))} skipped (rate-limited or error).</p>')
    c3 = card("Act this week · apply now", rec["act"], lambda items: "<ul>" + "".join(
        f'<li><span class="t">{esc(a["status"])}</span>{link(a["link"], f"""<span><span class="main">{esc(a["company"])}: {esc(a["role"])}</span><span class="meta">{esc(a["location"])} · {esc(a["timing"])}</span></span>""")}'
        + (f'<span class="chip" style="color:var(--warn);margin-left:auto">posting closed</span>' if a["closed"] else "") + "</li>"
        for a in items) + "</ul>" + vnote, empty="Nothing under ACT THIS WEEK or OPEN NOW.")

    # 4 Re-checks
    c4 = card("Re-checks", rec["rechecks"], lambda items: "<ul>" + "".join(
        f'<li><span class="t{" today" if r["days"] <= 0 else ""}">{esc(days_txt(r["days"]))}</span><span>'
        f'<span class="main">{esc(r["label"])}</span><span class="meta">{esc(r["what"][:160])}</span></span></li>'
        for r in items) + "</ul>", empty="No re-check dates in internship-pipeline.md.")

    # 5 Interviews
    def iv(x):
        rows = []
        for s in x["stage_rows"]:
            rows.append(f'<li><span class="t">{esc(s["stage"].title())}</span><span><span class="main">{esc(s["company"])}</span>'
                        f'<span class="meta">{esc(s["next_step"] or s["role"])}</span></span></li>')
        for e in x["upcoming"]:
            rows.append(f'<li><span class="t{" today" if e["days"] <= 1 else ""}">{esc(days_txt(e["days"]))}</span>'
                        f'{link(e["url"], f"""<span><span class="main">{esc(e["title"])}</span><span class="meta">{esc(e["company"] or "calendar event")}</span></span>""")}</li>')
        for e in x["past"]:
            ty = {"sent": ('up', "thank-you sent"), "missing": ('down', "no thank-you within 24h"),
                  "due": ('down', "thank-you due now"), "unknown": ('', "can't check: no company email on the invite")}[e["thank_you"]]
            rows.append(f'<li><span class="t">{esc(e["start"][5:10])}</span><span><span class="main">{esc(e["title"])}</span>'
                        f'<span class="meta {ty[0]}">{esc(ty[1])}</span></span></li>')
        body = "<ul>" + "".join(rows) + "</ul>" if rows else '<p class="empty">No interviews in the Sheet or on your calendar (last 14 days, next 7).</p>'
        return body + f'<p class="meta" style="margin-top:8px"><a href="{esc(x["prep_url"])}"><span class="main" style="display:inline">Open interview prep →</span></a></p>'
    c5 = card("Interviews", rec["interviews"], iv, count=False)

    # 6 Recruiter mail
    def mail_rows(items):
        return "<ul>" + "".join(
            f'<li><span class="t">{esc(m["when"][5:10] if m["when"] else "")}</span>{link(m["url"], f"""<span><span class="main">{esc(m["subject"])}</span><span class="meta">{esc(m["sender"])} · {esc(m["match"])} <span class="chip">{esc(m["inbox"])}</span></span></span>""")}</li>'
            for m in items) + "</ul>"
    sj, ic = rec["mail_sjsu"], rec["mail_icloud"]
    items = (sj.get("items") or []) + (ic.get("items") or [])
    errs = "".join(f'<p class="err">{esc(n)}: {esc(s.get("error"))}</p>' for n, s in (("SJSU Gmail", sj), ("iCloud", ic)) if not s.get("ok"))
    icloud_hint = ('<p class="meta" style="margin-top:8px">iCloud inbox not connected yet, so mail sent to your iCloud address '
                   "isn't checked. See README → \"Connect iCloud Mail\".</p>") if ic.get("ok") and ic.get("items") is None else ""
    c6 = (f'<section class="card"><h2>Recruiter mail{f"""<span class="n">{len(items)}</span>""" if items else ""}</h2>'
          + (mail_rows(items) if items else '<p class="empty">No unread mail from recruiters or job sites.</p>') + errs + icloud_hint + "</section>")

    # 7 Open flags
    c7 = card("Open flags", rec["flags"], lambda x: '<ul class="flags">' + "".join(
        f'<li><span class="box"></span><span class="main">{esc(i)}</span></li>' for i in x["items"]) + "</ul>"
        + f'<p class="meta" style="margin-top:8px">From {esc(x["note"])} (Status at handoff). Edit them there.</p>', count=False)

    return (f'<div class="tab" id="tab-recruiting" hidden>{banner}<div class="grid">'
            f'{c1}{c2}{c5}{c3}{c4}{c6}{c7}</div></div>')
