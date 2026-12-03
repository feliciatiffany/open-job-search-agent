#!/usr/bin/env python3
"""Local server for the job dashboard. Only listens on this computer (127.0.0.1).

Usage: .venv/bin/python app/server.py   (or ./run.sh)
  GET  /                 the dashboard (app/index.html)
  GET  /api/jobs         data/jobs.json + verified jobs from daily/*.json, merged
  GET  /api/state        data/tracker.json (your statuses, notes, added jobs)
  POST /api/state        save data/tracker.json
  POST /api/refresh      re-run scripts/fetch_jobs.py
  POST /api/form/read    read a job's application questions (Greenhouse/Lever/Ashby, or Claude from the page text)
  POST /api/form/draft   draft answers for the empty questions (Claude, on your own login)
  GET  /api/profile      your profile files; POST /api/profile/save | import-resume | merge-resume
  POST /api/hold, /api/hold/clear   employer application limits
  GET  /api/inbox        Gmail replies matched to jobs (data/private/inbox.json)
  POST /api/inbox/connect|scan|disconnect|dismiss   Gmail via app password in the macOS Keychain (scripts/inbox.py)
Static files (app/, daily/, applications/, profile/resume.json, profile/settings.json) are served read-only.
"""
from __future__ import annotations

import csv
import json
import os
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
import re
import subprocess
import sys
import threading
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ai  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import inbox  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
TRACKER = DATA / "tracker.json"
FITCHECK = DATA / "fitcheck.json"
PORT = int(os.environ.get("PORT", "8765"))
ALLOWED_STATIC = ("app/", "daily/", "applications/", "profile/resume.json", "profile/settings.json")
_refresh_lock = threading.Lock()
_state_lock = threading.Lock()


CLOSED_TEXT = re.compile(
    r"no longer (accepting|available|open)|position has been filled|job (is )?not found|this job (has )?(expired|closed)|"
    r"posting (has )?(closed|expired)|page (you.re looking for|not found)|not accepting applications", re.I)


def _get(url: str, timeout: int = 20) -> tuple[int, str]:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(400_000).decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        return e.code, ""


def posting_live(url: str) -> str:
    """'open', 'closed' or 'unknown', checked on the employer's own board where possible."""
    try:
        m = re.search(r"greenhouse\.io/([^/]+)/jobs/(\d+)|[?&]gh_jid=(\d+)", url)
        if m and m.group(1):
            code, _ = _get(f"https://boards-api.greenhouse.io/v1/boards/{m.group(1)}/jobs/{m.group(2)}")
            return "open" if code == 200 else "closed" if code == 404 else "unknown"
        m = re.search(r"jobs\.lever\.co/([^/]+)/([0-9a-f-]{36})", url)
        if m:
            code, _ = _get(f"https://api.lever.co/v0/postings/{m.group(1)}/{m.group(2)}")
            return "open" if code == 200 else "closed" if code == 404 else "unknown"
        m = re.search(r"jobs\.ashbyhq\.com/([^/]+)/([0-9a-f-]{36})", url)
        if m:
            code, body = _get(f"https://api.ashbyhq.com/posting-api/job-board/{m.group(1)}")
            return ("open" if m.group(2) in body else "closed") if code == 200 else "unknown"
        code, body = _get(url)
        if code in (404, 410):
            return "closed"
        if code == 200:
            return "closed" if CLOSED_TEXT.search(body) else "open"
    except Exception:
        pass
    return "unknown"


def connections() -> list[dict]:
    """LinkedIn's own export (Settings → Data privacy → Get a copy of your data → Connections), saved as data/linkedin/Connections.csv."""
    path = DATA / "linkedin" / "Connections.csv"
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    start = next((i for i, l in enumerate(lines) if l.startswith("First Name")), 0)
    return [
        {"name": f"{r.get('First Name', '')} {r.get('Last Name', '')}".strip(), "url": r.get("URL", ""), "company": r.get("Company", ""), "position": r.get("Position", "")}
        for r in csv.DictReader(lines[start:])
    ]


