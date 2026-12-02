#!/usr/bin/env python3
"""Nightly job: run `ats_tools.py verify` from the vault's internship-tools folder and record
which tracked postings have closed. Output goes to logs/ and data/ here, never into the vault.

An HTTP 429 (rate limit) or any other error is recorded as "skipped" for that posting.
Nothing is retried: the next night's run tries again.
"""
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import build_dashboard as bd
import recruiting

ROOT = Path(__file__).resolve().parent


def classify(line):
    """One output line of ats_tools.py verify -> (label, status, detail)."""
    label, _, rest = line.partition(": ")
    rest = rest.strip()
    if rest.startswith("ERROR"):
        return label, "skipped", "rate-limited (HTTP 429)" if "429" in rest else rest
    if "canApply=False" in rest or "req-search=MISSING" in rest:
        return label, "closed", rest
    m = re.match(r"HTTP (\d+)", rest)
    if m:
        code = int(m.group(1))
        if code == 429:
            return label, "skipped", "rate-limited (HTTP 429)"
        return label, ("open" if code == 200 else "closed" if code in (404, 410) else "skipped"), rest
    if "apply button=NO" in rest:
        return label, "closed", rest
    return label, "open", rest


def main():
    cfg = bd.load_config()
    tools = Path(cfg["obsidian"]["vault_path"]).expanduser() / cfg["recruiting"].get(
        "tools_dir", "03 Resources/internship-tools")
    stamp = datetime.now()
    log = ROOT / "logs" / f"verify-{stamp:%Y-%m-%d}.log"
    log.parent.mkdir(exist_ok=True)
    try:
        out = subprocess.run([sys.executable, "ats_tools.py", "verify"], cwd=tools,
                             capture_output=True, text=True, timeout=300)
        text, err, code = out.stdout, out.stderr, out.returncode
    except subprocess.TimeoutExpired as e:
        text, err, code = (e.stdout or ""), "timed out after 300s", -1
    with open(log, "a") as f:
        f.write(f"=== verify {stamp:%Y-%m-%d %H:%M} (exit {code}) ===\n{text}{err}\n")
    result = {"ran_at": f"{stamp:%b %-d, %-I:%M %p}", "exit": code, "open": [], "closed": [], "skipped": []}
    for line in text.splitlines():
        if ": " not in line:
            continue
        label, status, detail = classify(line)
        req = label.split()[-1] if label.split() else ""
        result[status].append({"label": label, "req": req, "line": detail})
    if code != 0 and not any(result[k] for k in ("open", "closed", "skipped")):
        result["skipped"].append({"label": "ats_tools.py", "req": "", "line": (err or "failed")[:200]})
    recruiting.VERIFY_PATH.parent.mkdir(exist_ok=True)
    recruiting.VERIFY_PATH.write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
