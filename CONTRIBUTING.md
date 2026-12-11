# Contributing to Kairos Automation

Thank you for helping improve Kairos Automation!

## Priority Areas Where Help Is Needed

1. **CAPTCHA & Anti-Bot Human-in-the-Loop Workflows (Top Need)**
   - Kairos currently does **not** bypass or solve CAPTCHAs automatically. When a careers site shows reCAPTCHA, hCaptcha, or Cloudflare Turnstile, Kairos fills everything else and parks the tab (`MAX_CAPTCHA_TABS = 25`, logged in `data/captcha_pending.md` / `data/captcha_tabs.json`) for manual completion.
   - We welcome better UX for notifying users when CAPTCHA tabs are ready, mobile/remote hand-off flows through the Cloudflare Worker, cleaner iframe field detection *before* the CAPTCHA appears, and per-ATS behavior notes.
   - Note: PRs must never ship credential-stealing code or illegal/abusive bypasses.

2. **New Job Board & ATS Adapters**
   - Clean, deterministic form adapters under `engine/apply/` (e.g., Workday, Ashby, Greenhouse, Lever, Keka, Darwinbox, SmartRecruiters, Zoho Recruit, Rippling).
   - Keep ATS matching modular and domain-agnostic so the engine works for **any** profession (engineering, medicine, finance, sales, operations, design, etc.).

3. **Dashboard & Multi-User UX**
   - Accessibility, queue visibility, and better mobile layout in `engine/web/index.html`.
   - Onboarding wizards for `jobs init` and CV parsing across additional formats (`.docx`, multi-column PDFs).

4. **Test Coverage**
   - Add unit tests under `tests/test_engine.py` (never depend on live external logins or real personal data).

## Strict Privacy Rule for Pull Requests

- **NEVER commit personal data**: no real CVs, emails, phone numbers, residential addresses, `profile/profile.yaml`, `data/jobs.db`, cookies, Keychain passwords, Cloudflare secrets, or API keys.
- Use fictional example data (`Sam Rivera`, `sam@example.com`, `ExampleCorp`) in tests and docs.
- Run tests before opening a PR:
  ```bash
  python -m unittest discover -s tests -v
  ```
