# Configuration

## Settings

Set these in `.env` or as environment variables.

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

## Command-line options

These apply to one run:

* `--database PATH` changes the SQLite database location.
* `--browser-path PATH` selects a specific Chrome or Chromium executable.
* `--proxy-server VALUE` overrides `UPWORK_PROXY_SERVER`.
* `--verification-timeout SECONDS` changes the manual verification window.
* `--log-level LEVEL` changes console and file logging verbosity.

## Browser profile and login sessions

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

## Formatted descriptions (optional)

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
