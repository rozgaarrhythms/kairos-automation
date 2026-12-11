# Kairos Automation

**Self-hosted, local-first job discovery, CV-tailored matching, and browser form automation engine — built to run one or multiple independent job searches from a single shared codebase.**

<p align="center">
  <img src="./docs/demo/kairos-demo.gif" alt="Kairos Dashboard Demo (synthetic sample data across Jobs, Autopilot, Roles, Filters, Top Companies, CV, and Replies tabs)" width="900">
</p>

> **Story behind Kairos:** Kairos Automation was built by [Manvendra Kumar (@rozgaarrhythms)](https://github.com/rozgaarrhythms) for **himself and his partner** so both could run completely private, independent job searches—each with their own CV, salary rules, locations, browser logins, and application queues—powered by one shared local engine. We open-sourced the clean engine so anyone can run their own search (or share one machine with a partner/family member) without handing CVs or credentials to third-party SaaS trackers.

---

## Why Kairos?

- **Your CV, your profession, your workspace:** All CVs, profiles, databases, and logs live outside the repo in your own `JOBS_HOME` folder. Whether you work in software engineering, medicine, finance, sales, operations, or design, ranking and applications adapt strictly to **your** CV.
- **Zero-cloud core by default:** Parsing, embeddings (`fastembed`), TF-IDF scoring, location filtering, answer memory, and SQLite live locally on your computer.
- **Deterministic-first Answer Ladder:** Repeatable answers and binding questions (work authorization, sponsorship, notice period, salary expectations) use deterministic rules and learned Teach Mode memory—never hallucinated by an LLM. Unknown open-ended questions fall back to a local [Ollama](https://ollama.com) model (`qwen3:4b-instruct`).
- **Focus-safe automation:** Runs a dedicated, isolated Google Chrome profile (`~/.chrome-automation/<person>`) in headless or hidden background mode so your active desktop windows and focus stay undisturbed.
- **Multi-user ready:** Support one person or multiple household users/partners with clean workspace isolation (`JOBS_HOME` + dedicated Chrome ports `9222`, `9223`, ...) and optional remote browser execution.

---

## Important Limitations (Please Read First)

1. **CAPTCHAs are NOT solved automatically yet:**
   Kairos does **not** bypass or solve CAPTCHAs (reCAPTCHA, hCaptcha, Cloudflare Turnstile). When a form stops at a CAPTCHA, Kairos fills every reachable field, logs the application in `data/captcha_pending.md`, and keeps the Chrome tab open (up to `MAX_CAPTCHA_TABS = 25`) so you can solve the CAPTCHA and submit manually. Once you close or submit that tab, Kairos records it as sent on the next pass. **Community contributions for smoother human-in-the-loop CAPTCHA notifications, mobile hand-off, and solver integrations are welcome — see [CONTRIBUTING.md](./CONTRIBUTING.md)!**
2. **LinkedIn is Manual-Only by default:**
   To protect accounts from platform rate limits or restrictions, automated applying on `linkedin.com` is **disabled by default** (`limits.linkedin_manual_only: true`). Instead, Kairos can read your LinkedIn job alert emails (`jobs replies-sync` / `linkedin_alerts.py`) and rank them for you to apply manually.

---

## Dashboard Tabs Preview

*(Captured from a local demo workspace using synthetic sample data)*

| Ranked Jobs & Match Reasons | Live Autopilot & Logs | Location & Hard Filters |
|---|---|---|
| ![Jobs Tab](./docs/demo/tab-jobs.png) | ![Autopilot Tab](./docs/demo/tab-autopilot.png) | ![Filters Tab](./docs/demo/tab-filters.png) |

---

## Quick Start: Using an AI Coding Agent (Recommended)

If you use an AI coding agent (**Claude Code**, **Antigravity**, **Codex**, **Cursor**, or **Gemini CLI**), [`AGENTS.md`](./AGENTS.md) and [`CLAUDE.md`](./CLAUDE.md) include built-in onboarding rules. **The agent is explicitly instructed to ask what you want to install/enable before changing your system.**

Clone the repo, open it in your agent, and paste:

```text
Read AGENTS.md and README.md. Before installing anything optional, ask me what components I want to install (local engine only, headless vs visible Chrome, Ollama local LLM, Tailscale, Cloudflare Worker + Tunnel, Gmail reply sync, or multi-user partner setup). Then help me create my own JOBS_HOME workspace folder outside this repo, analyze my CV from $JOBS_HOME/profile/cv/, generate my custom profile based only on my CV, and verify everything works.
```

---

## Manual Installation & Setup

### 1. Prerequisites
- **Python 3.11+** (`uv` or `venv`)
- **Google Chrome** installed locally
- **Optional:** [Ollama](https://ollama.com) (`ollama pull qwen3:4b-instruct`) for offline open-ended question answering
- **Optional:** [Tailscale](https://tailscale.com) or [Cloudflare Wrangler](https://developers.cloudflare.com/workers/wrangler/) + `cloudflared` for remote access

### 2. Clone & Install

```bash
git clone https://github.com/rozgaarrhythms/kairos-automation.git
cd kairos-automation

uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e .
# Or: python3 -m venv .venv && .venv/bin/pip install -e .
```

### 3. Create Your Own Private Workspace Folder (`JOBS_HOME`)

Never store your CV or personal profile files inside the git repository. Create a dedicated folder elsewhere on your computer:

```bash
mkdir -p ~/kairos-workspaces/me/profile/cv ~/kairos-workspaces/me/data
export JOBS_HOME=~/kairos-workspaces/me
export JOBS_PERSON=me
export JOBS_CDP_PORT=9222
```

Copy the neutral starter templates into your new folder:

```bash
cp templates/profile/boards.seed.json "$JOBS_HOME/profile/"
cp templates/profile/portals.yaml "$JOBS_HOME/profile/"
cp templates/profile/profile.example.yaml "$JOBS_HOME/profile/profile.yaml"
cp templates/profile/title_map.example.yaml "$JOBS_HOME/profile/title_map.seed.yaml"
cp templates/profile/knowledge.example.md "$JOBS_HOME/profile/knowledge.md"
cp templates/profile/top_companies.example.yaml "$JOBS_HOME/profile/top_companies.yaml"
```

### 4. Add Your CV & Customize Your Profile

1. Drop your resume (`.pdf` or `.md`) into **`$JOBS_HOME/profile/cv/`** (for example, `my-cv.pdf`).
2. Edit **`$JOBS_HOME/profile/profile.yaml`** and **`$JOBS_HOME/profile/title_map.seed.yaml`** so every field (`cv.source`, `cv.pdf`, `identity`, `answers`, `search.seed_titles`, `search.skills`, `search.role_statements`, `search.location`, `search.company_queries`) reflects **your own CV and target roles**.
3. Import your CV evidence, initialize the database, and verify:

```bash
.venv/bin/jobs profile import
.venv/bin/jobs init
.venv/bin/jobs doctor
```

### 5. Launch Chrome, Sign In Once, and Run Kairos

Start your isolated Chrome profile (`~/.chrome-automation/$JOBS_PERSON`) and log into the job boards you want to use (Naukri, Indeed, Gmail):

```bash
# Start visible the first time so you can sign in manually:
.venv/bin/python -c "from engine.apply import chrome; print(chrome.start('https://mail.google.com', headless=False))"

# Start the web dashboard:
.venv/bin/jobs serve --port 8791
```

Open **`http://127.0.0.1:8791`** to manage roles, run discovery (`Find new jobs`), review **Teach Mode**, inspect **Autopilot**, and track **Replies**.

CLI quick commands:

```bash
.venv/bin/jobs sweep                 # Discover & rank new jobs across configured boards
.venv/bin/jobs top                   # View top-ranked jobs in terminal
.venv/bin/jobs teach                 # Record your manual answers cleanly into qa_memory
.venv/bin/jobs run-all --target 20 --platforms companies,naukri,indeed,portals,boards --headless
.venv/bin/jobs captcha-queue         # Re-open parked CAPTCHA forms for manual completion
```

---

## Remote Access: Tailscale & Cloudflare Worker + Tunnel

You can keep Kairos running on a desktop/Mac at home and access your dashboard (or let a partner access theirs) from anywhere:

- **Tailscale (`tailscale serve --bg 8791`):**
  Exposes your local dashboard privately over HTTPS only to devices signed into your Tailscale tailnet—zero public URLs or auth setup required.
- **Cloudflare Worker + Quick Tunnel ([`kairos/worker/`](./kairos/worker) + [`tools/kairos_online.py`](./tools/kairos_online.py)):**
  Gives you a fixed HTTPS URL (`https://<your-worker>.workers.dev`) with PBKDF2 password login, HMAC session cookies, multi-user switching, auto-healing `cloudflared` quick tunnels, and an `X-Kairos-Gate` header check (`engine/api.py`) so raw `.trycloudflare.com` URLs cannot bypass authentication.
- **Partner Remote Chrome Agent ([`kairos/agent/kairos_agent.py`](./kairos/agent/kairos_agent.py)):**
  Lets a second user run Chrome on **their own computer** with **their own logins and home IP**, while the engine on the primary host drives applications securely over an authenticated tunnel (`JOBS_CHROME=remote`).

Full step-by-step deployment commands for all three options are in **[docs/REMOTE_ACCESS.md](./docs/REMOTE_ACCESS.md)**.

---

## Multi-User / Partner Mode

Run two completely isolated job searches on one host using separate `JOBS_HOME` workspaces and Chrome ports:

```bash
# Primary user -> dashboard :8791, Chrome :9222
JOBS_HOME=~/kairos-workspaces/person-a JOBS_PERSON=person-a JOBS_CDP_PORT=9222 .venv/bin/jobs serve --port 8791

# Partner -> dashboard :8792, Chrome :9223
JOBS_HOME=~/kairos-workspaces/person-b JOBS_PERSON=person-b JOBS_CDP_PORT=9223 .venv/bin/jobs serve --port 8792
```

Helper runners in [`tools/`](./tools): `tools/person.sh`, `tools/forever.sh`, `tools/kairos_run.sh`, `tools/kairos_online.py`, `tools/tracker.py` (Excel/Sheet workbook exporter), and `tools/focus_guard.sh`.

---

## Documentation Index

- **[AGENTS.md](./AGENTS.md)** & **[CLAUDE.md](./CLAUDE.md)** — Mandatory AI agent onboarding rules (ask before installing + CV-first setup)
- **[docs/AGENT_SETUP.md](./docs/AGENT_SETUP.md)** — Detailed setup prompt & manual installation walkthrough
- **[docs/REMOTE_ACCESS.md](./docs/REMOTE_ACCESS.md)** — Tailscale, Cloudflare Worker + `cloudflared` tunnel, and Remote Chrome Agent guide
- **[docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md)** — Workspace separation, Answer Ladder, focus-safe Chrome hooks, and CAPTCHA queue design
- **[docs/job-platforms.md](./docs/job-platforms.md)** — Researched reference matrix of 100 job boards
- **[.env.example](./.env.example)** — Environment variables reference
- **[templates/profile/profile.example.yaml](./templates/profile/profile.example.yaml)** — Profile schema example
- **[CONTRIBUTING.md](./CONTRIBUTING.md)** — How to contribute (CAPTCHA UX, ATS adapters, privacy rules)

---

## License

Released under the [MIT License](./LICENSE).

Repository: **https://github.com/rozgaarrhythms/kairos-automation**
