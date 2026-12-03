#!/usr/bin/env python3
"""One short daily digest of the job search, and silence when nothing changed.

Reads data/tracker.json (stages, needs-you notes, employer limits, skip list) and data/private/inbox.json (Gmail replies),
compares with the last digest, and writes data/private/digests/YYYY-MM-DD.md (gitignored: it quotes email subjects)
only if something is new. The first run just records where things stand:
  - moves since the last digest (applied, interviews, offers, rejections; from you or from email)
  - what needs you (captcha, sign-in, questions only you can answer)
  - employer limits that end soon, and applications with no reply in 21+ days

  - apply soon: saved or new strong jobs whose deadline is within 7 days, and verified fit-8+ jobs from the latest scout
When something needs action soon it also shows a macOS notification (--no-notify to skip).

Usage: .venv/bin/python scripts/digest.py [--print] [--no-notify]
The last digest's fingerprint lives in data/private/digest-state.json (gitignored).
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TRACKER = ROOT / "data" / "tracker.json"
INBOX = ROOT / "data" / "private" / "inbox.json"
JOBS = ROOT / "data" / "jobs.json"
MEMO = ROOT / "data" / "private" / "digest-state.json"
APP_TITLE = (json.loads((ROOT / "profile" / "settings.json").read_text(encoding="utf-8")).get("app_title") if (ROOT / "profile" / "settings.json").exists() else None) or "Job search"
LABEL = {"saved": "Saved", "applied": "Applied", "interview": "Interviewing", "offer": "Offer", "rejected": "Rejected",
         "closed": "Closed", "dismissed": "Not for me"}


def load(p: Path, default):
    try:
        return json.loads(p.read_text())
    except Exception:
        return default


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--print", action="store_true", help="print the digest even if nothing changed")
    ap.add_argument("--no-notify", action="store_true", help="don't show a macOS notification")
    args = ap.parse_args()
    state, inbox, memo = load(TRACKER, {"jobs": {}}), load(INBOX, {}), load(MEMO, {"statuses": {}})
    feed = {j["id"]: j for j in load(JOBS, {}).get("jobs", [])} | {a["id"]: a for a in state.get("added", [])}
    today = date.today()
    name = lambda jid, v: f"{v.get('company') or feed.get(jid, {}).get('company', '?')} · {v.get('title') or feed.get(jid, {}).get('title', '?')}"

    moves = {k: [] for k in ("offer", "interview", "rejected", "applied")}
    for jid, v in state.get("jobs", {}).items():
        st = v.get("status")
        if st in moves and memo["statuses"].get(jid) != st:
            why = f" (email: “{v['lastEmail']['subject']}”)" if v.get("statusFrom") == "email" and v.get("lastEmail") else ""
            moves[st].append(f"{name(jid, v)}{why}")

    if not memo.get("on"):  # first run: today's stages are the starting point, not news
        moves = {k: [] for k in moves}
    needs = [f"{name(jid, v)}: {v['needsYou']['reason']}. {v['needsYou'].get('detail', '')} {v['needsYou'].get('url', '')}".strip()
             for jid, v in state.get("jobs", {}).items()
             if v.get("needsYou") and v.get("status") not in ("applied", "interview", "offer", "rejected", "closed", "dismissed")]
    soon = (today + timedelta(days=7)).isoformat()
    holds = [f"{h['company']}: limit ends {h['until']}" for h in state.get("holds", []) if today.isoformat() < (h.get("until") or "") <= soon]
    quiet = []
    for jid, v in state.get("jobs", {}).items():
        if v.get("status") == "applied" and v.get("appliedOn") and not v.get("lastEmail"):
            d = (today - date.fromisoformat(v["appliedOn"])).days
            if d in (21, 22, 23, 30, 45):  # nudge once at three weeks, then at 30 and 45 days
                quiet.append(f"{name(jid, v)}: no reply in {d} days")
    unmatched = [f"{m.get('company')}: “{m.get('subject')}” ({m.get('kind')})" for m in inbox.get("unmatched", [])
                 if m.get("kind") in ("interview", "offer", "rejected") and m.get("id") not in memo.get("unmatched", [])]

    # Apply soon: deadlines within 7 days (saved or untouched jobs) and strong jobs the latest scout verified.
    soon_items, notify_items = [], []
    active = {jid: v for jid, v in state.get("jobs", {}).items()}
    latest = sorted((ROOT / "daily").glob("*.json"))
    scouted = json.loads(latest[-1].read_text()).get("jobs", []) if latest else []
    for jid, v in active.items():
        dl = v.get("deadline")
        if dl and v.get("status") in (None, "saved") and 0 <= (date.fromisoformat(dl) - today).days <= 7:
            d = (date.fromisoformat(dl) - today).days
            soon_items.append(f"{name(jid, v)}: closes {'today' if d == 0 else f'in {d} days'} ({dl})")
            notify_items.append(f"{v.get('company') or name(jid, v)} closes {'today' if d == 0 else f'in {d}d'}")
    for j in scouted:
        if j.get("status") == "verified" and (j.get("fit") or 0) >= 8:
            jid = next((k for k, v in active.items() if v.get("url") == j.get("apply")), None)
            if jid and active[jid].get("status") not in (None, "saved"):
                continue
            soon_items.append(f"{j['company']} · {j['title']} (fit {j['fit']}): {j['apply']}")
            notify_items.append(f"{j['company']} {j['title']} (fit {j['fit']})")

    sections = [("⏰ Apply soon", soon_items), ("🎉 Offers", moves["offer"]), ("💬 Interviews", moves["interview"]), ("✕ Rejections", moves["rejected"]),
                ("✓ Applied", moves["applied"]), ("✋ Needs you", needs), ("📬 Replies from jobs not in your tracker", unmatched),
                ("⏸ Employer limits ending this week", holds), ("⏳ Worth a follow-up?", quiet)]
    body = "\n\n".join(f"## {t}\n" + "\n".join(f"- {x}" for x in xs) for t, xs in sections if xs)
    fingerprint = hashlib.sha1(body.encode()).hexdigest()

    new_memo = {"statuses": {jid: v.get("status") for jid, v in state.get("jobs", {}).items()},
                "unmatched": [m.get("id") for m in inbox.get("unmatched", [])], "fingerprint": fingerprint, "on": today.isoformat()}
    if not body or fingerprint == memo.get("fingerprint"):
        print("No change since the last digest. Nothing written.")
        if args.print and body:
            print(body)
        MEMO.parent.mkdir(parents=True, exist_ok=True)
        MEMO.write_text(json.dumps(new_memo, indent=1))
        return
    out = ROOT / "data" / "private" / "digests" / f"{today.isoformat()}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"# Job search digest · {today.isoformat()}\n\n{body}\n")
    if notify_items and not args.no_notify:
        msg = ("Apply soon: " + "; ".join(notify_items[:2]) + (f" (+{len(notify_items) - 2} more)" if len(notify_items) > 2 else ""))[:220]
        try:
            import subprocess
            subprocess.run(["osascript", "-e", f"display notification {json.dumps(msg)} with title {json.dumps(APP_TITLE)} sound name \"Glass\""], timeout=10)
        except Exception:
            pass
    MEMO.parent.mkdir(parents=True, exist_ok=True)
    MEMO.write_text(json.dumps(new_memo, indent=1))
    print(f"Wrote {out.relative_to(ROOT)}\n\n{body}")


if __name__ == "__main__":
    main()