def find_job(job_id: str) -> dict | None:
    state = json.loads(TRACKER.read_text()) if TRACKER.exists() else {}
    return next((j for j in state.get("added", []) + merged_jobs()["jobs"] if j["id"] == job_id), None)


def cached_posting(job: dict) -> str:
    cache = DATA / "cache" / "postings"
    cache.mkdir(parents=True, exist_ok=True)
    f = cache / (re.sub(r"[^A-Za-z0-9_-]", "_", job["id"]) + ".txt")
    if f.exists():
        return f.read_text(encoding="utf-8")
    text = ai.posting_text(job.get("url", ""))
    if text:
        f.write_text(text, encoding="utf-8")
    return text


def posting_id(url: str) -> str | None:
    m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f-]{27}|\d{6,})", url or "")
    return m.group(1) if m else None


def verified_jobs() -> list[dict]:
    """Jobs the scout opened on the employer's own page, newest run wins."""
    out: dict[str, dict] = {}
    for f in sorted((ROOT / "daily").glob("*.json")):
        day = json.loads(f.read_text())
        for j in day.get("jobs", []):
            if j.get("status") != "verified":
                continue
            details = j.get("details", {})
            pay = next((t for t, kind in j.get("tags", []) if kind == "plain" and "$" in t), None)
            out[j["apply"]] = {
                "id": "v-" + (posting_id(j["apply"]) or j["id"]),
                "title": j["title"],
                "company": j["company"],
                "location": j["location"],
                "where": "NYC" if j.get("nyc") else ("Remote (US)" if j.get("remote") else "US"),
                "nyc": bool(j.get("nyc")),
                "remote": bool(j.get("remote")),
                "track": j.get("track", ""),
                "type": "Internship" if "intern" in j.get("type", "").lower() else "Full-time",
                "fit": j.get("fit"),
                "fitBreakdown": j.get("fitBreakdown"),
                "h1b": details.get("H-1B history", "Unknown"),
                "sponsorshipText": details.get("Sponsorship"),
                "salary": pay,
                "posted": (re.search(r"\d{4}-\d{2}-\d{2}", details.get("Posted", "")) or [None])[0],
                "postedText": details.get("Posted"),
                "url": j["apply"],
                "resume": j.get("resume"),
                "swaps": j.get("swaps", []),
                "why": j.get("why"),
                "lead": j.get("lead"),
                "note": j.get("note"),
                "details": details,
                "flags": [],
                "verified": True,
                "season": "Full-time" if "intern" not in j.get("type", "").lower() else "Summer",
                "linkSource": "company",
                "verifiedOn": day.get("date"),
            }
    return list(out.values())


def merged_jobs() -> dict:
    path = DATA / "jobs.json"
    base = json.loads(path.read_text()) if path.exists() else {"jobs": []}
    verified = verified_jobs()
    vids = {posting_id(v["url"]) for v in verified} - {None}
    jobs = [j for j in base["jobs"] if posting_id(j["url"]) not in vids]
    base["jobs"] = verified + jobs
    base["verifiedCount"] = len(verified)
    return base


PROFILE = ROOT / "profile"
PROFILE_FILES = ("candidate.md", "facts.md", "voice.md", "watchlist.md", "answers.json", "resume.json")
FORM_TYPES = {"input_text": "text", "textarea": "long", "input_file": "file", "multi_value_single_select": "select",
              "multi_value_multi_select": "multi", "input_hidden": None}


def _q(label, typ, required=False, options=None, source="from the form") -> dict:
    return {"id": __import__("uuid").uuid4().hex[:8], "label": re.sub(r"\s+", " ", label or "").strip(), "type": typ,
            "required": bool(required), "options": options or [], "answer": "", "flag": "", "source": source}


