# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

The next release is planned as version 2.0.0 because configuration, installation, and module
import paths changed.

### Added

- Optional description formatting: with `OPENROUTER_API_KEY` and `OPENROUTER_MODEL` set, the
  description text of new jobs is sent to OpenRouter and a paragraph- and bullet-structured copy
  is saved in the new `job_description_formatted` column, validated to contain the same words as
  the original. Off by default; `--no-format` skips it for a run; existing databases are upgraded automatically (#28).
- Description formatting runs up to 4 requests in parallel, logs progress while it runs, and can be
  interrupted with Ctrl+C without losing scraped jobs or completed results. It waits longer before
  retrying a rate-limited request, asks the model not to reason (falling back if that is rejected
  with HTTP 400), and logs prompt, completion, and reasoning token counts and elapsed time (#34).
- `.gitignore` entries for SQLite journal, WAL, and shared-memory files (#34).
- Feed snapshots saved to `log/snapshots/` before parsing, and `--from-snapshot` to import one
  into the database without scraping.
- `--repair-from-snapshot` to fill empty `job_tags` and `job_proposals` of stored jobs from saved
  snapshots; it never overwrites a non-empty value and never adds jobs.
- Per-run counts of posts without skills or a proposal bucket, with a warning when most lack them.
- Log lines for Upwork background responses with status 401, 403, or 429, limited to the status,
  scheme, host, path, and Cloudflare headers (#32).
- Response log lines show the response's own time and the run step, and refused background
  responses over the line cap are summarised by status and address (#35).
- Real-time scrape progress and inserted/updated/failed/skipped job summaries.
- Scrape summaries now distinguish changed jobs from unchanged existing jobs.
- Manual login support for Google-, Apple-, and two-step verification flows when
  `UPWORK_PASSWORD` is not configured.
- Environment-based credential and runtime configuration.
- Persistent browser profile and optional proxy support.
- Explicit live login validation command.
- Makefile targets for installation, validation, testing, and maintenance.
- Automated tests, type checking, formatting, and pre-commit secret scanning.

### Changed

- The README explains how to check the scraper's browser profile by hand after an intermittent block.
- Skills and proposal buckets are now parsed in both Best Matches tile layouts, and the bare
  `Proposals:` label is no longer stored as a value (#24).

- Authentication now reuses an already-authenticated persistent browser profile.
- The browser closes as soon as the feed snapshot is saved, and scraped jobs are committed before
  description formatting starts (#34).
- Reorganized database and parsing modules under `upwork_scraper`.
- CI now uses the Makefile quality gate.
- SQLite is the only supported persistence format.
- `UPWORK_FIRST_NAME` is required for reliable job-results parsing.

### Fixed

- Scrape progress lines are no longer skipped when the job at a reporting step is unchanged.
- The block message now claims the request never reached Upwork only when every recorded Upwork page
  response was a 403. After a 2xx or 3xx it reports a later refusal, and otherwise it says that this
  is not known. No further navigation follows a refusal, including from a redirect to login, and a
  block that appears after scrolling is reported as one (#32).
- Authentication is reported as ready only once a job tile renders. Otherwise a scrape warns and
  continues, and `--validate-login` fails (#32).
- Login follows Upwork's redesigned two-step form and waits for the Cloudflare Turnstile check
  before submitting each step, instead of timing out while the old `#login_username` form was
  replaced.

### Removed

- Legacy `settings/config.py`.
- `requirements.txt`.
- Obsolete CSV output artifacts and undocumented CSV behavior.
