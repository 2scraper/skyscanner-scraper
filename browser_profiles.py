#!/usr/bin/env python3
"""browser_profiles.py — get a working SKYSCANNER_CDP_ENDPOINT from the
2Captcha Scraping Browser API without assembling the URL by hand.

The endpoint is `ws://{login}-country-{cc}-pid-{profileId}:{password}@cb.2captcha.com:9222`,
where login and password are the Browser API ACCOUNT's own (not the API key —
that answers 401 "Wrong user name format", measured 2026-12-17). The API hands
out the finished string for every profile, so this tool just picks it up:

    python3 browser_profiles.py accounts
    python3 browser_profiles.py profiles --account-id 123456
    python3 browser_profiles.py new-profile --account-id 123456 --country gb
    python3 browser_profiles.py use --account-id 123456 --profile-id p0123… --write-env

Measured 2026-12-17: profiles with a GB exit got search results from
skyscanner.com (not every run); US exits were refused every time. So create
the profile with `--country gb`.

The key comes from `.env` / TWOCAPTCHA_KEY, never argv. Logins, passwords and
the connection string are never printed; `--write-env` puts the string straight
into `.env` (next to this script). A profile allows one live connection, and a
profile stays locked for about a minute after a run ends.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Optional

import requests

import env_config

BASE = "https://api.2captcha.com"
VAR = "SKYSCANNER_CDP_ENDPOINT"
ENV_FILE = Path(__file__).resolve().parent / ".env"
TIMEOUT = 30


def _key() -> str:
    key = os.environ.get("TWOCAPTCHA_KEY") or env_config.load_dotenv_values().get("TWOCAPTCHA_KEY")
    if not key or env_config._is_placeholder(key):
        sys.exit("Error: TWOCAPTCHA_KEY is not set (.env or environment).")
    return key


def _redact(text: str, key: str) -> str:
    text = str(text).replace(key, "***")
    return re.sub(r"//[^/@\s]+@", "//***:***@", text)


def _call(method: str, path: str, key: str, *, params=None, body=None) -> dict:
    # GET carries the key in the query string, and requests puts the whole
    # URL into its error text: redact before anything is printed.
    try:
        r = requests.request(method, f"{BASE}{path}", params=params, json=body, timeout=TIMEOUT)
        data = r.json()
    except (requests.RequestException, ValueError) as exc:
        sys.exit(f"Error: {method} {path} failed: {_redact(exc, key)}")
    if r.status_code >= 400 or (isinstance(data, dict) and data.get("status") not in (None, "OK")):
        sys.exit(f"Error: {method} {path} → HTTP {r.status_code}: {_redact(str(data)[:300], key)}")
    return data


def _items(data: dict) -> list:
    d = data.get("data") or []
    return list(d.values()) if isinstance(d, dict) else list(d)


def _profiles(key: str, account_id: int) -> list:
    return _items(_call("GET", "/browser/profiles", key,
                        params={"key": key, "accountId": account_id, "page": 1, "limit": 100}))


def cmd_accounts(args, key) -> int:
    rows = _items(_call("GET", "/browser/accounts", key, params={"key": key}))
    if not rows:
        print("No Browser API accounts. Create one at https://2captcha.com/scraping-browser")
        return 0
    print(f"{'account-id':>10}  {'country':7}  {'proxyMode':10}  {'profiles':>8}  name")
    for a in rows:
        print(f"{a.get('id'):>10}  {a.get('country') or '':7}  {a.get('proxyMode') or '':10}  "
              f"{a.get('profilesCount', ''):>8}  {a.get('name') or ''}")
    print("\nA profile with a GB exit is what got results on 2026-12-17: "
          "`new-profile --account-id ID --country gb`.")
    return 0


def cmd_profiles(args, key) -> int:
    rows = _profiles(key, args.account_id)
    print(f"{'profile-id':34}  {'country':7}  {'proxyMode':12}  name")
    for p in rows:
        print(f"{p.get('profileId', ''):34}  {p.get('country') or '':7}  "
              f"{p.get('proxyMode') or '':12}  {p.get('name') or ''}")
    return 0


def cmd_new_profile(args, key) -> int:
    account = next((a for a in _items(_call("GET", "/browser/accounts", key, params={"key": key}))
                    if a.get("id") == args.account_id), None)
    if account is None:
        sys.exit(f"Error: no account {args.account_id}; run `accounts`.")
    body = {"key": key, "accountId": args.account_id, "country": args.country,
            "name": args.name or f"skyscanner-{args.country}"}
    if account.get("proxyAccountId"):
        body.update(proxyMode="our_proxy", proxyAccountId=account["proxyAccountId"])
    data = _call("POST", "/browser/profiles", key, params={"key": key}, body=body)
    found = data.get("data") if isinstance(data.get("data"), dict) else data
    pid = (found or {}).get("profileId") or data.get("profileId")
    print(f"created profile {pid} ({args.country}). Next:\n"
          f"  python3 browser_profiles.py use --account-id {args.account_id} --profile-id {pid} --write-env")
    return 0


def _write_env(uri: str) -> None:
    lines = ENV_FILE.read_text().splitlines() if ENV_FILE.exists() else []
    out, done = [], False
    for line in lines:
        if line.startswith(f"{VAR}="):
            out.append(f"{VAR}={uri}"); done = True
        else:
            out.append(line)
    if not done:
        out.append(f"{VAR}={uri}")
    ENV_FILE.write_text("\n".join(out) + "\n")
    os.chmod(ENV_FILE, 0o600)


def cmd_use(args, key) -> int:
    rows = _profiles(key, args.account_id)
    prof: Optional[dict] = None
    if args.profile_id:
        prof = next((p for p in rows if p.get("profileId") == args.profile_id), None)
        if prof is None:
            sys.exit(f"Error: no profile {args.profile_id} in account {args.account_id}; run `profiles`.")
    else:
        prof = next((p for p in rows if p.get("isDefault")), rows[0] if rows else None)
    if not prof or not prof.get("connectionUri"):
        sys.exit("Error: the API returned no connection string for that profile.")
    uri = prof["connectionUri"]
    print(f"profile {prof.get('profileId')}  country {prof.get('country')}  "
          f"endpoint ws://***:***@{uri.rsplit('@', 1)[-1]}")
    if (prof.get("country") or "").lower() != "gb":
        print("[i] Not a GB exit: on 2026-12-17 US exits were refused by the site every time.")
    if args.write_env:
        _write_env(uri)
        print(f"written to {ENV_FILE} as {VAR}. Now:\n"
              "  python3 playwright_scraper.py --origin LHR --destination JFK "
              "--depart-date 2027-03-15 --out sky.json")
    else:
        print("Not written; add --write-env.")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("accounts", help="list Browser API accounts")
    p = sub.add_parser("profiles", help="list an account's profiles")
    p.add_argument("--account-id", type=int, required=True)
    p = sub.add_parser("new-profile", help="create a profile with an exit country")
    p.add_argument("--account-id", type=int, required=True)
    p.add_argument("--country", default="gb", help="exit country (default gb — see the module docstring)")
    p.add_argument("--name")
    p = sub.add_parser("use", help="put a profile's connection string into .env")
    p.add_argument("--account-id", type=int, required=True)
    p.add_argument("--profile-id", help="default: the account's default profile")
    p.add_argument("--write-env", action="store_true")
    args = ap.parse_args(argv)
    key = _key()
    return {"accounts": cmd_accounts, "profiles": cmd_profiles,
            "new-profile": cmd_new_profile, "use": cmd_use}[args.cmd](args, key)


if __name__ == "__main__":
    sys.exit(main())
