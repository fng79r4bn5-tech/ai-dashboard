# AI Operating System Dashboard

A personal dashboard that runs on my Mac and rebuilds itself every morning. It combines my schedule, email, class deadlines, tasks, portfolio and internship search into one local page, with a short AI briefing on top.

## Screenshots

All screenshots use demo mode, so every name and number is made up.

![Today tab: AI briefing and summary tiles](docs/screenshots/today.png)
![Today tab: schedule, deadlines, email and tasks](docs/screenshots/today-cards.png)
![Portfolio tab: value, holdings split and daily moves](docs/screenshots/portfolio.png)
![Portfolio tab: positions and insider trades](docs/screenshots/positions.png)
![Recruiting tab: pipeline, follow-ups and interviews](docs/screenshots/recruiting.png)

## Why I built it

My schedule, email, class deadlines and portfolio were spread across different sites. I also wanted to see what I could build with AI, customized to how I work, and how easy it would be.

## Architecture

1. **Data sources:** the services in the table below.
2. **Processing:** Python 3 scripts collect each source separately, so one failure affects only its own card.
3. **AI briefing:** the collected data goes to the Claude Code CLI in headless mode.
4. **UI:** one self-contained HTML page with inline CSS and JavaScript, served by a small local Python server.
5. **Schedule:** macOS launchd runs the 6:55am build and an 11pm job-posting check.

## Data sources

| Source | Provides | Access | Auth |
|---|---|---|---|
| Google Calendar | Today's events, interviews | Official API | OAuth, read-only |
| Gmail | Unread and recruiter mail, sent-mail check | Official API | OAuth, read-only |
| Google Sheets | Application tracker | Official API | OAuth, read-only |
| Canvas | Assignment deadlines | Calendar feed (.ics) | Private feed URL |
| Yahoo Finance | Current prices | Public chart endpoint | None |
| SEC EDGAR | Insider trades (Form 4) | Public filings | None; contact email in the request |
| Obsidian | Tasks, re-check dates, open flags | Local Markdown files | None |
| iCloud Mail (optional) | Recruiter and sent mail | IMAP, read-only | App-specific password in macOS Keychain |
| `portfolio.csv` | Holdings and cost basis | Local file | None |
| `schedule.toml` (optional) | Weekly class times for the schedule card | Local file | None |
| Employer job boards | Whether tracked postings are still open | Public endpoints | None |

## The AI briefing

**In:** calendar, email subjects and senders, tasks, deadlines, a recruiting summary, and portfolio data limited to percentages, with no dollar amounts or share counts.

**Out:** JSON with short lines on meetings, deadlines, replies needed, recruiting and markets, plus three priorities. It is shown on the page and saved as an Obsidian note.

**Model:** Claude Sonnet through `claude -p`, set in `config.toml`. If the call fails or takes over 60 seconds, the page says "Briefing unavailable".

## Running it yourself

Demo mode uses synthetic data and needs no accounts:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python build_dashboard.py --demo --open
```

`--open` works on macOS only. Elsewhere, open `dashboard.demo.html` yourself.

## Limitations

- Live mode is built for one person on macOS, and setup requires your own Google Cloud project.
- Demo mode uses a fixed sample briefing and doesn't call Claude. Its calendar, email, Canvas and SEC data skip the live fetching code.
- Ticking tasks and the Refresh button need the local server, so they don't work in demo mode.
- Holdings are updated by hand. It doesn't connect to a brokerage and doesn't trade or give advice.
- Yahoo's endpoint is unofficial and prices may be delayed.
- Canvas feeds show due dates, not class times; those come from a hand-edited file.
- The posting check covers only postings listed in a separate script that isn't in this repo.