def read_form(url: str, page_text: str = "") -> tuple[list[dict], str]:
    """The application's questions, from the employer's own board. Falls back to Claude reading the page text."""
    m = re.search(r"greenhouse\.io/([^/]+)/jobs/(\d+)", url) or re.search(r"(?:^|//)(?:www\.)?([a-z0-9-]+)\.[a-z.]+/.*[?&]gh_jid=(\d+)", url)
    if m and not page_text:
        for b in (m.group(1), m.group(1).replace("careers", "")):
            try:
                d = ai._getjson(f"https://boards-api.greenhouse.io/v1/boards/{b}/jobs/{m.group(2)}?questions=true")
            except Exception:
                continue
            out = []
            for q in d.get("questions", []) + [q for c in d.get("compliance", []) or [] for q in c.get("questions", [])]:
                f = (q.get("fields") or [{}])[0]
                t = FORM_TYPES.get(f.get("type"), "text")
                if t is None:
                    continue
                out.append(_q(q.get("label"), t, q.get("required"), [v.get("label") for ff in q.get("fields", []) for v in ff.get("values", [])]))
            return out, "Greenhouse form"
    m = re.search(r"jobs\.ashbyhq\.com/([^/]+)/([0-9a-f-]{36})", url)
    if m and not page_text:
        req = urllib.request.Request("https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting", method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
                                     data=json.dumps({"operationName": "ApiJobPosting", "variables": {"organizationHostedJobsPageName": m.group(1), "jobPostingId": m.group(2)},
                                                      "query": "query ApiJobPosting($organizationHostedJobsPageName: String!, $jobPostingId: String!) { jobPosting(organizationHostedJobsPageName: $organizationHostedJobsPageName, jobPostingId: $jobPostingId) { applicationForm { sections { fieldEntries { ... on FormFieldEntry { isRequired field } } } } } }"}).encode())
        try:
            d = json.load(urllib.request.urlopen(req, timeout=20))
            amap = {"String": "text", "LongText": "long", "Email": "text", "Phone": "text", "File": "file", "Boolean": "yesno", "ValueSelect": "select", "MultiValueSelect": "multi", "Date": "text", "Number": "text", "Location": "text"}
            out = []
            for sec in d["data"]["jobPosting"]["applicationForm"]["sections"]:
                for fe in sec.get("fieldEntries", []):
                    f = fe.get("field") or {}
                    out.append(_q(f.get("title"), amap.get(f.get("type"), "text"), fe.get("isRequired"), [o.get("label") for o in f.get("selectableValues") or []]))
            if out:
                return out, "Ashby form"
        except Exception:
            pass
    m = re.search(r"jobs\.lever\.co/([^/]+)/([0-9a-f-]{36})", url)
    if m and not page_text:
        code, html_ = _get(f"https://jobs.lever.co/{m.group(1)}/{m.group(2)}/apply")
        if code == 200:
            page_text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "\n", re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html_)))
    if not page_text:
        code, html_ = _get(url)
        page_text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html_))) if code == 200 else ""
    if len(page_text) < 200:
        return [], ""
    return [_q(q.get("label"), q.get("type", "text"), q.get("required"), q.get("options")) for q in ai.questions_from_text(page_text) if q.get("label")], "read by Claude from the page"


