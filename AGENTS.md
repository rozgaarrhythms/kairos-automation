# AI Coding Agent Onboarding Guide (`AGENTS.md`)

Welcome! If a user pointed you at this repository to install or configure **Kairos Automation**, follow this exact protocol so nothing unwanted gets installed and **zero personal data** ever touches the shared repo.

## 1. STOP and Ask the User What They Want to Install First

Before running any installation command, pulling LLM models, or configuring cloud services, **ask the user** which components they want enabled:

1. **Core Local Engine (Required):** Python 3.11+ virtual environment, `jobs` CLI, local SQLite database, and localhost dashboard (`http://127.0.0.1:8791`).
2. **Browser Mode:** Dedicated automation Chrome (`~/.chrome-automation/<name>`) running **visible** (recommended during initial logins) or **headless** (`--headless`).
3. **Local LLM Fallback (Optional):** Install/use **Ollama** with `qwen3:4b-instruct` (~2.5 GB) for answering unknown form questions offline, OR stay rules/memory-only, OR configure optional `GEMINI_API_KEY`.
4. **Remote Access (Optional):** Choose one:
   - **Localhost only** (no remote exposure)
   - **Tailscale** (`tailscale serve` over private Tailnet WireGuard)
   - **Cloudflare Worker + Quick Tunnel** (`kairos/worker/` + `tools/kairos_online.py` for a fixed password-protected HTTPS URL + optional `kairos/agent/kairos_agent.py` for a partner's Chrome on another computer)
5. **Email Reply & Alert Sync (Optional):** Read interview replies and LinkedIn job alert emails from an IMAP inbox (`jobs replies-sync`).
6. **Multi-User / Partner Setup (Optional):** Separate workspace folders & Chrome ports (`9222`, `9223`, ...) for two or more people sharing one engine.

Wait for the user's choices before installing optional components.

---

## 2. Create a Separate User Workspace Folder (`JOBS_HOME`)

Never put personal CVs, `profile.yaml`, `data/jobs.db`, or credentials inside the cloned `kairos-automation` repository.

Instruct or help the user create a dedicated folder **outside** the repo:

```bash
mkdir -p ~/kairos-workspaces/me/profile/cv ~/kairos-workspaces/me/data
export JOBS_HOME=~/kairos-workspaces/me
```

Copy baseline non-personal reference files into their workspace:

```bash
cp templates/profile/boards.seed.json "$JOBS_HOME/profile/"
cp templates/profile/portals.yaml "$JOBS_HOME/profile/"
```

---

## 3. CV-First Personalization (Analyze THEIR CV Only)

1. Ask the user to drop their CV PDF or Markdown file into **`$JOBS_HOME/profile/cv/`** (e.g., `my-cv.pdf` or `my-cv.md`).
2. Read **their** CV carefully (if PDF, extract text with `.venv/bin/python -c "from pathlib import Path; from engine.profile.profile import cv_text; print(cv_text(Path(...)))"`).
3. Build `$JOBS_HOME/profile/profile.yaml`, `$JOBS_HOME/profile/title_map.seed.yaml`, `$JOBS_HOME/profile/top_companies.yaml`, and `$JOBS_HOME/profile/knowledge.md` **strictly tailored to their actual profession, experience level, skills, location, and compensation expectations**.
   - **NEVER copy example job roles, industries, companies, or cities from `templates/profile/*.example.*`** if the user works in a different field (Kairos supports software engineering, medicine, finance, operations, marketing, design, etc.).
   - Use neutral key schemas matching `templates/profile/profile.example.yaml` and `templates/profile/title_map.example.yaml`.
4. Run initial profile import and checks:
   ```bash
   export JOBS_HOME=~/kairos-workspaces/me
   .venv/bin/jobs profile import
   .venv/bin/jobs init
   .venv/bin/jobs doctor
   ```

---

## 4. Important Guardrails & Known Limitations

- **CAPTCHAs are NOT solved automatically:** When a site presents a CAPTCHA (reCAPTCHA, hCaptcha, Cloudflare Turnstile), Kairos fills the rest of the form, logs it to `data/captcha_pending.md`, and keeps up to `MAX_CAPTCHA_TABS = 25` Chrome tabs open for manual human submission. Never attempt to programmatically bypass CAPTCHAs or anti-bot walls.
- **LinkedIn is manual-only by default:** `limits.linkedin_manual_only` defaults to `true` to protect user accounts from restrictions. Never enable automated LinkedIn submission unless the user explicitly edits their own `profile.yaml` and accepts the risk.
- **Chrome isolation:** Kairos uses `~/.chrome-automation/<JOBS_PERSON>` on `JOBS_CDP_PORT` (`9222`+) — never attach to the user's daily personal Chrome profile.
- **Never commit personal files:** Keep `JOBS_HOME` outside git, and keep `.gitignore` intact.

See `docs/AGENT_SETUP.md`, `docs/REMOTE_ACCESS.md`, and `docs/ARCHITECTURE.md` for detailed commands.
