# Open Job Search Agent

**An open-source AI job-search assistant for any field.** It searches millions of postings for the roles you describe, scores each one against your profile, has Claude read the real description, tailors your resume and cover letter for each job, fills in the application form, and tracks replies from your inbox. You stay in control: it never presses Submit.

It works for software engineers, designers, analysts, marketers or anyone else. Describe your search once in `profile/settings.json`: your target roles, level, country, home city, and whether you need visa sponsorship. Ready-made setups for other careers are in [`profile/examples/`](profile/examples/).

This repo is a working template. The sample profile is a **made-up candidate ("Alex Rivera", an entry-level designer on a student visa) with fictional jobs**. Fork it, swap in your own profile, and use it as a starting point for your own job-search bot.

![Discover view: scored jobs with filters for role, timing, location and visa](docs/discover.png)

---

## The problem it solves

Every job search means running the same checks on every posting:

1. Is this really my kind of role, or just a matching title?
2. Is it my level, or does it want three more years of experience?
3. Can I work there: the right country or city, remote, and sponsorship if I need a visa?
4. Which of my projects and experience should the application lead with?
5. Did I hear back, or was it a quiet rejection?

Job boards don't answer these questions, and most auto-apply bots send the same resume to every posting. This project takes the opposite approach: fewer, better applications, each one tailored, with the final decision left to the person applying.

## What it does

