# Testing with real credentials and the live site

> **Status, 2026-12-17.** The `web-unified-search` XHR parser is verified
> against real responses (hand-cleared local Chrome, 2026-09-29; the 2Captcha
> Scraping Browser API with a GB exit, 2026-12-17 — see README "Read this
> before trusting a run" and "Verification"). The `__NEXT_DATA__` and DOM
> fallbacks are still unverified guesses (`# TODO: verify live` in
> `flight_parser.py`). This file is the checklist for re-measuring all of it
> on a machine that can reach the site.

Run everything below from a normal terminal on your own machine — wherever
this repo lives for you.

## 1. Basic setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-playwright.txt
playwright install chromium
cp .env.example .env
```

Leave `.env` blank for the first run — the whole point of "local-first" is
that nothing in it is required. Fill in `TWOCAPTCHA_KEY` /
`SKYSCANNER_PROXY` / `SKYSCANNER_CDP_ENDPOINT` later, only if you want to
test those specifically.

## 2. The most important run you can do: check what the real page looks like

This is the step nothing else in this repo could do for you:

```bash
python3 playwright_scraper.py --origin LHR --destination JFK \
  --depart-date 2027-03-15 --max-results 10 \
  --format json --out /tmp/sky_test.json --dump-html
echo "exit code: $?"
cat /tmp/sky_test.json.meta.json 2>/dev/null || echo "(no sidecar — see below)"
```

Three outcomes, and what each one means:

- **`exit code: 0`, a `.meta.json` with `"status": "complete"` and a
  believable `product_count`**: either `flight_parser.py`'s embedded-JSON
  heuristic or its DOM fallback selectors happened to match the real page.
  Open `/tmp/sky_test.json` and actually look at a few rows — a plausible-
  looking `price`/`brand`/`departure_time` is what "happened to match"
  looks like; a null-filled row is what "matched the wrong shape" looks
  like even when the exit code says 0. This is the difference README's
  own honesty section can't check for you.
- **`exit code: 4` (zero products), no `.meta.json` written** (by design —
  see `output_writer.finish_run`): the search API answered with no
  itineraries. Check the route and the dates.
- **`exit code: 5`, `stop_reason: search_api_not_received` or
  `parser_found_nothing`** (the run's last line says which): the search
  never answered (a past date, or a challenge took the page first), or it
  stated itineraries the parser could not read — then open
  `sky_test_debug.html` / `*_search_api_debug.json` and compare them with
  `flight_parser.py`.
- **`exit code: 3` (blocked)**: the page carried PerimeterX's challenge
  (`flight_parser.BOT_CHALLENGE_MARKERS`: `/sttc/px/captcha-v2/`), or the
  search API itself answered HTTP 403. This is what a plain local run gets
  (measured again 2026-12-17) and is not evidence of a bug. What got past it:
  - **The Scraping Browser API with a GB exit** (step 6) — about half the
    runs on 2026-12-17, usually the first 10 itineraries (`partial`, exit 6).
    US exits were refused every time.
  - **Your own Chrome with `--wait-for-human`** (README), 2026-09-29.
  - Not enough on their own (2026-12-17): `--fingerprint`, `--stealth`, a
    residential `--proxy`, `--cookies-file` (2026-09).

Whatever you find, **updating `flight_parser.py`'s selectors/heuristics to
match what you actually saw — with a saved, scrubbed fixture under
`fixtures/` and a new `smoke_test.py` check against it — is the
single most valuable contribution this repo can receive** (see
`CONTRIBUTING.md`).

## 3. Selenium, for real

```bash
python3 -m venv .venv-selenium   # separate venv — see README "Engines"
source .venv-selenium/bin/activate
pip install -r requirements-selenium.txt
python3 selenium_scraper.py --origin LHR --destination JFK --depart-date 2027-03-15 --out /tmp/sky_selenium.json
```

## 4. Puppeteer (pyppeteer), for real

```bash
python3 -m venv .venv-puppeteer
source .venv-puppeteer/bin/activate
pip install -r requirements-puppeteer.txt
python3 puppeteer_scraper.py --origin LHR --destination JFK --depart-date 2027-03-15 --out /tmp/sky_puppeteer.json
```

On Apple Silicon pyppeteer's own Chromium (x86_64) does not start; the run
exits 5 and says so. Set `PYPPETEER_EXECUTABLE_PATH` to Playwright's
Chromium or to Google Chrome (README "Engines").

## 5. The 2Captcha REST API, with your real key

Confirms the key and hits a real, billed-nothing endpoint first:

```bash
python3 -c "
import env_config
from scraper_api_client import TwoCaptchaClient
args = type('A', (), {'twocaptcha_key': None, 'proxy': None, 'cdp_endpoint': None, 'url': None})()
env_config.apply_env(args)
c = TwoCaptchaClient(args.twocaptcha_key)
print('balance: \$%.2f' % c.get_balance())
"
```

## 6. The Scraping Browser API (`--cdp-endpoint`), for real

Create a GB profile and put its endpoint into `.env` (README "Usage"):

```bash
python3 browser_profiles.py accounts
python3 browser_profiles.py new-profile --account-id ID --country gb
python3 browser_profiles.py use --account-id ID --profile-id PID --write-env
```

`SKYSCANNER_CDP_ENDPOINT` in `.env` is then picked up automatically:

```bash
python3 playwright_scraper.py --origin LHR --destination JFK --depart-date 2027-03-15 --out /tmp/sky_cdp.json
```

**Gotcha**, same as the rest of the family: if `.env` has BOTH
`SKYSCANNER_CDP_ENDPOINT` and `SKYSCANNER_PROXY` set, the code ignores
`SKYSCANNER_PROXY` and warns — a CDP session already carries its own exit
IP, stacking a second one on top is a contradiction, not better cover
(same for a fingerprint over `--cdp-endpoint`). Comment out whichever
you're not testing if you want to test them in isolation.

**If this comes back blocked (a real, confirmed possibility — see step 2
above)**, try the two PerimeterX mitigations:

```bash
# reconnect for a fresh Scraping Browser session up to 4 more times on a blocked result
python3 playwright_scraper.py --origin LHR --destination JFK --depart-date 2027-03-15 \
  --cdp-block-retries 4 --out /tmp/sky_cdp.json

# reuse cookies from a session you solved manually yourself in a real browser
python3 playwright_scraper.py --origin LHR --destination JFK --depart-date 2027-03-15 \
  --cookies-file my_cookies.json --out /tmp/sky_cdp.json
```

Neither is a solve — see README "Read this before trusting a run" for
why none exists. `--cookies-file` expects a plain JSON array of cookie
objects (`name`/`value`/`domain`/... — the shape Playwright's own
`context.cookies()` returns, so the easiest way to produce one is to run
a headful `--headful` session yourself, solve the challenge by hand in
the window that opens, and save `await context.cookies()` before it
closes).

## 7. The residential proxy (`--proxy` / `SKYSCANNER_PROXY`), for real

```bash
python3 playwright_scraper.py --origin LHR --destination JFK --depart-date 2027-03-15 --out /tmp/sky_proxy.json
```

## 8. Let CI do the rest

Changes go to a branch and a pull request; `tests.yml` runs on it. In the
GitHub repo's Settings:

- **Secrets and variables → Actions**: `SKYSCANNER_PROXY` for the
  "canary (local Chromium via SKYSCANNER_PROXY)" job and
  `SKYSCANNER_CDP_ENDPOINT` (a **GB** profile, see step 6) plus
  `TWOCAPTCHA_KEY` for the "canary (Scraping Browser API via
  SKYSCANNER_CDP_ENDPOINT)" job — each job fails with an error naming its
  missing secret. `CLAUDE_CODE_OAUTH_TOKEN` for `claude.yml` /
  `claude-code-review.yml` (both no-op without it).
- **Actions → canary → Run workflow**: dispatch it by hand rather than
  waiting for the weekly cron (Mondays), and read the run's log and uploaded
  artefacts, not just the badge colour.

## 9. What "done" looks like

- `tests.yml` green on both Python versions and all three `engine-smoke`
  matrix legs.
- At least one manually-dispatched `canary.yml` run, looked at — not just
  the badge — including whichever of the outcomes in step 2 above it
  landed on.
- If step 2 landed on anything other than a clean `complete` with
  plausible-looking rows: `flight_parser.py` updated to match what you
  actually saw, with a fixture under `fixtures/` and a new
  `smoke_test.py` check, per `CONTRIBUTING.md`.
