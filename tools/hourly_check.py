"""Optional unattended hourly supervision helper via Claude CLI. Prompt: tools/hourly_check.md."""
import os
import shutil
import subprocess
import time
from pathlib import Path

JOBS = Path(__file__).resolve().parents[1]
LOCK = JOBS / "data" / "hourly_check.lock"
LOG = JOBS / "data" / "hourly_check.log"


def main():
    if LOCK.exists() and time.time() - LOCK.stat().st_mtime < 90 * 60:
        return                                          # the previous check is still running
    LOCK.write_text(str(os.getpid()))
    try:
        env = {**os.environ, "PATH": f"{Path.home()}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"}
        claude = shutil.which("claude", path=env["PATH"]) or str(Path.home() / ".local/bin/claude")
        with LOG.open("a") as f:
            f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M')} hourly check\n")
        r = subprocess.run([claude, "-p", (JOBS / "tools/hourly_check.md").read_text(), "--model", "sonnet",
                            "--allowedTools", "Bash", "Read", "Edit", "Write", "Grep", "Glob"],
                           cwd=JOBS, env=env, capture_output=True, text=True, timeout=55 * 60)
        out = (r.stdout or "") + (r.stderr or "")
        with LOG.open("a") as f:
            f.write(out + "\n")
        summary = " ".join(out.strip().splitlines()[-4:])[:220].replace('"', "'").replace("\\", "")
        subprocess.run(["osascript", "-e", f'display notification "{summary}" with title "Kairos hourly check"'], capture_output=True)
    finally:
        LOCK.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
