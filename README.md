<h1 align="center">Upwork Scraper</h1>
<h2 align="center">Python + Selenium + SQLite</h2>

---

Upwork Scraper performs a single authenticated scrape of Upwork Best Matches and stores job data in SQLite. The browser remains visible so Upwork verification or two-factor authentication can be completed manually when required.

SQLite is the application's only persistence format. The scraper does not create or export CSV files.

Upwork Scraper is designed to automate the process of scraping job postings from **Upwork Best Matches**. It utilizes Selenium for web scraping and interacts with the Upwork website to extract job details, including job titles, descriptions, and proposals. The script then stores the extracted data in a SQLite database for easy access and retrieval.

The script provides a streamlined solution for users who want to efficiently search for new job opportunities on Upwork without the hassle of manually browsing through job listings.

---
## Benefits

- **Time Saving:** Automates the process of scraping job postings from Upwork, saving users time and effort.
- **Efficient Job Search:** Facilitates a more efficient job search experience by automatically collecting and organizing job details.
- **Scheduler Friendly:** Each invocation performs one scrape and exits; use cron or systemd for recurring runs.

## Key Features

- **Automated Scraping:** Automatically scrolls through job postings on Upwork and extracts relevant job details.
- **Database Integration:** Stores job details in a SQLite database for easy access and retrieval.


## Disclaimer

This script is designed to automate the process of scraping job postings from Upwork in order to streamline the job searching experience. It aims to save time and effort for individuals who regularly check for new job opportunities on the site.

While the script is intended to be a helpful tool, users should be aware that scraping data from Upwork may potentially violate Upwork's terms of service or other legal agreements. It is important to use this script responsibly and in accordance with all applicable laws and regulations.

The author of this script disclaims any liability for the misuse or improper use of the script. Users assume all risks associated with its use, including any legal consequences that may arise from violating Upwork's terms of service.

By using this script, you agree to use it responsibly and to comply with all applicable laws and regulations. The author encourages users to review Upwork's terms of service and other legal agreements before using this script.

Use this script at your own discretion and risk.

## Requirements