def resume_text(path: Path) -> str:
    if path.suffix.lower() == ".txt":
        return path.read_text(encoding="utf-8", errors="ignore")
    tool = ["textutil", "-convert", "txt", "-stdout", str(path)] if path.suffix.lower() == ".docx" else ["pdftotext", "-layout", str(path), "-"]
    try:
        return subprocess.run(tool, capture_output=True, text=True, timeout=60).stdout
    except Exception:
        return ""


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(ROOT), **kw)

    def log_message(self, fmt, *args):  # quiet
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")

    def _write_state(self, state: dict) -> None:
        tmp = TRACKER.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1, ensure_ascii=False))
        tmp.replace(TRACKER)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p in ("/", "/index.html"):
            self.path = "/app/index.html"
        elif p == "/api/jobs":
            return self._json(merged_jobs())
        elif p == "/api/fitcheck":
            return self._json(json.loads(FITCHECK.read_text()) if FITCHECK.exists() else {})
        elif p == "/api/inbox":
            data = json.loads(inbox.INBOX.read_text()) if inbox.INBOX.exists() else {}
            data.pop("handled", None)
            return self._json({**data, "connected": inbox.connected_address() is not None, "address": inbox.connected_address()})
        elif p == "/api/connections":
            return self._json({"connections": connections()})
        elif p == "/api/state":
            return self._json(json.loads(TRACKER.read_text()) if TRACKER.exists() else {"jobs": {}, "added": []})
        elif p == "/api/profile":
            files = {n: (PROFILE / n).read_text(encoding="utf-8") if (PROFILE / n).exists() else "" for n in PROFILE_FILES}
            originals = sorted(f.name for f in (ROOT / "resumes" / "original").glob("*") if f.is_file())
            return self._json({"files": files, "resumes": originals})
        elif not p.lstrip("/").startswith(ALLOWED_STATIC):
            return self._json({"error": "not found"}, 404)
        return super().do_GET()

    def do_POST(self):
        p = self.path.split("?")[0]
        if self.headers.get("Origin") not in (None, f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
            return self._json({"error": "forbidden"}, 403)
        if p == "/api/state":
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
            try:
                state = json.loads(raw)
                assert isinstance(state, dict)
            except Exception:
                return self._json({"error": "bad json"}, 400)
            DATA.mkdir(exist_ok=True)
            with _state_lock:
                # Studio-owned fields (edited resume, letter, chat) always win from disk, so a dashboard save can't erase them.
                disk = json.loads(TRACKER.read_text()) if TRACKER.exists() else {"jobs": {}}
                for jid, dj in disk.get("jobs", {}).items():
                    for k in ("resumeDoc", "coverLetter", "chat", "versions", "needsYou", "form"):
                        if k in dj:
                            state.setdefault("jobs", {}).setdefault(jid, {})[k] = dj[k]
                # Employer limits are written by the form filler (/api/hold) and cleared with /api/hold/clear only.
                state["holds"] = disk.get("holds", [])
            tmp = TRACKER.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, indent=1, ensure_ascii=False))
            tmp.replace(TRACKER)
            return self._json({"ok": True})
        if p == "/api/patch":  # merge fields into one job's state without touching anything else
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
            with _state_lock:
                state = json.loads(TRACKER.read_text()) if TRACKER.exists() else {"jobs": {}, "added": []}
                job = {**state["jobs"].get(body["id"], {}), **body.get("fields", {})}
                for k in body.get("remove", []):
                    job.pop(k, None)
                state["jobs"][body["id"]] = job
                tmp = TRACKER.with_suffix(".tmp")
                tmp.write_text(json.dumps(state, indent=1, ensure_ascii=False))
                tmp.replace(TRACKER)
            return self._json({"ok": True})
        if p == "/api/ai":
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
            job = find_job(body.get("jobId", ""))
            if not job:
                return self._json({"error": "job not found"}, 404)
            try:
                out = ai.ask(job, body.get("message", ""), body.get("resumeDoc"), body.get("coverLetter", ""),
                             body.get("history", []), cached_posting(job), body.get("form"))
                return self._json(out)
            except Exception as e:
                return self._json({"error": f"{type(e).__name__}: {e}"}, 500)
        if p == "/api/inbox/connect":
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
            try:
                inbox.save_credentials(body.get("address", "").strip(), body.get("password", ""))
                return self._json({"ok": True})
            except Exception as e:
                msg = "Gmail said no. Check the address and use a 16-letter app password, not your normal password." if "AUTHENTICATIONFAILED" in str(e) or "Invalid credentials" in str(e) else str(e)
                return self._json({"error": msg}, 400)
        if p == "/api/inbox/disconnect":
            inbox.forget_credentials()
            return self._json({"ok": True})
        if p == "/api/inbox/scan":
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
            try:
                with _state_lock:
                    r = inbox.scan(body.get("since"), {j["id"]: j for j in merged_jobs().get("jobs", [])})
                return self._json({"ok": True, "changes": r["changes"], "messagesRead": r["messagesRead"], "unmatched": len(r["unmatched"])})
            except Exception as e:
                return self._json({"error": f"{type(e).__name__}: {e}"}, 500)
        if p == "/api/inbox/dismiss":
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
            with _state_lock:
                data = json.loads(inbox.INBOX.read_text()) if inbox.INBOX.exists() else {}
                data["dismissed"] = sorted(set(data.get("dismissed", [])) | {body.get("id")})
                data["unmatched"] = [r for r in data.get("unmatched", []) if r["id"] != body.get("id")]
                inbox.INBOX.write_text(json.dumps(data, indent=1, ensure_ascii=False))
            return self._json({"ok": True})
        if p == "/api/fitcheck":  # AI reads each posting's description and scores fit 1-5 (results kept in data/fitcheck.json)
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
            state = json.loads(TRACKER.read_text()) if TRACKER.exists() else {}
            pool = {j["id"]: j for j in state.get("added", []) + merged_jobs()["jobs"]}
            jobs = [pool[i] for i in body.get("ids", [])[:24] if i in pool]
            if not jobs:
                return self._json({"error": "no jobs"}, 400)
            with ThreadPoolExecutor(8) as ex:
                texts = list(ex.map(cached_posting, jobs))
            items = [{"id": j["id"], "title": j.get("title"), "company": j.get("company"), "location": j.get("location"), "text": t} for j, t in zip(jobs, texts)]
            try:
                with ThreadPoolExecutor(2) as ex:
                    parts = list(ex.map(ai.fit_check, [items[i:i + 12] for i in range(0, len(items), 12)]))
            except Exception as e:
                return self._json({"error": f"{type(e).__name__}: {e}"}, 500)
            today = __import__("datetime").date.today().isoformat()
            with _state_lock:
                store = json.loads(FITCHECK.read_text()) if FITCHECK.exists() else {}
                for x in (r for part in parts for r in part):
                    store[x["id"]] = {**x, "checked": today, "loaded": bool(texts[[j["id"] for j in jobs].index(x["id"])])}
                FITCHECK.write_text(json.dumps(store, indent=1, ensure_ascii=False))
            return self._json({"ok": True, "results": {i: store[i] for i in (j["id"] for j in jobs) if i in store}})
        if p == "/api/check-live":
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
            items = body.get("jobs", [])[:60]
            with ThreadPoolExecutor(8) as ex:
                results = list(ex.map(lambda j: (j["id"], posting_live(j["url"])), items))
            return self._json({"results": dict(results)})
        if p in ("/api/hold", "/api/hold/clear"):  # employer application limits: {company, text, until, jobId, url}
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
            with _state_lock:
                state = json.loads(TRACKER.read_text()) if TRACKER.exists() else {"jobs": {}, "added": []}
                holds = [h for h in state.get("holds", []) if h.get("company", "").lower() != str(body.get("company", "")).lower()]
                if p == "/api/hold":
                    holds.append({k: body.get(k) for k in ("company", "text", "until", "jobId", "url")} | {"on": __import__("datetime").date.today().isoformat()})
                state["holds"] = holds
                tmp = TRACKER.with_suffix(".tmp")
                tmp.write_text(json.dumps(state, indent=1, ensure_ascii=False))
                tmp.replace(TRACKER)
            return self._json({"ok": True})
        if p == "/api/autofill":
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
            url = body.get("url", "")
            if not url.startswith("http"):
                return self._json({"error": "missing url"}, 400)
            cmd = [sys.executable, str(ROOT / "scripts" / "autofill.py"), url, "--job", body.get("id", ""), "--label", body.get("label", ""),
                   "--company", body.get("company", ""), "--title", body.get("title", "")]
            if body.get("force"):
                cmd.append("--force")
            subprocess.Popen(cmd,
                             cwd=ROOT, stdout=open(DATA / "autofill.log", "w"), stderr=subprocess.STDOUT)
            return self._json({"ok": True})
        if p == "/api/form/read":
            body = self._body()
            job = find_job(body.get("id", ""))
            if not job:
                return self._json({"error": "job not found"}, 404)
            try:
                qs, source = read_form(job["url"], body.get("pageText", ""))
            except Exception as e:
                return self._json({"error": f"{type(e).__name__}: {e}"}, 500)
            if not qs:
                return self._json({"error": "no questions found", "needText": True}, 422)
            with _state_lock:
                state = json.loads(TRACKER.read_text()) if TRACKER.exists() else {"jobs": {}, "added": []}
                cur = state["jobs"].get(job["id"], {})
                old = {q["label"].lower(): q for q in (cur.get("form") or {}).get("questions", [])}
                merged = []
                for q in qs:
                    o = old.pop(q["label"].lower(), None)
                    merged.append({**q, "id": o["id"], "answer": o.get("answer", ""), "flag": o.get("flag", "")} if o else q)
                merged += [q for q in old.values() if q.get("source") == "added by you"]
                form = {"questions": merged, "readOn": __import__("datetime").date.today().isoformat(), "source": source}
                state["jobs"][job["id"]] = {**cur, "form": form, "title": job.get("title"), "company": job.get("company"), "url": job.get("url")}
                self._write_state(state)
            return self._json({"ok": True, "form": form})
        if p == "/api/form/draft":
            body = self._body()
            job = find_job(body.get("id", ""))
            if not job:
                return self._json({"error": "job not found"}, 404)
            state = json.loads(TRACKER.read_text()) if TRACKER.exists() else {"jobs": {}}
            form = (state["jobs"].get(job["id"], {}) or {}).get("form") or {}
            empty = [q for q in form.get("questions", []) if not q.get("answer")]
            if not empty:
                return self._json({"ok": True, "form": form, "drafted": 0})
            try:
                answers = ai.draft_form(job, [{k: q.get(k) for k in ("id", "label", "type", "options", "required")} for q in empty], cached_posting(job))
            except Exception as e:
                return self._json({"error": f"{type(e).__name__}: {e}"}, 500)
            n = 0
            with _state_lock:
                state = json.loads(TRACKER.read_text())
                form = state["jobs"][job["id"]]["form"]
                for a in answers:
                    q = next((q for q in form["questions"] if q["id"] == a.get("id") and not q.get("answer")), None)
                    if q is not None:
                        q.update(answer=a.get("answer") or "", flag=a.get("flag") or "", source="drafted by Claude")
                        n += 1
                self._write_state(state)
            return self._json({"ok": True, "form": form, "drafted": n})
        if p == "/api/profile/save":
            body = self._body()
            name, content = body.get("file"), body.get("content", "")
            if name not in PROFILE_FILES:
                return self._json({"error": "not a profile file"}, 400)
            if name.endswith(".json"):
                try:
                    json.loads(content)
                except Exception as e:
                    return self._json({"error": f"That isn't valid JSON: {e}"}, 400)
            (PROFILE / name).write_text(content, encoding="utf-8")
            return self._json({"ok": True})
        if p == "/api/profile/import-resume":
            body = self._body()
            name = re.sub(r"[^A-Za-z0-9 ._()&-]", "_", Path(body.get("name", "")).name)
            if not re.search(r"\.(docx|pdf|txt)$", name, re.I):
                return self._json({"error": "Use a .docx, .pdf or .txt file"}, 400)
            dest = ROOT / "resumes" / "original" / name
            dest.write_bytes(__import__("base64").b64decode(body.get("data", "")))
            text = resume_text(dest)
            slug = re.sub(r"[^a-z0-9]+", "-", dest.stem.lower()).strip("-")
            (ROOT / "resumes" / "text" / f"{slug}.txt").write_text(text, encoding="utf-8")
            return self._json({"ok": True, "file": name, "text": text})
        if p == "/api/profile/merge-resume":
            body = self._body()
            try:
                return self._json({"ok": True, "proposal": ai.merge_resume(body.get("text", ""))})
            except Exception as e:
                return self._json({"error": f"{type(e).__name__}: {e}"}, 500)
        if p == "/api/refresh":
            if not _refresh_lock.acquire(blocking=False):
                return self._json({"error": "a refresh is already running"}, 409)
            try:
                r = subprocess.run([sys.executable, str(ROOT / "scripts" / "fetch_jobs.py")], capture_output=True, text=True, timeout=900)
                return self._json({"ok": r.returncode == 0, "log": (r.stdout + r.stderr)[-2000:]})
            finally:
                _refresh_lock.release()
        return self._json({"error": "not found"}, 404)


def main():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://127.0.0.1:{PORT}/"
    print(f"Job dashboard running at {url}  (Ctrl+C to stop)")
    if "--no-open" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
