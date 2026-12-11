# Guided Setup & AI Agent Onboarding

Whether you install Kairos manually or hand this repository to an AI coding agent (Claude Code, Antigravity, Codex, Cursor, Gemini CLI), follow these steps so your CVs, preferences, and browser sessions stay 100% private in your own workspace folder.

---

## Option A: Let Your AI Coding Agent Set Everything Up

Paste this prompt to your coding agent inside the cloned `kairos-automation` folder:

> Read `AGENTS.md` and `README.md`. Before installing anything optional, ask me which components I want to enable (local dashboard only, headless vs visible Chrome, Ollama `qwen3:4b-instruct`, Tailscale or Cloudflare remote access, Gmail reply tracking, or a second partner workspace). Then help me create a separate `JOBS_HOME` folder outside the repo, inspect my CV from `JOBS_HOME/profile/cv/`, build my custom `profile.yaml` and `title_map.seed.yaml` based only on my CV, run `jobs profile import && jobs init && jobs doctor`, and verify everything works.

The agent is explicitly instructed in `AGENTS.md` and `CLAUDE.md` to confirm your installation choices before modifying your system.

---

## Option B: Step-by-Step Manual Installation

### 1. Prerequisites
- **Python 3.11+** (`uv` or `venv` + `pip`)
- **Google Chrome** installed (macOS path `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`; Linux/Windows users can adjust `CHROME` in `engine/apply/chrome.py`)
- Optional: [Ollama](https://ollama.com) for local offline LLM question answering (`ollama pull qwen3:4b-instruct`)

### 2. Clone & Install Dependencies

```bash
git clone https://github.com/rozgaarrhythms/kairos-automation.git
cd kairos-automation

# Using uv (recommended)
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e .

# Or using standard python venv
python3 -m venv .venv
.venv/bin/pip install -e .
```

If Playwright browsers aren't wired yet (Kairos uses system Google Chrome via CDP, plus Playwright Python client):

```bash
.venv/bin/python -c "import playwright; print('playwright ok')"
```

Optional local LLM setup:

```bash
ollama pull qwen3:4b-instruct
```

### 3. Create Your Dedicated Workspace Folder (Outside the Repo)

Keep all personal data (`cv/`, `profile.yaml`, `data/jobs.db`, screenshots, logs) in a separate directory pointed to by `JOBS_HOME`:

```bash
export JOBS_HOME="$HOME/kairos-workspaces/me"
export JOBS_PERSON="me"
export JOBS_CDP_PORT="9222"

mkdir -p "$JOBS_HOME/profile/cv" "$JOBS_HOME/data"
cp templates/profile/boards.seed.json "$JOBS_HOME/profile/"
cp templates/profile/portals.yaml "$JOBS_HOME/profile/"
```

### 4. Drop Your CV & Build Your Tailored Profile

1. Copy your resume PDF or Markdown file into **`$JOBS_HOME/profile/cv/my-cv.pdf`** (or `my-cv.md`).
2. Copy the templates and edit them for **your own role, skills, experience, location, and salary expectations**:
   ```bash
   cp templates/profile/profile.example.yaml "$JOBS_HOME/profile/profile.yaml"
   cp templates/profile/title_map.example.yaml "$JOBS_HOME/profile/title_map.seed.yaml"
   cp templates/profile/knowledge.example.md "$JOBS_HOME/profile/knowledge.md"
   cp templates/profile/top_companies.example.yaml "$JOBS_HOME/profile/top_companies.yaml"
   ```
3. Update `cv.source` / `cv.pdf` in `$JOBS_HOME/profile/profile.yaml` to match your filename, and customize `identity`, `answers`, `search.seed_titles`, `search.title_must_have`, `search.title_never`, and `search.location`.
4. Import your CV evidence chunks, initialize the database, and verify:
   ```bash
   .venv/bin/jobs profile import
   .venv/bin/jobs init
   .venv/bin/jobs doctor
   ```

### 5. Launch Chrome & Dashboard

Start your isolated Chrome instance and sign in once to job portals you use (e.g., Naukri, Indeed, Gmail):

```bash
# Headless or visible (use visible first to log in once!)
.venv/bin/python -c "from engine.apply import chrome; print(chrome.start('https://mail.google.com', headless=False))"
```

Start the dashboard web UI:

```bash
.venv/bin/jobs serve --port 8791
```

Open **`http://127.0.0.1:8791`** in your regular browser!

### 6. Discover, Rank, Teach, and Apply

- **Discover & Rank jobs:**
  ```bash
  .venv/bin/jobs sweep
  .venv/bin/jobs top
  ```
- **Teach mode (learn your personal form answers as you apply once manually):**
  ```bash
  .venv/bin/jobs teach
  ```
- **Autopilot across configured lanes:**
  ```bash
  .venv/bin/jobs run-all --target 20 --platforms companies,naukri,indeed,portals,boards --headless
  ```
- **Review pending CAPTCHA tabs:**
  Any site presenting a CAPTCHA stays open in your dedicated Chrome (`data/captcha_pending.md`). Solve it manually and submit!