- Python 3.11+
- [uv](https://docs.astral.sh/uv/)
- Selenium
- Undetected Chromedriver
- SQLite3
- Google Chrome or Chromium

## Tested Environment

This program has been tested and verified to work correctly in Python 3.11.

## Installation with uv (recommended)

Install [uv](https://docs.astral.sh/uv/) and synchronize the locked environment:

```bash
uv sync --locked
```

Upgrading from the previous project layout? Read the [migration guide](MIGRATION.md) first.

Run the scraper with:

```bash
uv run upwork-scraper
```

For maintainers and contributors, the Makefile is the canonical interface for local development:

```bash
make help          # list available targets
make install       # synchronize the locked uv environment
make check         # run tests, lint, formatting, and type checks
make validate      # validate local configuration and browser discovery
make validate-login # run the live login validation
```

The `make hooks` and `make security` targets are maintainer-only safeguards. Typical users
can use the `uv run` commands below without installing Gitleaks or pre-commit.

The legacy command remains supported:

```bash
uv run python upwork_best_matches_scraper.py
```

### Maintainer and contributor checks

Gitleaks and pre-commit are development safeguards, not runtime requirements. Typical users
who only install and run Upwork Scraper can skip this section.

Maintainers and contributors should install the pre-commit hooks once per clone:

```bash
uv run pre-commit install
```

The hooks run Ruff and Gitleaks before each commit. Gitleaks scans staged changes for
credentials and other secrets. Install Gitleaks separately and ensure it is available on
your `PATH`; use the [official Gitleaks releases](https://github.com/gitleaks/gitleaks/releases)
for installation. The project pins the hook definition to Gitleaks `v8.30.1`.

To run all hooks manually:

```bash
uv run pre-commit run --all-files
```

If Gitleaks reports a real secret, stop and rotate it before committing. Do not bypass the
hook unless the finding has been reviewed and is demonstrably a false positive.

## Configuration

Copy `.env.example` to `.env` and set the required credentials:

```
cp .env.example .env
```

`.env` must not be committed. For production or scheduled execution, environment variables may be supplied directly by the service manager instead.

```dotenv
UPWORK_USERNAME=your-email@example.com
UPWORK_PASSWORD=replace-me
```

**Configuration**
* `UPWORK_USERNAME` is required. `UPWORK_PASSWORD` is optional.
  Accounts connected to Google or Apple can leave it unset and complete authentication manually
  in the visible browser. The same manual flow supports Upwork password entry and two-step
  verification.
* `UPWORK_FIRST_NAME` is required and must contain the first name shown in the Upwork profile panel.
  The current scraper uses it to isolate the job-results text before parsing.
* `BROWSER_EXECUTABLE_PATH` is optional. Without it, Google Chrome is preferred and Chromium is used as a fallback.
* `UPWORK_PROXY_SERVER` is optional and accepts `http[s]://host:port`, `socks4://host:port`,
  `socks5://host:port`, or `host:port` (HTTP shorthand).
* `UPWORK_DATABASE_PATH`, `UPWORK_DRIVER_CACHE_DIR`, `UPWORK_BROWSER_PROFILE_DIR`,
  `UPWORK_VERIFICATION_TIMEOUT`, and `LOG_LEVEL` are optional.
* `OPENROUTER_API_KEY` and `OPENROUTER_MODEL` are optional and enable description formatting
  (see [Formatted descriptions](#formatted-descriptions-optional)). Both must be set.
* The browser profile is persistent by default, so cookies and completed Upwork
  verification can be reused on later runs. Do not use the profile directory
  concurrently from multiple scraper processes.

### Browser profile and login sessions

Upwork Scraper uses a dedicated persistent browser profile by default. On the first run, the
visible browser may require your Upwork credentials, Google or Apple login, security verification,
or two-step verification. Once authentication succeeds, later runs may reuse that session and open
directly on **Best Matches** without displaying the login form.

If Upwork expires or invalidates the saved session, the login page will appear again and the normal
credential or manual verification flow will be used. The browser profile contains sensitive session
data: do not share it, commit it, or point `UPWORK_BROWSER_PROFILE_DIR` at your personal Chrome or
Chromium profile. Do not run multiple scraper processes against the same profile concurrently.

Upwork’s login form includes a Cloudflare Turnstile panel. It verifies the browser automatically:
the form and its Continue button are disabled until the check finishes. The scraper waits for that
check to complete before submitting each step, so no manual action is normally required. A persistent
browser profile usually keeps the Cloudflare clearance cookie and skips the visible check on later
runs.

### Cloudflare block pages

Occasionally Cloudflare serves its **"Sorry, you have been blocked"** / **"Attention Required!"**
page instead of Upwork. That page is a request refusal, not a login failure: no cookie, reload, or
wait inside the browser will get past it. When the first load is refused, the request never reaches
Upwork: most likely Cloudflare's bot scoring is rejecting the automated browser session. The same
machine and network usually still load Upwork normally in Chrome, and a `curl` request from that
machine is blocked outright, so it does not indicate a network fault.

The block page can also replace a later load, after Upwork has answered an earlier page request with
a page or a redirect (2xx or 3xx). The cause of that is not known. The error message reports a later
refusal in that case. It says the request never reached Upwork only when page responses were
recorded and every one was a 403. Otherwise, for example after only a 404 or 500, or with nothing
recorded, it says that it is not known whether an earlier request reached Upwork. After detecting
the block page the scraper makes no further navigation.

The scraper detects that page and stops immediately with a message naming the block instead of
scrolling an empty feed. Every run also logs the HTTP outcome of each Upwork document load,
including the status, `cf-ray`, `cf-mitigated`, and `retry-after` values, for example:

```
[INFO] Response 403 for https://www.upwork.com/nx/find-work/best-matches (cf-ray=9d2f...-LHR, cf-mitigated=challenge, retry-after=-, time=12:00:01.250, step=authentication)
[INFO] Response 200 for https://www.upwork.com/nx/s/find-work/best-matches (cf-ray=9d2f...-LHR, cf-mitigated=-, retry-after=-, time=12:00:04.500, step=authentication)
```

Background requests to Upwork that are answered with 401, 403, or 429 are logged too, with only the
scheme, host, path, and the same three headers (no query string, body, cookies, or other headers):

```
[INFO] Refused background response 403 for https://www.upwork.com/example/path (cf-ray=example, cf-mitigated=-, retry-after=-, time=12:00:12.750, step=scrolling)
```

On both kinds of line, `time` is the local time of the response as Chrome reported it, not the time
the line was written, and `step` is the part of the run in progress at that time: `authentication`
(also used by `--validate-login`), `scrolling`, or `snapshot`. Either is `-` when it is not known.

This includes refused responses that the browser itself rejects, for example because of CORS; such
a line is written once Chrome reports the failure, with that time, or at the end of the run with no
time. At most 20 background lines are written per run. At the end, the rest are counted and
summarised per status and address, for at most 10 of these groups, largest first:

```
[INFO] 7 more refused background responses not logged
[INFO] Not logged: 403 x7 for https://www.upwork.com/example/path (first=12:00:20.000, last=12:00:41.500, steps=scrolling, snapshot)
```

Requests that fail without any response, or that workers make, may not appear. Review log lines
before sharing them, because paths can contain identifiers.

Authentication is reported as ready only after a job tile renders. If the Best Matches address shows
neither a job tile, a login form, nor the block page within 45 seconds, a scrape logs a warning that
authentication is unconfirmed and continues, so that a snapshot is still saved. If the page moves to
the login path instead, the scraper waits up to the verification timeout for the login form or the
block page, without navigating.

Because each retry from the same session extends the block:

* Do not re-run the scraper in a loop after a block. Wait several minutes and try once.
* Confirm the network is fine by opening Upwork in your normal browser.
* Reusing an aged browser profile helps: log in once manually in the scraper's visible browser and
  browse a little, so the profile carries normal cookies before automated runs reuse it.
* A proxy (`UPWORK_PROXY_SERVER`) only helps when the route itself is the problem. If your normal
  browser works from the same connection, changing proxies will not raise the automation score.

Blocks can be intermittent, and their cause is not always known. Background requests may be refused
shortly before the block page appears. If a block happens, do not rerun right away. Later, with the
scraper stopped, open the scraper's browser profile by hand and check that Best Matches loads:

```bash
chromium --user-data-dir="<scraper-profile-directory>" https://www.upwork.com/nx/s/find-work/best-matches
```

Replace the placeholder with the directory set for `UPWORK_BROWSER_PROFILE_DIR`, or the default one
if you have not set it. Use your own browser command and proxy settings if they differ. If you are
asked to sign in, do so. If you see the block page, stop and wait longer. Otherwise close the browser
fully and run the scraper once. This does not guarantee that the next run will succeed.

The browser major version is detected automatically. Users should not normally maintain a Chrome version list.

If Upwork reports network restrictions, configure the same stable proxy route that works in
your normal browser. Avoid alternating between direct access and different proxy exit IPs.
The scraper does not rotate proxies and does not accept credentials embedded in the proxy URL.

For example, an SSH SOCKS tunnel can be configured with:

```bash
ssh -N -D 1080 user@proxy-host
export UPWORK_PROXY_SERVER=socks5://127.0.0.1:1080
```

Keep the tunnel and the scraper on the same stable route for the account’s session.

Validate configuration without starting a browser login:

```bash
uv run upwork-scraper --check-config
```

Validate the live Upwork login without scraping or changing the jobs database:

```bash
uv run upwork-scraper --validate-login
```

This opens the dedicated visible browser profile and waits for any Upwork security verification or
two-factor authentication. Validation fails if no job tile renders to confirm the session. For
accounts connected through Google or Apple, complete the provider login in this browser window. It
is a manual integration check and is not part of the automated test suite or CI.

The CLI also supports these overrides for one run:

* `--database PATH` changes the SQLite database location.
* `--browser-path PATH` selects a specific Chrome or Chromium executable.
* `--proxy-server VALUE` overrides `UPWORK_PROXY_SERVER`.
* `--verification-timeout SECONDS` changes the manual verification window.
* `--log-level LEVEL` changes console and file logging verbosity.


## Usage

Run one scrape with the recommended command:

```bash
uv run upwork-scraper
```

The legacy entrypoint is also supported:

```bash
uv run python upwork_best_matches_scraper.py
```

## Functionality
Upwork Scraper performs the following tasks:

1. Reuses an authenticated browser profile or goes to the Upwork login page and logs you in.
2. Scrapes job postings from Upwork Best Matches page.
3. Parses job details and stores them in a SQLite database.

The browser is closed as soon as the page snapshot is saved, before the jobs are parsed.

During a scrape, progress logs report each scroll step, the number of visible job links, parsing
counts, and periodic insert/update/unchanged/failure totals. The final message reports inserted,
updated, unchanged, failed, and skipped jobs after the database commit succeeds. An updated job has
a changed proposal value; an unchanged job was already stored with the same proposal value.

### Formatted descriptions (optional)

Stored descriptions are flat text. When `OPENROUTER_API_KEY` and `OPENROUTER_MODEL` are both set,
each job inserted during a run is also sent to that [OpenRouter](https://openrouter.ai) model,
which restores paragraph breaks and `-` bullets. The result is saved in the
`job_description_formatted` column; `job_description` is never changed.

* Off by default. With either variable unset, or with `--no-format`, no request is made.
* The description text of new jobs is sent to OpenRouter and the chosen model provider. Nothing
  else is sent, and existing jobs are never sent. Check your use against their terms.
* This is a paid service billed by OpenRouter per token. At most 50 jobs are formatted per run;
  the run log reports the calls made, the tokens used (prompt, completion, and reasoning where
  reported), and the time taken.
* Up to 4 requests run at a time. The log shows progress as each one completes, and a line every
  15 seconds while none does.
* Scraped jobs are saved before formatting starts, and each result as it arrives, so Ctrl+C is
  safe at that point. It leaves the remaining jobs unformatted without waiting for requests in
  progress; those requests may still be billed.
* A timeout, server error, or rate limit is retried once. After a rate limit the retry waits for
  the `Retry-After` seconds given, at most 30, or 5 seconds if none are given.
* Requests ask the model not to reason (`reasoning.effort: "none"`). If one is answered with HTTP
  400, it is sent once more without that option.
* The model's output is stored only if it contains exactly the same words as the original.
  Otherwise, or if the request fails, the column stays empty; it is not retried on later runs.
* `--check-config` shows whether formatting is enabled and which model, never the key.
* Existing databases gain the nullable column automatically on the next run. Snapshot import and
  repair never format.

### Google, Apple, and two-step login

The scraper can automatically log in with native Upwork credentials when `UPWORK_PASSWORD` is
set. If the account was created or connected through Google or Apple, leave `UPWORK_PASSWORD`
unset and complete the provider login in the visible browser. Upwork two-step verification is
also completed manually when prompted. The browser profile is persistent, so successful provider
login and verification may be reused on later runs.

## Automate execution of script with a Cron job

You can launch Upwork scraper via a bash script as a cron job. 

### Bash script

Create a `launch_upwork_scraper.sh` file and put it inside a `bin` folder in the project directory.

```commandline
#!/bin/bash
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
parent="$(dirname "$DIR")"

# Run one scrape
cd "$parent"
nohup uv run upwork-scraper > /dev/null 2>&1 &
```
^ Edit the paths according to your virtual environment location.

Make the bash script executable:
```commandline
chmod +x bin/launch_upwork_scraper.sh
```

### Crontab

Edit your crontab to schedule the execution of the bash script. 

In the following example the scraper will be launched every 6 hours. So it should be run at minute 0 past every 6th hour. This means that the script will be run at 12:00 AM, 6:00 AM, 12:00 PM, and 6:00 PM every day

```commandline
0 */6 * * * /path/to/your/UpworkScraper/bin/launch_upwork_scraper.sh
```

You might have to add the following variables inside your crontab in order to launch the Chromedriver. See [here](https://stackoverflow.com/questions/50117377/selenium-with-chromedriver-doesnt-start-via-cron) for more info.
```commandline
SHELL=/bin/bash
PATH=/usr/local/bin:/usr/bin
DISPLAY=:0   
```

The values above are just examples. You need to replace them by finding your own values by issuing:
```
echo $SHELL
echo $PATH
env | grep "DISPLAY"
```

## Contributing
Contributions are welcome! If you encounter any issues or have suggestions for improvements, please open an issue or submit a pull request.


## Copyright and licenses
Copyright © 2026 roperi. 

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.
