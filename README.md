# Skyscanner Scraper — Flight Itineraries, Prices and Airlines in Python

![release](https://img.shields.io/github/v/release/2scraper/skyscanner-scraper?sort=semver)
![tests](https://github.com/2scraper/skyscanner-scraper/actions/workflows/tests.yml/badge.svg)
![canary](https://github.com/2scraper/skyscanner-scraper/actions/workflows/canary.yml/badge.svg)
![python](https://img.shields.io/badge/python-3.9%2B-blue)
![licence](https://img.shields.io/badge/licence-MIT-green)
![engines](https://img.shields.io/badge/engines-Playwright%20%7C%20Selenium%20%7C%20Puppeteer-informational)
![local-first](https://img.shields.io/badge/local--first-yes-success)

**Skyscanner scraper** — an open-source (MIT) Python tool that reads skyscanner.com flight searches and writes itineraries with price, airline, departure and arrival times, duration and stops to JSON or CSV. Measured 2026-12-17, the 2Captcha Scraping Browser API (`--cdp-endpoint`) with a **GB** exit returned real search results in about half the runs (5 of 11), most often only the first 10 itineraries — while US exits, local Chromium with or without a residential proxy, and `--fingerprint` were challenged by PerimeterX. Your own local Chrome with a person clearing the challenge once (`--wait-for-human`) worked on 2026-09-29. Use it to build a fare dataset for a route and dates, or compare two runs with `diff_runs.py` to see price changes per itinerary.

skyscanner.com flight-search scraper: origin/destination/dates in, a flat
list of itineraries out. Three engines (Playwright primary, Selenium and
Puppeteer/pyppeteer for parity), JSON or CSV output, an open, documented
`Product` schema. Part of the [2scraper](https://github.com/2scraper)
family — the same output contract and exit codes as its sibling
scrapers.

## Read this before trusting a run

What is measured. The dated investigation (2026-09-17 → 2026-09-29) is in
`CHANGELOG.md`. **Re-checked 2026-12-17: the Scraping Browser API with a GB
exit returned results; every other automated route was challenged** — see
[Requirements and access](#requirements-and-access) and
[Verification](#verification).

- **Where the data comes from.** A search page's initial HTML carries no
  flights. The page fetches them from the `web-unified-search` XHR and
  re-polls it while its `context.status` is `incomplete`. All three
  engines capture that XHR and parse it first (`price_source:
  search_api`). The parser was built against a real response captured by
  hand in Chrome (LHR→JFK, 373 itineraries; a trimmed copy is in
  `fixtures/`). The `__NEXT_DATA__` and DOM paths are unverified fallbacks
  (`# TODO: verify live` in `flight_parser.py`).
- **What worked live on 2026-09-29** (not re-measured since). Playwright over your own local Chrome
  (`--cdp-endpoint http://127.0.0.1:9222`) with `--wait-for-human`. A
  person held PerimeterX's "Press & Hold" once (~10 s); runs in that same
  Chrome profile over the next ~2.5 hours were not challenged and returned
  the full result set: 385–389 itineraries for LHR→JFK in ~10 s, and 1690
  across three routes through `batch_scraper.py`. That is one session;
  how long a cleared session stays unchallenged is not measured beyond it.
  pyppeteer and Selenium are verified on a local stand, not live.
- **What has not worked live.** Every fully automated attempt so far was
  challenged by PerimeterX: local Chromium (plain, and with
  `--fingerprint`); the Scraping Browser API over `--cdp-endpoint`
  (`Captcha.setAutoSolve` on, fresh sessions via `--cdp-block-retries`);
  `--cookies-file` replaying a human-cleared session into another browser.
  Re-measured 2026-11-05 from a GitHub runner (the canary below): local
  Chromium through a US residential proxy, and the Scraping Browser API
  with a US exit (three fresh sessions), were both served the PerimeterX
  challenge page and exited 3.
  `--scraper-api` returned pages without flights, because it cannot see the
  XHR. Re-measured 2026-12-17 from a home address: local Chromium (all three
  engines, plain, `--stealth`, through a GB residential proxy) and US
  Scraping Browser profiles (0/7) were challenged or refused.
- **What worked automated on 2026-12-17: the Scraping Browser API with a GB
  exit.** Two GB profiles, one session per run, 11 runs: 4 got the first
  search-API answer (10 itineraries, `partial`, exit 6 — PerimeterX stepped
  in before the next poll), 1 got the whole search (`complete`, 440
  itineraries offered for LHR→JFK), 6 were refused. The Docker image and a
  `batch_scraper.py` route also got a `complete` search.
  So: a GB profile, `--cdp-block-retries`, and expect partial runs.
  `browser_profiles.py` creates one and writes its endpoint into `.env` (see
  [Usage](#usage)).
- **What a captcha solver can and cannot do here — the narrow version.**
  Skyscanner's challenge page (captured 2026-09-17, -22 and -29) carries
  PerimeterX's own "Press & Hold" and no third-party widget: no reCAPTCHA,
  Turnstile or hCaptcha sitekey, so there is nothing for a token-based
  task on that page. 2Captcha's PerimeterX page
  (`2captcha.com/p/perimeterx-solver`, read 2026-09-29) says that solver
  "is currently unavailable or under development" and offers custom
  solutions for large volumes. **This repo does not implement a PerimeterX
  solve** — a TODO if one becomes available, not a property of the site.
- **The rest is tested offline**: exit codes, the output contract, dedupe,
  credential redaction, CLI validation, the XHR capture, `--wait-for-human`
  and re-opening the search after a challenge (all three engines, on a
  local stand). `smoke_test.py` uses the real fixture where it exists and
  says so where a fixture is synthetic.

## Local-first

This does **not** require 2Captcha's paid Scraping
Browser API to run. The default is an ordinary local headless Chromium,
no proxy, no key, no account. `--proxy` / `--cdp-endpoint` / `--fingerprint`
are opt-in power options for volume, a specific exit country, or a
consistent device identity. On this site, measured 2026-12-17, only
`--cdp-endpoint` with a GB exit got past PerimeterX, and not on every run;
your own local Chrome plus a person clearing the challenge once worked on
2026-09-29 (see above).

## Requirements and access

| | |
|---|---|
| Runtime | Python 3.9+ (CI runs 3.9 and 3.12); Playwright is the primary engine, Selenium or pyppeteer as alternatives, one per virtualenv |
| Coverage | skyscanner.com and skyscanner.net (`--market`) flight searches by origin, destination and dates, one-way or round trip: one row per itinerary with price, airline, times, duration and stops, read from the site's own search XHR. See [Output contract](#output-contract) |
| Required for the documented scenario | **The 2Captcha Scraping Browser API with a GB exit** (`SKYSCANNER_CDP_ENDPOINT`, created with `browser_profiles.py`), measured 2026-12-17: 5 of 11 runs got itineraries, usually the first 10 (`partial`), once the whole search. With no 2Captcha account: your own local Chrome with the challenge cleared once by hand (`--wait-for-human`), last measured 2026-09-29 |
| Optional: 2Captcha Scraping Browser API | `--cdp-endpoint`. 2026-12-17: GB profiles got results (see above), US profiles 0/7 (search API HTTP 403 or the challenge page). Before that, every run from 2026-09-20 to 2026-12-14 (US exits) was challenged or refused |
| Optional: residential proxies | `--proxy` / `SKYSCANNER_PROXY`. A 2Captcha residential exit was served a challenge page on every weekly canary from 2026-10-16 to 2026-12-07 |
| Optional: Scraper API | `--scraper-api` gets HTML only, which carries no flights (2026-09, 2026-12-23): exit 5 |
| Optional: captcha solving, fingerprint | This repository does not implement a solve for the challenge this site serves, so no solve is bought. `--fingerprint` was challenged too (2026-09) |
| Measured | 2026-12-17 at `10759fa`: every route above from a home address in Europe, plus Docker; earlier: 2026-12-13/14 (Scraping Browser, US), 2026-12-11 (free run), weekly canary; the hand-cleared runs are from 2026-09-29. See [Verification](#verification) |

## Install

Pick one engine (installing more than one into the same environment is not
supported — see "Engines" below):

```bash
pip install -r requirements-playwright.txt && playwright install chromium   # primary
pip install -r requirements-selenium.txt                                    # needs a matching chromedriver
pip install -r requirements-puppeteer.txt                                   # pyppeteer — see its own warning below
```

Copy `.env.example` to `.env` **next to the scripts** (it is read from there,
whatever directory you run from) — leave it blank for a normal first run
(see "Local-first" above) and fill in what you use later. An exported
variable still wins over `.env`, and an explicit `--origin/--destination/
--depart-date` wins over a saved `SKYSCANNER_URL`. `python3 env_config.py`
shows what was picked up without ever printing a secret.

## Usage

Dates are `YYYY-MM-DD`; use a future date. The CLI does not check that the
date is in the future, so a past date goes to the site as typed.

```bash
# a one-way search
python3 playwright_scraper.py --origin LHR --destination JFK --depart-date 2027-03-15 \
  --format json --out sky_results.json

# round-trip, with filters
python3 playwright_scraper.py --origin LHR --destination JFK \
  --depart-date 2027-03-15 --return-date 2027-03-22 \
  --adults 2 --currency EUR --cabin-class business --stops direct --sort cheapest

# the same search on skyscanner.net (default: skyscanner.com)
python3 playwright_scraper.py --market net --origin LHR --destination JFK --depart-date 2027-03-15 --currency GBP

# a full search URL directly, from any Skyscanner country site
python3 playwright_scraper.py --url "https://www.skyscanner.net/transport/flights/lhr/jfk/270315/?adults=2&currency=GBP"

# with 2Captcha's Scraping Browser API (opt-in — see "Local-first" above):
# once, get a GB profile's endpoint into .env (TWOCAPTCHA_KEY must be set there)
python3 browser_profiles.py accounts                                   # your Browser API account ids
python3 browser_profiles.py new-profile --account-id ID --country gb   # prints the profile id
python3 browser_profiles.py use --account-id ID --profile-id PID --write-env
# then the same command as above picks SKYSCANNER_CDP_ENDPOINT up from .env
python3 playwright_scraper.py --origin LHR --destination JFK --depart-date 2027-03-15 \
  --cdp-block-retries 4 --out sky_results.json
```

The endpoint is the Browser API **account's** login and password with the
profile id (`ws://{login}-country-gb-pid-{profileId}:{password}@cb.2captcha.com:9222`),
not your API key; `browser_profiles.py` takes the finished string from the
API rather than assembling it. A profile serves one connection at a time and
stays locked for about a minute after a run. Use GB: on 2026-12-17 US
profiles were refused every time.

Every run ends with one line saying how it ended, e.g.
`Result: exit 3 — status blocked, stop_reason blocked; nothing written …`.
Input is checked first: a date that is not `YYYY-MM-DD`, a return before
the departure, an origin/destination that is not a 3-letter code, or a
`--url` that is not a Skyscanner search for given days exits `2`. A
departure in the past only warns: the site shows the page but never searches it (exit 5,
`search_api_not_received`).

### skyscanner.net and other country sites

`--market net` searches skyscanner.net; in a batch, use `--market` or a
`market` column per route. With `--url`, the URL decides the search: route,
dates, adults, cabin, stops and sort are read from it into the rows, and a
flag that says otherwise is ignored with a warning. Rows name their site in
`source` (`skyscanner.net`), and their `sku` ends in the site's suffix
(`-net`), because each site has its own price for the same flight;
`diff_runs.py` does not compare two sites. skyscanner.com rows keep the
`sku` they had.

Access is the same as for skyscanner.com: PerimeterX refuses a plain
browser. Measured 2026-12-23 over the Scraping Browser API with a GB exit:
16 searches on skyscanner.net, 10 returned flights: one `complete` (30 of 432
taken) and nine `partial` (4 to 10 rows); 6 were refused. On skyscanner.com
the same day 4 of 4 returned flights, two of them `complete`. Most runs had
`--cdp-block-retries` on; a refused first session often passed on a retry.
Other country sites have not been measured.

### Docker

```bash
docker build -t skyscanner-scraper .      # runs the offline suite during the build
docker run --rm --env-file .env -v "$PWD/out:/out" skyscanner-scraper \
  --origin LHR --destination JFK --depart-date 2027-03-15 --out /out/sky.json
```

The image is the Playwright engine (`ENTRYPOINT playwright_scraper.py`),
headless, so over `.env`'s `SKYSCANNER_CDP_ENDPOINT` it is the Scraping
Browser route; `--wait-for-human` needs a window and does not apply.
Measured 2026-12-17 with a GB profile: `complete`, exit 0.

### Many searches at once: `batch_scraper.py`

```bash
python3 batch_scraper.py --routes-file routes.example.csv --out skyscanner_batch.json
```

Per route: **1)** your local Chrome on `--local-cdp` (default
`http://127.0.0.1:9222`, started automatically with the persistent
profile `~/.chrome-skyscanner` if nothing listens there), with
`--wait-for-human 180`, so a person clears PerimeterX once and later
routes reuse that session; **2)** if that ends blocked / remote-API error /
crashed, or local Chrome is unavailable, the same search through 2Captcha
as configured in `.env` (Scraping Browser, fresh sessions via
`--cdp-block-retries`). An empty search (exit 4) is not retried.

Output goes through the same `finish_run()` as a single run: one merged file
(deduped by sku) plus `<out>.meta.json`, whose `failed_pages` are the failed
route numbers and whose `per_route` lists each route's exit code, path and
attempts. A route with a genuinely empty search is not a failure. Exit `0`
all routes ok (or empty), `6` some failed, `3` none produced a row and one
was blocked; a batch with no rows writes nothing unless `--allow-empty`.

Verified live 2026-09-29: 3/3 routes, 1690 itineraries via local Chrome with
no challenge (LHR-JFK 385, LHR-BCN round trip 1000+, LON-PAR 305). On
2026-12-17, with `--no-launch-chrome` and a GB Scraping Browser profile in
`.env`, the fallback got LHR-JFK `complete` (440) and 10 each for the other
two routes (partial): 460 rows, exit 6. Round trips: rows
carry the outbound leg's times only.

### When PerimeterX challenges you: `--wait-for-human`

No engine solves PerimeterX's "Press & Hold" (2Captcha has no solver for it
either). The one path that reliably gets real results today is a person
completing the challenge once, with the scraper carrying on in that same
session:

```bash
# a visible local browser (forced --headful); hold the button when asked
python3 playwright_scraper.py --origin LHR --destination JFK --depart-date 2027-03-15 \
  --wait-for-human 120

# or your everyday Chrome, started with a debugging port — best odds, since
# it is your real fingerprint, IP and cookies
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --remote-debugging-port=9222 --user-data-dir="$HOME/.chrome-skyscanner"
python3 playwright_scraper.py --origin LHR --destination JFK --depart-date 2027-03-15 \
  --cdp-endpoint http://127.0.0.1:9222 --wait-for-human 120
```

On a challenge — right after opening the search, or mid-run (PerimeterX
has stepped in after the first results poll) — the scraper prints what to
do, re-checks every 2s, and once the challenge is gone re-opens the search
if needed and collects results (including the `web-unified-search` XHR).
The flag's seconds are ONE budget for the whole run. If it is still there after the timeout the run exits `3` (blocked).
With a remote `--cdp-endpoint` (the Scraping Browser) nobody can see the
window, so the flag only warns.

`selenium_scraper.py` and `puppeteer_scraper.py` accept the identical flag
set and produce the identical output contract — see "Engines" for the two
places they genuinely can't behave the same as Playwright.

### Flags

`--url --market --origin --destination --depart-date --return-date --adults
--currency --cabin-class --stops --sort --max-results --max-scrolls
--stall-rounds --scroll-delay --format --out --retries --retry-delay
--proxy --proxy-file --proxy-shuffle --proxy-block-retries
--twocaptcha-key --captcha-api --solve-captcha --min-score --cdp-endpoint
--cdp-block-retries --cookies-file --fingerprint --fp-tags --fp-country
--stealth --scraper-api --scraper-api-timeout --scraper-api-url
--allow-empty --dump-html --headless/--headful --wait-for-human
--load-media --block-media`

`--cdp-block-retries`, `--cookies-file`, `--stealth`, and `--scraper-api`
are the four non-honest-messaging mitigations for the confirmed
PerimeterX gap (see "Read this before trusting a run" above) — each is a
no-op until, respectively, `--cdp-endpoint`/a block actually happens, a
cookies file is passed, the flag is set, or the flag is set. Present on
all three engines for flag parity, but `--cdp-block-
retries` is genuinely weaker on Selenium — see "Engines" below.
`--scraper-api` is the odd one out structurally: every other flag above
still launches a local/`--cdp-endpoint` browser this process drives
itself; `--scraper-api` instead sends the fetch entirely to 2Captcha's
own infrastructure and ignores `--proxy`/`--cdp-endpoint`/`--fingerprint`/
`--cookies-file`/`--max-scrolls`/`--stall-rounds`/`--scroll-delay`
(logged as a warning, not silently dropped).

Identical across all three engines — a smoke_test.py check asserts the
three parsers' flag sets never drift apart. `--fingerprint`/`--fp-tags`/
`--fp-country` apply to Selenium and Puppeteer too: each engine sets whatever user agent
the 2Captcha Fingerprint API returns via its own driver's real primitive
(Playwright's `new_context(user_agent=...)`, pyppeteer's
`page.setUserAgent()`, Chrome's own `--user-agent=` switch under
Selenium) — see "What this repo deliberately does NOT apply from a
fingerprint" below. `--captcha-api` overrides the 2Captcha REST base URL
(testing only — this is how the fingerprint/min-score wiring above was
actually verified live, against a local mock, not just unit-tested).
`--min-score` is 2Captcha's own `minScore` field on a `RecaptchaV3Task`
request (0.3 default).

### Family flags that don't apply here — and why

The family's flag contract (`--pages --category --concurrency
--proxy-rotate`) has four entries with no equivalent in this repo, each
for a structural reason specific to a single, scroll-based search page
rather than a multi-page listing:

- **`--pages` / `--category`**: skyscanner.com exposes one continuously-
  scrolled results page per search, not `?page=N` listings, and flights
  have no marketplace-style category — `--max-scrolls`/`--stall-rounds`
  and `--origin`/`--destination`/etc. are this repo's actual equivalents
  (see "Pagination" below; already noted in the 1.0.0 CHANGELOG entry).
- **`--concurrency`**: the family's worker-owns-one-exit model
  parallelizes fetching *independently-addressable pages of the same
  search* — page 2 doesn't need page 1's DOM. A scroll-based page has no
  such unit: there is exactly one page and one DOM, and every scroll
  round depends on the DOM state the previous round left behind, so
  "two workers scrolling the same search" isn't a lighter version of
  concurrency, it's a race on the one thing the run needs to stay
  consistent. `proxy_pool.ProxyPool.worker_view()` — the primitive
  `--concurrency` would dispatch onto — is still ported verbatim (per the
  family's "copy the core, verbatim" rule) and stays tested (see
  `smoke_test.py`), for if a future feature (e.g. running several
  origin/destination/date combinations as a batch, each its own
  independent search) introduces an actual parallelizable unit. Adding a
  `--concurrency` flag that fans out over nothing real would be the same
  "policy nothing reads" defect class as an unused constant — worse,
  since it would *look* like it does something.
- **`--proxy-rotate`**: same root cause — "a fresh proxy for every page"
  presumes there's a next page to rotate before. Rotating mid-scroll would
  mean tearing down the browser context holding every itinerary scrolled
  into view so far, which is strictly worse than not rotating: it throws
  away already-collected results to switch an exit that was working fine.
- **`--delay`**: the family's pause between page fetches. Here there is one
  page per search; the equivalents are `--scroll-delay` (between scroll
  rounds) and `batch_scraper.py --route-delay` (between searches).
- **`--locale`**: not added, because nothing measured says it would work.
  The market is picked by the site's own geo-redirect (measured 2026-09-29:
  `skyscanner.com` → `ru.skyscanner.com` → `skyscanner.net` for one exit),
  and `--currency` only sets the query parameter; the row's `currency` is
  whatever the data states. Whether a browser locale changes the market is
  untested — a TODO, not a decision.

### What this repo deliberately does NOT apply from a fingerprint

`fingerprint_client.py` only ever extracts and applies the user agent from
a 2Captcha Fingerprint API profile — never a locale or timezone. An older
sibling repo in this family shipped a *fabricated* locale
(`f"en-{country}"`, never anything the API actually returned) and never
applied the API's documented timezone field at all, and both went
unnoticed for months because nothing exercises a credentialed code path in
an offline suite. This session could not get a confirmed field name for
either from 2Captcha's own public reference for this endpoint (it 404s),
so — rather than repeat that exact mistake with a newly-invented key —
this repo omits both until a real API response (or 2Captcha support)
confirms the field name. Omitting a signal honestly beats guessing it.

### Why there's no `page_flow.py` here

The family adds a shared `page_flow.py`/`STATE_POLICY` module once a site
answers a request in more than two ways that each want a different
retry/solve/blocked decision. In the live captures described above
(2026-09-29) skyscanner.com answered two ways: the search page with its
`web-unified-search` XHR, or PerimeterX's "Press & Hold" challenge. Two
answers do not need a shared policy table, so each engine decides inline.
Revisit this if a capture ever turns up a third distinct response shape
(e.g. a locale-specific "no such route" page, or a throttle distinct from
a challenge) that should be retried differently than a plain block.

Credentials belong in `.env` / `SKYSCANNER_PROXY` / `TWOCAPTCHA_KEY` —
never as literal `--proxy`/`--twocaptcha-key` text on a shared or logged
command line if you can avoid it.

## Output contract

`Product` (`output_writer.py`) — family-common columns first, flight-
specific columns after:

```
sku, source, category, title, brand, price, currency, price_source, product_url,
image_url, scraped_at,
origin, destination, depart_date, return_date, adults, cabin_class, stops,
departure_time, arrival_time, duration, sort,
return_departure_time, return_arrival_time, return_duration, return_stops,
return_airline
```

skyscanner.com has no persistent SKU the way a marketplace does — `sku`
here is a deterministic fingerprint of the itinerary (route, dates,
airline, times, cabin class — everything except price), so the same
itinerary scraped on two different days gets the same `sku` and
`diff_runs.py` reports a real price change instead of one result
disappearing and an unrelated one appearing (segment flight numbers are
part of it, so codeshares do not collide). `brand` is the first leg's
marketing airline. `category` is always `"flights"`. `currency` is the one
the data states (the deeplink's market currency) or `null` — never the
requested `--currency`. `price_source` is `search_api` (the XHR),
`embedded_json` or `dom`, whichever path produced the row. `sample_output.json`
/ `.csv` are cut from the real capture in `fixtures/` (3 itineraries,
LHR→JFK, 2026-09-29) by the same parser and writer a run uses.

**Exit codes**: `0` complete · `1` crash · `2` bad usage · `3` blocked ·
`4` zero itineraries (and nothing was written) · `5` the content was never
obtained (remote API error, navigation failure, dead proxy, or a proxy that
refused the credential or the balance before the run began: `stop_reason:
proxy_auth_failed` / `proxy_balance_exhausted`), or the search
API stated itineraries and the parser read none of them (`status` and
`stop_reason: parser_found_nothing` — a parser problem, not an empty
route), or the proxy budget was spent before any itinerary
(`stop_reason: proxy_budget_exceeded`), or a browser run got no answer
from the search API at all (`stop_reason: search_api_not_received` — the
page was still "Searching for flights"; an answered search with no
itineraries is still `4`) · `6` partial (including a run
`--proxy-budget-mb` stopped after collecting itineraries).
Every completed/partial run writes a `<out>.meta.json` sidecar with
`status`, `stop_reason`, `pages_completed` (scroll rounds, here),
`failed_pages`, `price_confirmed_pct`, and the site's own arithmetic:
`results_source`, `search_api_status`, `itineraries_available`,
`capped_by_max_results`. So `complete` with `stop_reason: max_results`
means "we took 30 of the 389 the site offered"; a run that stopped while
the search API still said `incomplete` is `partial` (`stop_reason:
search_incomplete`). A failed/empty/blocked/never-obtained run writes no
sidecar and no output at all, so it can never overwrite a previous good
run (`--allow-empty` opts out of the "don't write an empty result" half of
that guard only). The one exception is a run the proxy pre-check stopped
(see "Proxy traffic savers"): it writes `<out>.latest_attempt.meta.json`, a
separate file, and leaves `<out>.meta.json` and the output alone. A run
through a local proxy always writes that file too, with its proxy traffic,
rows or not.

Output files and the sidecar are written to a temporary file in the same
directory and renamed into place, so a crash or a full disk mid-write
leaves the previous file intact rather than truncated. A new file gets
the mode your umask gives; an existing file keeps its mode. In CSV only,
a text cell beginning with `=`, `+`, `-`, `@`, a tab or a line break gets
a leading `'` so a spreadsheet does not run it as a formula; numbers are
never touched, the JSON keeps the site's exact text, and the sidecar's
`csv_cells_escaped` says how many cells were changed.

## Pagination

skyscanner.com lazy-loads results on scroll rather than exposing numbered
pages, so every engine here
scrolls and re-parses the accumulated page, deduping by `sku`, until
`--max-results` is reached or `--stall-rounds` consecutive scrolls add
nothing new (capped by `--max-scrolls` either way).

## Engines

Playwright is primary; Selenium and pyppeteer are parity copies — all
three agree on exit codes and the `Product` schema via the shared
`output_writer.finish_run()`. Real, stated limits (properties of the
drivers, not the site):

- **Selenium cannot use an authenticated remote CDP endpoint.**
  chromedriver's `debuggerAddress` takes a bare `host:port`; the Scraping
  Browser API's `ws://login:pass@host:port` shape needs an authenticated
  WebSocket upgrade, which only Playwright's `connect_over_cdp` and
  pyppeteer's `connect` support. `selenium_scraper.py` refuses a typed
  credentialed `--cdp-endpoint` (exit 2); one that comes from `.env` /
  `SKYSCANNER_CDP_ENDPOINT` is set aside with a notice and the run uses a
  local Chrome.
- **Selenium's `--proxy-server` cannot authenticate at all.** A `--proxy`
  with credentials has them stripped before reaching Chrome, with a loud
  warning. That works only with a proxy that also allows this machine's IP;
  a gateway that wants the login answers HTTP 407, which the run reports as
  `proxy_auth_failed` (exit 5), not as a site block. 2Captcha proxies want
  the login — use Playwright or pyppeteer with them.
- **Selenium's `--cdp-block-retries` is weaker than Playwright's/
  Puppeteer's.** On those two engines, a retry over `--cdp-endpoint`
  reconnects for a genuinely fresh Scraping Browser session (a new exit
  identity) — the actual PerimeterX mitigation (see "Read this before
  trusting a run"). Selenium's `debugger_address` instead re-attaches to
  the SAME already-running remote browser, so retrying there is just
  another attempt at the scrape, not a fresh identity. Moot in the
  typical case anyway, since a CREDENTIALED `--cdp-endpoint` (the real
  Scraping Browser API shape) is refused outright on Selenium before any
  of this runs (see the point above).
- **pyppeteer is effectively unmaintained** (its own README points at
  Playwright) — shipped for parity, not as a recommendation. Its own
  Chromium download is an x86_64 build: on Apple Silicon it does not start,
  and the run exits 5 saying so. Point `PYPPETEER_EXECUTABLE_PATH` at a
  browser that runs there — Playwright's Chromium
  (`python3 -c "from playwright.sync_api import sync_playwright as s; p = s().start(); print(p.chromium.executable_path); p.stop()"`)
  or Google Chrome. Measured 2026-12-17 on Python 3.9 and 3.14.
- Install **exactly one** engine per environment — Playwright and
  pyppeteer declare mutually unsatisfiable `pyee` pins, and pyppeteer
  collides with Selenium's `urllib3` pin. Use a venv per engine, same as
  `.github/workflows/tests.yml`'s `engine-smoke` job.

## Proxy traffic savers

A proxy is billed by traffic. A run through `--proxy` / `--proxy-file` /
`SKYSCANNER_PROXY` (not `--cdp-endpoint`, not `--scraper-api`) does this:

- **One pre-check before any browser starts**, in all three engines (and so
  in every `batch_scraper.py` route that falls back to the proxy): a CONNECT
  through the proxy to the target host and `HEAD /robots.txt` inside the
  tunnel. Chromium reports a proxy's HTTP 407 as a navigation timeout, so a
  wrong or exhausted credential used to spend every retry and rotation
  before ending as a navigation failure. Now a **407** (the gateway refused
  the credential, or the traffic balance is exhausted) or a **402** (proxy
  traffic/balance exhausted) ends the run in seconds with **exit 5** and
  `<out>.latest_attempt.meta.json` saying `status: failed`, `stop_reason:
  proxy_auth_failed` (or `proxy_balance_exhausted`). The message names
  `SKYSCANNER_PROXY` and never prints the login or password. A proxy that
  does not answer at all keeps the existing behaviour: the browser makes its
  own attempt and the dead-proxy rotation below applies.
- **Media blocking is opt-in here: `--block-media`.** It aborts image,
  video/audio and font requests (Playwright by resource type, pyppeteer
  through CDP's Fetch domain, Selenium by file extension with CDP
  `Network.setBlockedURLs`). The flight data comes from the search-API XHR,
  not from any of those. It is **not** the default on this site because
  skyscanner.com is behind PerimeterX, whose sensor runs in the page, and
  the effect of a browser that never fetches images and fonts on the
  challenge rate is not measured: on 2026-10-20 a free run from a
  datacentre address was challenged with media loaded and with it blocked,
  so there was no served search to compare. `--load-media` (or
  `SKYSCANNER_LOAD_MEDIA=1`) keeps media on. Neither does anything with
  `--cdp-endpoint`.
- **Every run is metered and capped.** `--proxy-budget-mb` (default **10**,
  `0` = no cap, also `SKYSCANNER_PROXY_BUDGET_MB`). Once more than that has
  gone through the proxy, further requests are refused, the engine does not
  navigate, retry or scroll again, keeps the itineraries it has and exits
  **6** (or **5** with none), `stop_reason: proxy_budget_exceeded`. It never
  carries on past the cap, and a dead-proxy rotation does not start a fresh
  budget. The sidecars (`<out>.meta.json`, and
  `<out>.latest_attempt.meta.json`, which every metered run writes) carry
  `proxy_bytes`, `proxy_budget_bytes` (`null` with no cap) and
  `proxy_budget_exceeded`, and the log ends with
  `Proxy traffic: X.X MB of Y MB budget`. `batch_scraper.py` takes the same
  flag as ONE budget for the whole batch: each route's run is handed what is
  left, and once it is spent the remaining routes are not run.

How the bytes are counted, per engine: Playwright (async API) sums
`request.sizes()` (request headers + body, response headers + body) of
every finished or failed request; pyppeteer reads CDP
`Network.loadingFinished.encodedDataLength` (bytes received, headers
included) plus each request's line, headers and body from
`Network.requestWillBeSent`; Selenium reads the same CDP events from
chromedriver's performance log (which it already reads for the search-API
XHR) after the navigation and every scroll round. Only `http(s)` requests and responses that came over the network are counted: Chrome's own `chrome://`, `data:` and `blob:` loads, cache hits and Chrome's error page count nothing. Over budget, Playwright
aborts new requests in a route and pyppeteer/Selenium block every URL over
CDP. The figure is an **estimate of the payload through the tunnel**: TLS,
the CONNECT exchange and connections the browser opens for itself are not
visible to any engine and add a few percent; the pre-check (under 1 KB) is
not counted. Measured 2026-10-21 against a local stub proxy that counted
every byte it carried (a 60 kB page, a 30 kB stylesheet, a 90 kB script):
Playwright within 0.2%, pyppeteer 0.6%, Selenium 0.7%. A megabyte here is
10^6 bytes. Nothing is metered without a proxy, over `--cdp-endpoint` or
with `--scraper-api`.

## Known limitations

- **A dead proxy rotates, it is not retried.** All three engines recognise
  `ERR_PROXY_CONNECTION_FAILED` and friends, stop retrying that exit, and
  repeat the search with the next proxy from `--proxy-file` in a FRESH
  browser (at most one attempt per proxy). The sidecar lists the dead exits
  as `dead_proxies` (host and port only). Exit 5 only when every proxy was
  dead. Verified on a local stand (dead → working proxy), all engines.
- **Ordering and placements.** Rows keep the site's own order for `--sort`
  (for `best`, descending `score` in the XHR). In the captured responses
  (2026-09-29, 361 and 373 itineraries) there were no sponsored or promoted
  entries: `creatives` and `buckets` were empty, and `tags` only carried
  labels like `cheapest` / `shortest`. Not a promise that none ever appear.
- **`diff_runs.py` compares like with like.** It refuses runs that differ in
  route, dates, passengers, cabin or `sort`, and runs that are not
  `complete` (a GB Scraping Browser run is often `partial`), and notes when
  either run was capped by `--max-results` ("removed" may then be outside
  the slice). A refusal exits 2; `--fail-on-change` exits 1 on a price
  change. `sample_output.json` is a schema example with no sidecar, not a
  run to diff against.
- **Round trips: two legs, two sets of columns.** `departure_time` /
  `arrival_time` / `duration` / `stops` / `brand` describe the outbound leg;
  `return_departure_time` / `return_arrival_time` / `return_duration` /
  `return_stops` / `return_airline` the return leg (null on one-way). Built
  from a live LHR⇄BCN response (2026-09-29; trimmed in `fixtures/`).
- **Only the XHR path is verified.** The `__NEXT_DATA__` and DOM fallbacks
  in `flight_parser.py` are guesses marked `# TODO: verify live`.
- **Site-specific block marker: one, measured.** `flight_parser.
  BOT_CHALLENGE_MARKERS` is `("/sttc/px/captcha-v2/",)` — present on every
  captured challenge page, absent from a captured normal page.
  `px-cloud.net` was removed on 2026-09-29 because PerimeterX's background
  sensor loads it on normal pages too.
- **This repo does not implement captcha token injection**, so engines
  never pay for a solve (`allow_paid_solve=False`): a recognised widget is
  logged as `solve_not_attempted`. No reCAPTCHA/Turnstile/hCaptcha widget
  has been observed on this site to build an injector against. Over
  `--cdp-endpoint` (the Scraping Browser API), this doesn't matter —
  2Captcha's own `Captcha.setAutoSolve` CDP domain handles it entirely
  inside their infrastructure (wired up in `playwright_scraper.py` /
  `puppeteer_scraper.py`).
- **`--scraper-api` gets HTML only**, so it never sees the
  `web-unified-search` XHR; it can only fall back to the unverified
  HTML paths. The three browser engines capture the XHR.
- **The embedded-JSON extraction path is a generic heuristic, not a
  pinned query.** `_find_itinerary_lists()` walks
  `__NEXT_DATA__` looking for any list of dicts that structurally looks
  like flight results (a price-shaped key alongside a legs/segments-
  shaped one). That's a reasonable bet for a Next.js-based site, not a
  verified fact about this one.
- **No round-trip / deep-link has ever been followed past
  skyscanner.com's own domain**, deliberately — the booking partner a
  result's deep link points to is out of scope for this tool.

## Verification

| Date, commit | Check | Conditions | Result |
|---|---|---|---|
| 2026-12-17, `10759fa` | `playwright_scraper.py --origin LHR --destination JFK --depart-date 2027-03-15` over the Scraping Browser API, `--cdp-block-retries 0` | home address in Europe; two GB profiles, 11 runs | 4 runs: 10 itineraries from the first search-API answer, then the challenge — `partial`, exit 6; 1 run: `complete`, 30 of 440 (default `--max-results`), exit 0; 5 runs exit 3; 1 run exit 5 (the search API never answered) |
| 2026-12-17, `10759fa` | the same, Docker image | one GB profile | `complete`, 30 of 440, exit 0; `diff_runs.py` against the run above: 0 changes |
| 2026-12-17, `10759fa` | `batch_scraper.py --routes-file routes.example.csv --no-launch-chrome` | GB profile in `.env` | LHR-JFK `complete` 440; LHR-BCN and LON-PAR 10 each (partial); exit 6 |
| 2026-12-17, `10759fa` | the same search over two US profiles | 7 runs | search API HTTP 403 or the challenge page, exit 3 every time |
| 2026-12-17, `10759fa` | local Chromium: Playwright, Selenium, pyppeteer; plain, `--stealth`, `--fingerprint`; a 2Captcha GB residential proxy; `--scraper-api` | home address in Europe | challenge page or app shell, exit 3; `--fingerprint` got HTTP 403 from the Fingerprint API (no plan on the key) |
| 2026-12-14, this fix | the same command | the same conditions | the search API's HTTP 403 is reported: "The site refused the search call itself", exit 3 (blocked), nothing written |
| 2026-12-14, `1f58a86` | network trace of the same search | the same conditions, one session | the search page's HTML: HTTP 200, 250 KB; the `web-unified-search` POST: HTTP 403; about 7 s after navigation the page moved to the site's challenge page |
| 2026-12-13, `20ddb88` | `playwright_scraper.py --origin LHR --destination JFK --depart-date 2027-01-21 --max-results 20 --cdp-block-retries 0` through the 2Captcha Scraping Browser API | GitHub runner, `SKYSCANNER_CDP_ENDPOINT` with a US exit, one profile, one session | exit 5 "no itineraries recognised", nothing written. The snapshot was the search page's HTML taken before the page moved to the challenge; the trace above shows the search itself was refused. Read at the time as a served page — that reading was wrong |
| 2026-12-11, `8c25017` | `playwright_scraper.py --origin LHR --destination JFK --depart-date 2027-01-21` | one datacentre address, no proxy, no `.env` | a challenge page ("Are you a person", 8 KB), classified as blocked, exit 3, nothing written |
| 2026-12-11, `8c25017` | Offline suite | `python3 smoke_test.py`, Playwright environment | 151/151 passed; Selenium and pyppeteer skipped (not installed there; CI runs each in its own job) |
| 2026-12-07, `8c25017` | [Canary](https://github.com/2scraper/skyscanner-scraper/actions/workflows/canary.yml), Scraping Browser API job | GitHub runner, `SKYSCANNER_CDP_ENDPOINT` | challenge page on the first attempt; the remote browser closed mid-run on the retry; exit 5 (content not obtained) |
| 2026-12-07, `8c25017` | Canary, local Chromium job | GitHub runner, a 2Captcha residential exit in `SKYSCANNER_PROXY` | challenge page, exit 3 |
| 2026-10-16 to 2026-12-07 | Canary, every run | as above | no live run has passed. The proxy job ran live from 2026-10-16 and the Scraping Browser API job from 2026-11-05, and both failed every time; earlier failures were a missing secret. The green runs up to 2026-10-15 were skips without secrets and say nothing about the site |
| 2026-09-29, commit not recorded | Manual live runs | own local Chrome over `--cdp-endpoint http://127.0.0.1:9222`, a person cleared the challenge once (`--wait-for-human`) | 385–389 itineraries LHR→JFK; 1690 across three routes via `batch_scraper.py`. Not re-measured since |
| 2026-09-17 to 2026-09-29 | Automated attempts | local Chromium (plain and `--fingerprint`), Scraping Browser API, `--cookies-file`, `--scraper-api` | all challenged; `--scraper-api` returned pages without flights |

## Canary

`.github/workflows/canary.yml` runs one real LHR→JFK search weekly (Mondays) and
asserts exit 0, `status: complete`, a row floor (`MIN_ITINERARIES` in
`.github/canary_assert.py`) from the
search-API XHR, and 95% of rows priced and with a currency. From a GitHub
runner (a datacentre address) every measured run was challenged, so each
job needs a secret: `SKYSCANNER_PROXY` (a residential proxy) or
`SKYSCANNER_CDP_ENDPOINT` (a Scraping Browser API endpoint). Without its
secret a job FAILS with an error naming the secret — a red canary badge
here may mean "not configured", and the log says which.

The Scraping Browser job is only as good as its endpoint's exit: on
2026-12-17 GB profiles got results and US profiles did not, so point
`SKYSCANNER_CDP_ENDPOINT` at a GB profile (`browser_profiles.py`). The
2026-12-15 run (a US endpoint) was refused (HTTP 403 from the search API).

With both secrets set, both jobs reached the site and were served a
challenge page (2026-11-05: both exit 3; 2026-12-07: the proxy job exit 3,
the Scraping Browser API job exit 5 after the remote browser closed mid-run
on its retry). The badge is red because the run was **blocked**, not
because the parser broke; no live canary run has passed yet (see
[Verification](#verification)). A failing job's
error line names the exit code and, for the proxy job, the `stop_reason`
from `<out>.latest_attempt.meta.json` (`blocked`, `proxy_auth_failed`, …);
the challenge page itself is uploaded as `*_debug.html`. The job turns
green only when an automated run gets real results again.

## Development

```bash
python3 smoke_test.py     # or: pytest tests/test_smoke.py
```

Passes with **no** engine library installed at all (each engine guards its
driver import behind a module-level `try/except ImportError`).

**Testing against the live site**: see [`TESTING.md`](TESTING.md) — a
step-by-step checklist, starting with the one test that actually matters
for this repo: pointing the local-first default at a real search and
checking whether `flight_parser.py`'s guesses hold up.

## Guides

- [How to run the 2scraper scrapers: setup, proxies, exit codes and access modes](https://2captcha.com/h/how-to-run-2scraper-open-source-scrapers) — installation, `.env`, `.meta.json` for the whole family.

## Related scrapers

Same CLI conventions, same output contract (one row per item, JSON or CSV, a `.meta.json` sidecar and shared exit codes):

- [Spinny scraper](https://github.com/2scraper/spinny-scraper) — Used-car listings and car detail pages
- [Vrbo scraper](https://github.com/2scraper/vrbo-scraper) — Vacation rental prices, ratings and property details…
- [Webmotors scraper](https://github.com/2scraper/webmotors-scraper) — Car and motorcycle listings from Brazil's webmotors.com.br…
- [Zimmo scraper](https://github.com/2scraper/zimmo-scraper) — Zimmo.be sale and rent listings
- [Autotrader scraper](https://github.com/2scraper/autotrader-scraper) — US car listings with VIN, fee-inclusive price, KBB fair…
- [Avito scraper](https://github.com/2scraper/avito-scraper) — Category and search listings, item pages and seller profiles…

All scrapers: [github.com/2scraper](https://github.com/2scraper) · Need another site? [Open a request](https://github.com/2scraper/.github/issues/new?title=%5BScraper%20request%5D%20)

## License

MIT — see `LICENSE`.