| | |
|---|---|
| **Find** | Searches an open database of 10M+ postings from 37 sources, rebuilt every 5 hours (from the open-source [AIHawk](https://github.com/feder-cr/Jobs_Applier_AI_Agent) project). Keeps the roles, level and places you set, then scores each job 1–10 on role, path to full-time, location, level and (if you need it) sponsorship history. |
| **Check the visa line (optional)** | For people who need US sponsorship: each employer's H-1B filing history from public Department of Labor data, with "no sponsorship" postings labeled. Student-visa mode adds OPT labels and flags semester internships that need CPT. Turned off, none of it shows. |
| **AI fit check** | Claude reads the real job description and rates the fit 1–5, with red flags like "clearance required", "not really the role you want" or "deadline in 7 days". Word matching alone is noisy; reading the description catches what titles hide. |
| **Tailor** | Builds a one-page resume for each job by picking and ordering lines from one source-of-truth file. It never invents experience. |
| **Studio** | The resume and cover letter side by side with an AI chat: "lead with the skills this posting asks for", "write my cover letter", "shorter and warmer". You can also type straight onto the page. |
| **Form answers** | Reads the application's real questions (Greenhouse, Ashby and Lever directly; any other form from its page text) and drafts answers from your profile. Sponsorship follows `answers.json`, demographic questions stay yours, and missing facts become `[brackets]` flagged for you. The form filler types the answers you reviewed. |
| **Deadlines and chance** | Each job has a deadline and a High/Medium/Low chance from fit, the AI check, H-1B history, freshness and deadline. An **Apply soon** list shows deadlines within 14 days and strong jobs that just opened. |
| **Apply** | Opens the company's form in Chrome, uploads the tailored PDFs and fills the standard questions at a human pace, then reads every field back. It knows how Greenhouse, Lever, Ashby, Workday and SmartRecruiters forms behave. **It stops before Submit.** Before opening a form it warns you about duplicates (same company and title), companies on your skip list, and employer application limits it recorded earlier. Captchas, sign-ins and questions only you can answer land in a **Needs you** list. When you submit and the site confirms it, the job is marked Applied and the confirmation screenshot is saved. |
| **Track** | Pipeline from Saved to Applied to Interviewing to Offer, plus Rejected and Closed. Reads your Gmail (read-only) to move jobs when a rejection or interview invite arrives. Every move can be undone. A daily digest (`scripts/digest.py`) sums up what changed and sends a Mac notification when a deadline is close. |

![Job panel with the AI fit check, the email update and the tailored resume](docs/job-panel.png)

![Studio: the cover letter beside the AI chat](docs/studio.png)

![Applied, rejected and closed jobs, sorted into sections by outcome](docs/applied.png)

## Design decisions

- **The person presses Submit.** Applications are judged on details, and some employers ban AI-written applications. The bot does the repetitive 90%; you review and send.
- **One source of truth, no invented facts.** Every resume line lives in `profile/resume.json`. The tailoring step only selects and reorders lines, and the AI is told to rephrase without inventing employers, numbers or tools.
- **Outcomes, not just a list.** The tracker is split by result (interviewing, waiting, rejected, closed), because that's what matters during a search. Each row shows the latest email and "no reply in 27 days" nudges.
- **One settings file for any career.** Roles, level, places and visa rules are data, not code, so the same app serves a new-grad designer in New York, a senior engineer in Seattle or an analyst in London.
- **Calm interface.** Black and white, one accent for status, and dense but readable, like a notebook. Light and dark mode.
- **Local and private by default.** It runs on your own computer. The AI runs through your own Claude Code login, the Gmail password is kept in the macOS Keychain, and email details and screenshots are never committed.

![Dark mode](docs/dark.png)

## How it works

```
profile/            who the candidate is (sample data: replace with yours)
  settings.json     name, email start date… and "search": roles, level, country, home area, visa needs
  examples/         search setups for other careers (software engineer, data analyst, marketing)
  resume.json       every true resume line, tagged by role type
  candidate.md      goals and work-authorization rules
  voice.md          how they write cover letters
  answers.json      what the form filler types
app/
  server.py         local server (127.0.0.1 only): jobs, tracker, AI, form filler, Gmail
  index.html        dashboard (vanilla JS, no build step)
  studio.html       resume, cover letter and form-answer editor with AI chat
  profile.html      edit your profile files in the browser; import a new resume and pick what to add
  tailor.js         picks the best resume lines for a job
  ai.py             Claude prompts: Studio chat, form answers, resume import and fit check (via `claude -p`)
scripts/
  fetch_jobs.py     queries the 10M-posting database with DuckDB, filters and scores
  h1b_lookup.py     H-1B filing history per employer (only if you need sponsorship)
  autofill.py       Playwright form filler with per-site know-how (never submits)
  inbox.py          Gmail reader (IMAP, read-only) that classifies replies
  digest.py         daily digest of what changed, with macOS notifications
SCOUT.md            instructions for a daily Claude Code "scout" run that verifies jobs by hand
```

**Stack:** Python standard library, DuckDB, Playwright, vanilla HTML/CSS/JS, and the Claude Code CLI for AI.

## Run it

You need macOS, Python 3.11+, Google Chrome and [Claude Code](https://claude.com/claude-code) (for the AI features).

```bash
git clone https://github.com/<you>/open-job-search-agent && cd open-job-search-agent
python3 -m venv .venv && .venv/bin/pip install duckdb playwright
./run.sh            # opens http://127.0.0.1:8765 with the sample data
./run.sh --refresh  # pulls real jobs from the open database
```

To make it yours:

1. Pick a setup from [`profile/examples/`](profile/examples/) (or write your own) and paste its `"search"` block into `profile/settings.json`, along with your name and email.
2. Put your real experience, projects and skills in `profile/resume.json` (or open **My profile & resume** in the dashboard and import your resume file), tagged with the same role keys as your tracks. Fill in `candidate.md`, `voice.md`, `facts.md` and `answers.json`.
3. Run `./run.sh --refresh` to pull jobs for your search.

Try the form filler on a posting without sending anything:

```bash
.venv/bin/python scripts/autofill.py <job posting URL> --check
```

## Credits

- Job data: [AIHawk's open job database](https://huggingface.co/datasets/feder-cr/jobs) (MIT). AIHawk's site notes also inspired the form filler and fit check.
- H-1B data (optional): Department of Labor LCA disclosures via h1bdata.info. A filing shows an employer has sponsored before, not that a specific posting will.

## Contributing

Issues and pull requests are welcome, especially new career setups for `profile/examples/`, support for more application sites (iCIMS, Taleo, Workable), visa checks for countries besides the US, and email providers beyond Gmail.

All people, companies and jobs in this repo are fictional.
