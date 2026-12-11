# Claude Code Instructions (`CLAUDE.md`)

Read `AGENTS.md` before doing anything else.

## Mandatory Setup Rule
When asked to set up or install Kairos Automation:
1. **Ask the user first** what optional components they want (Local only vs Ollama LLM vs Tailscale vs Cloudflare Worker/Tunnel vs Partner Remote Agent vs Gmail sync).
2. Set up a dedicated **`JOBS_HOME`** workspace folder **outside** this repository (`mkdir -p ~/kairos-workspaces/<name>/profile/cv ~/kairos-workspaces/<name>/data`).
3. Ask the user to place **their CV** in `$JOBS_HOME/profile/cv/`, extract and analyze **their** CV, and generate `profile.yaml`, `title_map.seed.yaml`, `top_companies.yaml`, and `knowledge.md` tailored strictly to **their** background and career goals.
4. Explain that **CAPTCHAs are not solved automatically yet** (Kairos pauses and leaves the tab open for manual human submit) and **LinkedIn automation is off by default** (`limits.linkedin_manual_only: true`).
5. Never commit real CVs, `profile.yaml`, `jobs.db`, phone numbers, emails, or secrets to this repository.
