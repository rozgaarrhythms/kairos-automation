KAIROS HOURLY SUPERVISION (optional scheduled check template).
Run unattended inside the active workspace (`JOBS_HOME` or repo root). Fix mechanical issues directly and report concisely.

0. LINKEDIN IS MANUAL-ONLY by default: never automate linkedin.com unless the user profile explicitly sets `limits.linkedin_manual_only: false`.
1. HEALTH: verify active loops (`data/forever.pid` and any `people/*/data/forever.pid`). If a loop died without `data/STOP`, restart it with `zsh tools/kairos_run.sh start <person>`. Report if `data/linkedin_hold` exists so the user can re-sign-in manually.
2. PROFILE DRIFT: inspect recent `apply:*` sent events in `data/jobs.db`. If off-track roles slipped through, tighten that workspace's `profile/profile.yaml` (`off_track_words`, `title_never`, `needs_ai_jd`) without modifying other users' profiles.
3. STUCK FORMS (skipping CAPTCHA tabs held for manual solving): group recent stuck reasons.
   - Questions: answer truthful items in `data/escalations.jsonl` using `.venv/bin/python -m engine.cli coach "<exact question>" "<answer>" --kind <kind> --why "supervisor"`. Never invent experience.
   - Mechanical bugs that repeat: inspect safely via `engine.apply.chrome.new_page` in a background tab without activating Chrome or stealing focus. Fix, run unit tests (`python -m unittest discover -s tests`), and restart the loop.
4. Finish: run `.venv/bin/python tools/tracker.py` if configured, log notes to `data/qc_notes.md`, and summarize sent count, fixes made, and items needing human action.
