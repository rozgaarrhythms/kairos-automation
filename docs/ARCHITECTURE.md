# Architecture Overview

Kairos Automation separates **code**, **per-user workspaces**, and **browser automation** so multiple people can run independent job searches from one shared repository without mixing CVs, SQLite state, or browser sessions.

```
kairos-automation/              <-- Shared open-source code (zero personal data)
├── engine/
│   ├── cli.py                  <-- `jobs` CLI entrypoint
│   ├── api.py                  <-- HTTP server + CSRF + X-Kairos-Gate auth guard
│   ├── service.py              <-- Dashboard state, role map, tasks, escalations
│   ├── core/db.py              <-- Separates CODE from JOBS_HOME (data/ & profile/)
│   ├── profile/                <-- CV PDF/MD parser -> profile/evidence.yaml
│   ├── discover/               <-- Multi-lane job ingestion + title plausibility
│   ├── match/                  <-- Title map + TF-IDF + BGE-small + location matrix
│   ├── apply/                  <-- Focused Chrome CDP + form brain + answer ladder
│   ├── tailor/                 <-- Local tailoring helpers
│   ├── track/                  <-- IMAP + browser Gmail reply sync
│   └── web/index.html          <-- Single-page dashboard UI (no build step)
├── kairos/
│   ├── worker/                 <-- Cloudflare Worker auth gate & proxy
│   └── agent/                  <-- Optional remote Chrome tunnel agent
├── tools/                      <-- Multi-user runners, focus guard, tracker export
└── templates/profile/          <-- Sanitized starter YAML/MD templates

~/kairos-workspaces/<user>/     <-- Private user directory (JOBS_HOME, outside git)
├── profile/
│   ├── cv/                     <-- Your resume PDF / Markdown
│   ├── profile.yaml            <-- Your identity, pay, location, filters, limits
│   ├── evidence.yaml           <-- Proof bullets extracted from your CV
│   ├── title_map.seed.yaml     <-- Your role families & titles
│   ├── top_companies.yaml      <-- Tier-1 companies scanned first
│   └── portals.yaml            <-- Additional career portals
└── data/
    ├── jobs.db                 <-- SQLite database (jobs, scores, qa_memory, events)
    ├── captcha_pending.md      <-- Forms parked at CAPTCHAs for manual submit
    └── escalations.jsonl       <-- Questions awaiting user clarification
```

## Answer Ladder (`engine/apply/answer.py`)

Every application question passes down a strict deterministic-first pipeline:

1. **Memory (`qa_memory`)**: Reuses exact answers learned in **Teach Mode** or coached via CLI/dashboard (skipped for job-dependent binding questions like salary).
2. **Rules (`by_rules` + `profile.yaml`)**: Deterministic matching for work authorization, visa sponsorship, notice period, years of experience, CTC/salary expectations, location, demographics, and CV contact fields. Binding legal/pay fields never fall through to an LLM.
3. **Local LLM (`ollama`, default `qwen3:4b-instruct`)**: Handles novel open-ended prompts locally with zero API cost.
4. **Optional Cloud LLM (`GEMINI_API_KEY`)**: Used only if configured and Ollama declines/fails.
5. **Conservative Fallback + Escalation**: Makes a safe structured guess (unless risky) and logs the question to `data/escalations.jsonl` / `data/qc_notes.md` so the user can verify and save the canonical answer for future forms.

## Focus-Safe Browser Automation & CAPTCHA Policy

- **Never steals desktop focus:** Dedicated Chrome launches behind existing windows (`-g -j` on macOS or `--headless=new`). Popups are intercepted (`open_behind`) into background tabs so active work is uninterrupted.
- **Human-in-the-loop CAPTCHAs:** Kairos never bypasses CAPTCHAs. When reCAPTCHA, hCaptcha, or Turnstile blocks submission, all reachable fields are filled, the URL/company/title are recorded in `data/captcha_pending.md`, and the tab stays open (up to `MAX_CAPTCHA_TABS = 25`) for the user to solve and submit. Closing or submitting that tab marks the job `sent` on the next sweep (`user_finished`).
- **LinkedIn safety default:** `limits.linkedin_manual_only` defaults to `true`. Instead of automating `linkedin.com`, Kairos can read LinkedIn job alert emails (`engine/discover/linkedin_alerts.py`) and list matched jobs for manual application.
