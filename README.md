# Upwork Scraper

Keep your own searchable copy of your Upwork **Best Matches**. Each run opens your Best Matches in
a visible browser, saves the jobs to a local SQLite database and exits. A job you already have
is not added twice; its proposal count is updated when it changes.

For freelancers who are comfortable with a terminal and want to query their matches, or build
their own tools on top of them. [Get started](#quick-start).

## What you get

One row per job in a `jobs` table: title, link, description, posting date, skills, proposal count
and when it was last updated. It stays on your machine, unless you turn on
[description formatting](docs/configuration.md#formatted-descriptions-optional), which sends the
text of new jobs to an AI model through OpenRouter.

## Not for you if

- **You want it to run completely unattended.** Upwork may ask you to log in or pass a
  verification, and Cloudflare sometimes [blocks the automated browser](docs/troubleshooting.md).
- **You want to search all of Upwork.** It reads Best Matches only.
- **You want a ready-made interface or alerts.** It stores data; it does not display it or notify you.
- **You cannot accept the risk to your account.** See the disclaimer below.

## Disclaimer

This script is designed to automate the process of scraping job postings from Upwork in order to streamline the job searching experience. It aims to save time and effort for individuals who regularly check for new job opportunities on the site.

While the script is intended to be a helpful tool, users should be aware that scraping data from Upwork may potentially violate Upwork's terms of service or other legal agreements. It is important to use this script responsibly and in accordance with all applicable laws and regulations.

The author of this script disclaims any liability for the misuse or improper use of the script. Users assume all risks associated with its use, including any legal consequences that may arise from violating Upwork's terms of service.

By using this script, you agree to use it responsibly and to comply with all applicable laws and regulations. The author encourages users to review Upwork's terms of service and other legal agreements before using this script.

Use this script at your own discretion and risk.

## Quick start

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/), Google Chrome or Chromium, a
desktop session, and an Upwork account. Type these commands in a terminal.

1. Download and install:

   ```bash
   git clone https://github.com/roperi/UpworkScraper.git
   cd UpworkScraper
   uv sync --locked
   ```

2. Create your settings file:

   ```bash
   cp .env.example .env
   ```

   Open `.env` in a text editor and set:

   - `UPWORK_USERNAME`: the email you use for Upwork.
   - `UPWORK_FIRST_NAME`: your first name as shown on your Upwork profile.
   - `UPWORK_PASSWORD`: your password. Leave it empty if you log in with Google or Apple.

   Never commit `.env`.

3. Check the settings and browser. This does not contact Upwork:

   ```bash
   uv run upwork-scraper --check-config
   ```

4. Log in once. A browser window opens; complete any login or verification in it:

   ```bash
   uv run upwork-scraper --validate-login
   ```

5. Scrape:

   ```bash
   uv run upwork-scraper
   ```

   The last log line says how many jobs were inserted, updated and unchanged. The jobs are in
   `upwork_jobs.db`, which you can open with any SQLite tool.

Run step 5 again whenever you want new jobs. To run it on a schedule, see
[Scheduling runs](docs/scheduling.md).

Upgrading from the previous project layout? Read the [migration guide](MIGRATION.md) first. The
older command `uv run python upwork_best_matches_scraper.py` still works.

## More

- [Configuration and options](docs/configuration.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Scheduling runs](docs/scheduling.md)
- [Contributing](CONTRIBUTING.md) and [security](SECURITY.md)

## License

Copyright © 2026 roperi. [MIT License](LICENSE).
