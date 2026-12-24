# Troubleshooting

## Cloudflare block pages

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

## Browser version and proxies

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
