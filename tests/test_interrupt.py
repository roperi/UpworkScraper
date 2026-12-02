"""Ctrl+C (SIGINT) while descriptions are being formatted."""

import os
import signal
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[1]
KEY = "sk-or-test-SECRET-789"
# Only stops a broken run from hanging; the test does not pass or fail on speed.
HANG_GUARD_SECONDS = 60

# Runs main() with fakes only. Calls for new0 and new1 answer at once; every other
# call blocks for ever, as a request stuck in HTTP would, so the process can only exit
# if it does not wait for them.
CHILD = """
import json, logging, signal, sys, threading
from pathlib import Path

from upwork_scraper import app
from upwork_scraper.browser import BrowserSpec
from upwork_scraper.config import Settings


class Driver:
    def quit(self):
        pass

    def execute_cdp_cmd(self, *args):
        return {}

    def execute_script(self, *args):
        return None

    def get_log(self, kind):
        return []


def post(url, headers, body, timeout):
    text = json.loads(body)["messages"][1]["content"]
    if "new0." not in text and "new1." not in text:
        threading.Event().wait()
    return 200, json.dumps({"choices": [{"message": {"content": text}}]}).encode()


signal.signal(signal.SIGINT, signal.default_int_handler)
settings = Settings(
    username="user@example.com",
    password="secret",
    first_name="FirstName",
    database_path=Path(sys.argv[1]),
    openrouter_api_key=sys.argv[2],
    openrouter_model="vendor/model",
)
logger = logging.getLogger("upwork_scraper")
logger.setLevel(logging.INFO)
logger.addHandler(logging.StreamHandler(sys.stdout))
ids = [f"new{i}" for i in range(10)]
app.load_settings = lambda: settings
app._logger = lambda level: logger
app.launch_driver = lambda s: (Driver(), BrowserSpec(Path("/usr/bin/chrome"), "1"))
app.login = lambda *a: True
app._load_job_list = lambda *a: None
app._save_snapshot = lambda *a: {}
app._posts_and_urls = lambda *a: (ids, [f"/jobs/{i}/" for i in ids])
app.parse_job_details = lambda rows, job_url: {
    "job_id": rows[0],
    "job_url": job_url,
    "job_title": "Title",
    "posted_date": None,
    "job_description": f"Invented text for {rows[0]}.",
    "job_tags": "[]",
    "job_proposals": "new",
}
real = app.format_description
app.format_description = lambda *a, **kw: real(*a, post=post, **kw)
raise SystemExit(0 if app.main([]) else 1)
"""


def test_sigint_exits_without_waiting_and_keeps_jobs_and_completed_results(tmp_path):
    database = tmp_path / "jobs.db"
    child = subprocess.Popen(
        [sys.executable, "-u", "-c", CHILD, str(database), KEY],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(REPOSITORY), "PYTHON_DOTENV_DISABLED": "1"},
    )
    watchdog = threading.Timer(HANG_GUARD_SECONDS, child.kill)
    watchdog.start()
    try:
        output = ""
        while "2/10 completed" not in output:
            line = child.stdout.readline()
            assert line, output
            output += line
        child.send_signal(signal.SIGINT)
        rest, _ = child.communicate(timeout=HANG_GUARD_SECONDS)
        output += rest
    finally:
        watchdog.cancel()
        child.kill()
        child.wait()

    assert child.returncode == 0, output
    assert "Traceback" not in output
    assert "Formatting interrupted: 8 of 10 jobs left unformatted" in output
    assert "database commit succeeded" in output
    assert KEY not in output
    conn = sqlite3.connect(database)
    counts = conn.execute("SELECT COUNT(*), COUNT(job_description_formatted) FROM jobs").fetchone()
    conn.close()
    assert counts == (10, 2)
