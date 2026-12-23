#!/usr/bin/env python3
"""smoke_test.py — one file of plain functions with inline/synthetic-
fixture checks. No pytest, no conftest. `tests/test_smoke.py` wraps this as
a single pytest entry point so `pytest` also works, without a second copy
of the checks.

**What a green run proves.** The architecture (exit codes, dedupe,
precedence, credential redaction, CLI validation, engines importing
cleanly, the Dockerfile's COPY list) and the parser against ONE real,
trimmed capture of the `web-unified-search` XHR
(`fixtures/web_unified_search_lhr_jfk_trimmed.json`, LHR→JFK, 2026-09-29).
The `__NEXT_DATA__`/DOM fixtures below are SYNTHETIC (hand-written; those
paths are unverified against the live site), and so are the challenge-page
fragments, which copy the shape of real captures. A green run does not
prove the live site still answers the way that capture did.

Run directly: `python3 smoke_test.py`
"""
from __future__ import annotations

import asyncio
import csv
import dataclasses
import json
import importlib.util
import os
import re
import sys
import tempfile
from pathlib import Path
from unittest import mock

import captcha_solver
import diff_runs
import env_config
import flight_parser as fp
import output_writer
import proxy_pool
import puppeteer_scraper
import scraper_api_client
import selenium_scraper

try:
    import playwright_scraper
except Exception as exc:  # pragma: no cover — this import itself must never fail
    raise AssertionError(f"playwright_scraper must import cleanly even without playwright installed: {exc}") from exc

ROOT = Path(__file__).parent

RESULTS = []  # (name, ok, detail)


def check(name):
    """Runs the decorated function IMMEDIATELY (at module-load time) and
    records the outcome — see stockx-scraper's smoke_test.py for the same
    pattern and the reason every check function is named `_`: only RESULTS
    is ever read, nothing looks a check up by name."""
    def decorator(fn):
        try:
            fn()
            RESULTS.append((name, True, ""))
        except AssertionError as exc:
            RESULTS.append((name, False, str(exc)))
        except Exception as exc:  # a check that crashes is still a failure, not an uncaught traceback
            RESULTS.append((name, False, f"{type(exc).__name__}: {exc}"))
        return fn
    return decorator


# --------------------------------------------------------------------------- #
# Engines must import cleanly with NO engine library installed, and each
# import its driver at module level guarded by try/except ImportError —
# (an engine imports its driver at module level).
# --------------------------------------------------------------------------- #
@check("engines import cleanly regardless of installed drivers")
def _():
    for mod in (playwright_scraper, selenium_scraper, puppeteer_scraper):
        assert hasattr(mod, "build_arg_parser")
        assert hasattr(mod, "run")


@check("each engine imports its driver at MODULE level, guarded by try/except ImportError")
def _():
    for path, marker in (
        ("playwright_scraper.py", "except ImportError as _IMPORT_ERROR"),
        ("selenium_scraper.py", "except ImportError as _IMPORT_ERROR"),
        ("puppeteer_scraper.py", "except ImportError as _IMPORT_ERROR"),
    ):
        src = (ROOT / path).read_text(encoding="utf-8")
        assert marker in src, f"{path}: missing guarded driver import"


@check("repo_scan: no credential-shaped strings and no banned wording in any shipped file (smoke_test.py included), and both scans can fail")
def _():
    import repo_scan
    files = repo_scan.shipped_files(ROOT)
    assert len(files) > 5, f"the scan saw only {len(files)} files — it would pass for the wrong reason"
    creds, words = repo_scan.credential_findings(files, ROOT), repo_scan.wording_findings(files, ROOT)
    assert not creds, creds
    assert not words, words
    # Controls, planted in a temp dir: a key inside a JSON fixture's ESCAPED
    # quotes, a bare 32-hex key, URL credentials, a banned
    # phrase and a vendor over-claim outside CHANGELOG.md — each must be found.
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "f.json").write_text('{"body": "{\\"apiKey\\": \\"Ab12Cd34Ef56Gh78Ij90\\"}"}', encoding="utf-8")
        (root / "k.py").write_text("K = '" + "0123456789abcdef" * 2 + "'\n", encoding="utf-8")
        (root / "u.md").write_text("ws://realuser:" + "hunter2x@host:9222\n", encoding="utf-8")
        (root / "w.md").write_text("A " + "cloud" + " browser here. Confirmed " + "permanent.\n", encoding="utf-8")
        (root / "CHANGELOG.md").write_text("Old entry: confirmed " + "permanent.\n", encoding="utf-8")
        planted = sorted(root.iterdir())
        c = repo_scan.credential_findings(planted, root)
        w = repo_scan.wording_findings(planted, root)
        assert any(x.startswith("f.json") for x in c), c
        assert any(x.startswith("k.py") for x in c), c
        assert any(x.startswith("u.md") for x in c), c
        assert sum(x.startswith("w.md") for x in w) == 2, w
        assert not any(x.startswith("CHANGELOG.md") for x in w), "CHANGELOG history is exempt from the over-claim list only"


# --------------------------------------------------------------------------- #
# flight_parser — URL building / sku fingerprint (structural, not live)
# --------------------------------------------------------------------------- #
@check("search_url builds the documented path+query shape (structural — see module docstring on why this is unverified live)")
def _():
    url = fp.search_url(origin="lhr", destination="jfk", depart_date="2026-09-15", return_date="2026-09-22",
                         adults=2, currency="EUR", cabin_class="business", stops="direct", sort="fastest")
    assert url.startswith("https://www.skyscanner.com/transport/flights/LHR/JFK/260915/260922/")
    assert "adults=2" in url and "currency=EUR" in url and "cabinclass=business" in url
    assert "stops=direct" in url and "sort=fastest" in url

    one_way = fp.search_url(origin="LHR", destination="JFK", depart_date="2026-09-15")
    assert "/260915/?" in one_way, "one-way search must omit the return-date path segment"
    assert "stops=" not in one_way and "sort=" not in one_way, "default any/best must not add noise query params"


@check("make_sku is deterministic per itinerary and differs for a different itinerary")
def _():
    kwargs = dict(origin="LHR", destination="JFK", depart_date="2026-09-15", return_date="2026-09-22",
                   airline="Example Air", departure_time="08:35", arrival_time="11:20", cabin_class="economy")
    s1 = fp.make_sku(**kwargs)
    s2 = fp.make_sku(**kwargs)
    assert s1 == s2, "same itinerary must produce the same sku across runs, or diff_runs.py can't track price changes"
    s3 = fp.make_sku(**{**kwargs, "airline": "Other Air"})
    assert s1 != s3, "a different airline on the same route/date is a different itinerary"

    # Same itinerary, different PRICE — sku must be price-independent, or a
    # legitimate price change on the same flight would look like one
    # result disappearing and an unrelated one appearing (see Product's
    # docstring in output_writer.py).
    s_same_flight_diff_price_context = fp.make_sku(**kwargs)
    assert s_same_flight_diff_price_context == s1


# --------------------------------------------------------------------------- #
# flight_parser — DOM fallback + embedded-JSON parsing on SYNTHETIC fixtures
# --------------------------------------------------------------------------- #
_SYNTHETIC_DOM_HTML = """
<html><body>
<div data-testid="result-card">
  <span data-testid="price">$412</span>
  <span data-testid="airline-name">Example Airline</span>
  <span data-testid="departure-time">08:35</span>
  <span data-testid="arrival-time">11:20</span>
  <span data-testid="duration">7h 45m</span>
  <span data-testid="stops">1 stop</span>
  <a href="/transport/flights/lhr/jfk/260915/deeplink1">Select</a>
</div>
<div data-testid="result-card">
  <span data-testid="price">$500</span>
  <span data-testid="airline-name">Other Air</span>
  <a href="/transport/flights/lhr/jfk/260915/deeplink2">Select</a>
</div>
</body></html>
"""


@check("DOM fallback parses a synthetic result-card fixture into two priced itineraries")
def _():
    res = fp.parse_search_results(_SYNTHETIC_DOM_HTML, origin="LHR", destination="JFK", depart_date="2026-09-15",
                                   return_date="2026-09-22")
    assert res.source_used == "dom"
    assert len(res.products) == 2
    assert res.products[0].price == 412.0
    assert res.products[1].price == 500.0
    assert res.products[0].brand == "Example Airline"
    assert res.products[0].category == "flights"
    assert res.products[0].sku != res.products[1].sku


@check("count_result_cards matches the synthetic fixture's card count")
def _():
    assert fp.count_result_cards(_SYNTHETIC_DOM_HTML) == 2
    assert fp.count_result_cards("<html><body>no cards here</body></html>") == 0


def _synthetic_next_data_html(n: int = 2) -> str:
    results = []
    for i in range(n):
        results.append({
            "price": {"amount": 300 + i * 50},
            "legs": [{
                "carriers": [{"name": f"Airline {i}"}],
                "departure": f"0{9 + i}:00",
                "arrival": f"1{2 + i}:00",
                "durationInMinutes": 180 + i * 10,
                "stopCount": i,
            }],
            "deeplink": f"https://www.skyscanner.com/deeplink/{i}",
        })
    next_data = {"props": {"pageProps": {"someQuery": {"results": results}}}}
    return f'<html><body><script id="__NEXT_DATA__" type="application/json">{json.dumps(next_data)}</script></body></html>'


@check("embedded __NEXT_DATA__ generic heuristic parses a synthetic itinerary-shaped list")
def _():
    res = fp.parse_search_results(_synthetic_next_data_html(2), origin="LHR", destination="JFK", depart_date="2026-09-15")
    assert res.source_used == "embedded_json"
    assert len(res.products) == 2
    assert res.products[0].price == 300.0
    assert res.products[0].stops == "Direct"
    assert res.products[1].stops == "1 stop"


@check("embedded-JSON path is preferred over DOM fallback when both are present")
def _():
    combined = _synthetic_next_data_html(1).replace("</body>", _SYNTHETIC_DOM_HTML + "</body>")
    res = fp.parse_search_results(combined, origin="LHR", destination="JFK", depart_date="2026-09-15")
    assert res.source_used == "embedded_json", "embedded JSON must win when it yields at least one usable row"


@check("a page with neither shape returns zero products, source_used='none' — not a crash")
def _():
    res = fp.parse_search_results("<html><body>Nothing recognisable here.</body></html>",
                                   origin="LHR", destination="JFK", depart_date="2026-09-15")
    assert res.products == []
    assert res.source_used == "none"


@check("parse_search_json maps a REAL captured web-unified-search body (fixtures/, 2026-09-29) into fully populated rows")
def _():
    data = json.loads((Path(__file__).parent / "fixtures" / "web_unified_search_lhr_jfk_trimmed.json").read_text())
    res = fp.parse_search_json(data, origin="LHR", destination="JFK", depart_date="2026-11-15")
    assert res.source_used == "search_api" and len(res.products) == 3
    p = res.products[0]
    assert p.price_source == "search_api", "XHR rows must not be labelled as embedded page JSON"
    assert (p.price, p.currency, p.brand, p.stops) == (322.29, "GBP", "jetBlue", "Direct")
    assert (p.departure_time, p.arrival_time, p.duration) == ("2026-11-15T07:45:00", "2026-11-15T11:00:00", "8h 15m")
    assert p.product_url.startswith("https://www.skyscanner.com/transport_deeplink/")
    assert res.products[1].sku != res.products[2].sku, "codeshare pair (same times, different flight numbers) must not collide"


def _real_fixture() -> dict:
    return json.loads((Path(__file__).parent / "fixtures" / "web_unified_search_lhr_jfk_trimmed.json").read_text())


_Q = dict(origin="LHR", destination="JFK", depart_date="2026-11-15")


@check("SearchApiCapture: ignores non-JSON/irrelevant bodies, tracks 'incomplete', a later poll refreshes a row's price")
def _():
    import copy
    cap = fp.SearchApiCapture()
    assert not cap.add("<html>not json</html>") and not cap.add('{"context": {"status": "complete"}}')
    results = _real_fixture()["itineraries"]["results"]
    assert cap.add(json.dumps({"context": {"status": "incomplete"}, "itineraries": {"results": results[:1]}}))
    assert cap.incomplete
    refreshed = copy.deepcopy(results[0]); refreshed["price"]["raw"] = 299.99
    assert cap.add({"context": {"status": "complete"}, "itineraries": {"results": [refreshed] + results[1:]}})
    assert not cap.incomplete
    res = cap.parse(**_Q)
    assert res.source_used == "search_api" and len(res.products) == 3
    assert res.products[0].price == 299.99, "the later poll's price must win"


@check("combine_results: search-API rows first, HTML rows added only for skus the API didn't cover")
def _():
    api = fp.parse_search_json(_real_fixture(), **_Q)
    api = fp.SearchResult(products=api.products, source_used="search_api")
    html = fp.parse_search_results(_synthetic_next_data_html(2), origin="LHR", destination="JFK", depart_date="2026-09-15")
    both = fp.combine_results(api, html)
    assert both.source_used == "search_api" and len(both.products) == 5
    assert both.products[:3] == api.products
    empty = fp.SearchResult(products=[], source_used="none")
    assert fp.combine_results(empty, html) is html


@check("selenium _drain_search_api_responses: reads matching bodies from a fake performance log, including base64 and a body finished in a later drain")
def _():
    import base64 as b64
    import selenium_scraper as ss
    payload = json.dumps(_real_fixture())
    ev = lambda method, **params: {"message": json.dumps({"message": {"method": method, "params": params}})}
    rr = lambda rid, url: ev("Network.responseReceived", requestId=rid, response={"url": url, "status": 200})

    class FakeDriver:
        def __init__(self): self.batches = [
            [rr("1", "https://x/g/radar/api/v2/web-unified-search/"), rr("2", "https://x/analytics"),
             ev("Network.loadingFinished", requestId="2"), rr("3", "https://x/web-unified-search/")],
            [ev("Network.loadingFinished", requestId="1"), ev("Network.loadingFinished", requestId="3")],
        ]
        def get_log(self, kind): return self.batches.pop(0) if self.batches else []
        def execute_cdp_cmd(self, cmd, params):
            assert params["requestId"] in ("1", "3"), "only search-API bodies may be fetched"
            if params["requestId"] == "3":
                return {"body": b64.b64encode(payload.encode()).decode(), "base64Encoded": True}
            return {"body": payload, "base64Encoded": False}

    cap, pending, drv = fp.SearchApiCapture(), set(), FakeDriver()
    ss._drain_search_api_responses(drv, cap, pending)
    assert cap.payloads == [] and pending == {"1", "3"}
    ss._drain_search_api_responses(drv, cap, pending)
    assert len(cap.payloads) == 2 and pending == set()


@check("round trips: the return leg (legs[1]) fills return_* from a REAL captured LHR⇄BCN response; one-way rows keep them null")
def _():
    body = json.loads((ROOT / "fixtures" / "web_unified_search_lhr_bcn_roundtrip_trimmed.json").read_text(encoding="utf-8"))
    rows = fp.parse_search_json(body, origin="LHR", destination="BCN", depart_date="2026-12-01", return_date="2026-12-08").products
    assert len(rows) == 2
    p = rows[0]
    assert (p.departure_time, p.stops) == ("2026-12-01T09:55:00", "Direct")
    assert (p.return_airline, p.return_departure_time, p.return_arrival_time, p.return_duration, p.return_stops) == \
        ("Vueling Airlines", "2026-12-08T18:45:00", "2026-12-08T20:05:00", "2h 20m", "Direct")
    one_way = fp.parse_search_json(_real_fixture(), **_Q).products
    assert all(r.return_departure_time is None and r.return_airline is None for r in one_way)


@check("currency is null when the data does not state it — never the requested --currency")
def _():
    import copy
    body = copy.deepcopy(_real_fixture())
    for n in body["itineraries"]["results"]:
        for po in n["pricingOptions"]:
            for it in po["items"]:
                it["url"] = "/no-currency-here"
    res = fp.parse_search_json(body, origin="LHR", destination="JFK", depart_date="2026-11-15", currency="EUR")
    assert res.products and all(p.currency is None for p in res.products), [p.currency for p in res.products]
    real = fp.parse_search_json(_real_fixture(), origin="LHR", destination="JFK", depart_date="2026-11-15", currency="EUR")
    assert {p.currency for p in real.products} == {"GBP"}, "the currency the data states wins over the request"


@check("search_meta: capped by --max-results is complete-but-capped; still polling and not capped is search_incomplete (→ partial)")
def _():
    body = _real_fixture()
    cap = fp.SearchApiCapture(); cap.add({"context": {"status": "complete"}, **body})
    m = fp.search_meta(cap, collected=2, max_results=2)
    assert m["itineraries_available"] == 3 and m["capped_by_max_results"] and not m["search_incomplete"]
    cap2 = fp.SearchApiCapture(); cap2.add({"context": {"status": "incomplete"}, **body})
    m2 = fp.search_meta(cap2, collected=3, max_results=30)
    assert m2["search_incomplete"] and not m2["capped_by_max_results"] and m2["search_api_status"] == "incomplete"
    assert fp.search_meta(fp.SearchApiCapture(), collected=5, max_results=30)["results_source"] == "html"
    with tempfile.TemporaryDirectory() as d:
        out = str(Path(d) / "o.json")
        row = fp.parse_search_json(body, origin="LHR", destination="JFK", depart_date="2026-11-15").products[:1]
        code = output_writer.finish_run(products=row, out_path=out, fmt="json", engine="t", url="u",
                                        pages_requested=1, pages_completed=1, failed_pages=None, blocked=False,
                                        remote_api_error=False, allow_empty=False, started_at=0.0,
                                        incomplete=True, stop_reason="search_incomplete", extra_meta=m2)
        meta = json.loads(Path(out + ".meta.json").read_text())
        assert code == output_writer.EXIT_PARTIAL and meta["status"] == "partial" and meta["stop_reason"] == "search_incomplete"


@check("solve_when_blocked with allow_paid_solve=False never calls the solver, and rows already seen mean 'not gated'")
def _():
    class NoPay:
        def solve_and_wait(self, task):
            raise AssertionError("a paid solve was attempted")
    html = '<div class="g-recaptcha" data-sitekey="6Lc_aCMTAAAAABx7u2W0WPXnVbI_v6ZdbM6rYf16"></div><script src="https://www.google.com/recaptcha/api.js"></script>'
    r = captcha_solver.solve_when_blocked(client=NoPay(), page_url="https://x", html=html,
                                          count_product_links=lambda h: 0, allow_paid_solve=False)
    assert r["action"] == "solve_not_attempted", r
    r = captcha_solver.solve_when_blocked(client=NoPay(), page_url="https://x", html=html,
                                          count_product_links=lambda h: 0 + 5, allow_paid_solve=False)
    assert r["action"] == "skipped_products_present", r


@check("safe_parse_search_results degrades a parse exception to an empty result, never propagates (mirrors the family's per-worker-page crash fix)")
def _():
    import unittest.mock as mock
    with mock.patch.object(fp, "parse_search_results", side_effect=RuntimeError("boom")):
        res = fp.safe_parse_search_results("<html></html>", origin="LHR", destination="JFK", depart_date="2026-09-15")
    assert res.products == [] and res.source_used == "none"


@check("BOT_CHALLENGE_MARKERS matches the real, captured PerimeterX incident (2026-09-17), not a guess")
def _():
    # Updated once a real skyscanner.com block page existed to check
    # against (see flight_parser.py's module docstring for the full
    # incident) — before that, this asserted the tuple was EMPTY, since no
    # site-specific marker could be honestly claimed as verified yet.
    # Every marker here must appear in the actual captured page, not just
    # be plausible-sounding.
    real_block_page_fragment = (
        '<script src="https://client.px-cloud.net/PXrf8vapwA/main.min.js"></script>'
        '<img src="//js.skyscnr.com/sttc/px/captcha-v2/captcha-01.svg">'
        '<div id="px-captcha">'
    )
    assert fp.BOT_CHALLENGE_MARKERS, "the real incident below should have left at least one marker"
    for marker in fp.BOT_CHALLENGE_MARKERS:
        assert marker in real_block_page_fragment, f"{marker!r} does not match the actual captured incident"
    assert len(captcha_solver.GENERIC_BOT_CHALLENGE_MARKERS) > 0
    # The generic detector alone already caught this exact page (via its
    # own "px-captcha" string) — the site-specific markers above are
    # corroboration, not the only thing standing between this repo and a
    # misreported "empty" run.
    assert any(m in real_block_page_fragment for m in captcha_solver.GENERIC_BOT_CHALLENGE_MARKERS)


@check("a challenge marker survives BOTH encodings (entity-escaped raw bytes and a browser's plain DOM)")
def _():
    plain = '<img src="//js.skyscnr.com/sttc/px/captcha-v2/captcha-01.svg">'
    escaped = '<img src="&#47;&#47;js.skyscnr.com&#47;sttc&#47;px&#47;captcha-v2&#47;captcha-01.svg">'
    assert captcha_solver.detect_from_html(plain, fp.BOT_CHALLENGE_MARKERS)
    assert captcha_solver.detect_from_html(escaped, fp.BOT_CHALLENGE_MARKERS)
    # bounded: an escaped marker far beyond the prefix (inside a big results page) is not read as a block
    assert not captcha_solver.detect_from_html("x" * (captcha_solver._UNESCAPE_PREFIX + 10) + escaped, fp.BOT_CHALLENGE_MARKERS)


@check("cf-turnstile alone (e.g. the Scraping Browser extension's attribute on a good page) is not a detection; challenges.cloudflare.com is")
def _():
    assert not captcha_solver.detect_from_html('<input name="cf-turnstile-response"><h1>Flights</h1>')
    assert captcha_solver.detect_from_html('<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script>')


@check("a real UNCHALLENGED skyscanner page (PerimeterX's background sensor iframe only) is NOT detected as a challenge")
def _():
    # Verbatim shape from the 2026-09-22 capture of a normal page: the
    # sensor loads on every page, so its hosts must never count as a block.
    real_normal_page_fragment = (
        '<script type="text/javascript" src="/rf8vapwA/init.js" async=""></script>'
        '<iframe src="https://js.px-cloud.net/?t=d-imii6udzm-1790065662670&amp;v=6ed92573"></iframe>'
        '<h1>Cheap flights from London to New York</h1>'
    )
    assert not captcha_solver.detect_from_html(real_normal_page_fragment, fp.BOT_CHALLENGE_MARKERS)


# --------------------------------------------------------------------------- #
# captcha_solver — reused verbatim from the family, site-agnostic
# --------------------------------------------------------------------------- #
@check("captcha widget identification on synthetic markup (no real captcha was ever observed on this site)")
def _():
    html = '<div class="g-recaptcha" data-sitekey="abc123"></div>'
    signal = captcha_solver.identify_widget(html)
    assert signal is not None and signal.captcha_type == captcha_solver.CaptchaType.RECAPTCHA_V2
    assert signal.sitekey == "abc123"


@check("solve_when_blocked skips solving when results are already rendered")
def _():
    html = '<div class="g-recaptcha" data-sitekey="abc"></div>' + _SYNTHETIC_DOM_HTML

    class _FakeClient:
        api_key = "x"

    result = captcha_solver.solve_when_blocked(
        client=_FakeClient(), page_url="https://x", html=html, count_product_links=fp.count_result_cards,
    )
    assert result["action"] == "skipped_products_present"


# --------------------------------------------------------------------------- #
# output_writer contract — identical semantics to stockx-scraper's (see
# output_writer.py's module docstring for why this is intentional, not a
# coincidence — this file was ported, not reinvented).
# --------------------------------------------------------------------------- #
def _mk_product(sku, price=100.0, **kw):
    base = dict(
        sku=sku, source="skyscanner.com", category="flights", title=f"Itinerary {sku}", brand="Example Air",
        price=price, currency="USD", price_source="dom",
        product_url=f"https://www.skyscanner.com/{sku}", image_url=None, scraped_at="2026-09-15T00:00:00Z",
        origin="LHR", destination="JFK", depart_date="2027-03-15",
    )
    base.update(kw)
    return output_writer.Product(**base)


@check("merge_pages dedupes by sku, keeps round order, last-write-wins per sku")
def _():
    round1 = [_mk_product("a", price=100), _mk_product("b", price=200)]
    round2 = [_mk_product("b", price=210), _mk_product("c", price=300)]
    merged = output_writer.merge_pages([round1, round2])
    assert [p.sku for p in merged] == ["a", "b", "c"]
    assert merged[1].price == 210


@check("a zero-product run writes NOTHING — not the data file, and not the sidecar either — unless --allow-empty")
def _():
    with tempfile.TemporaryDirectory() as d:
        out = str(Path(d) / "out.json")
        Path(out).write_text('[{"sku": "previous-good-run"}]', encoding="utf-8")
        code = output_writer.finish_run(
            products=[], out_path=out, fmt="json", engine="test", url="https://x",
            pages_requested=1, pages_completed=0, failed_pages=[], blocked=False,
            remote_api_error=False, allow_empty=False, started_at=0,
        )
        assert code == output_writer.EXIT_ZERO_PRODUCTS
        assert json.loads(Path(out).read_text()) == [{"sku": "previous-good-run"}], \
            "an empty run must NEVER overwrite a previous good output"
        assert not Path(out + ".meta.json").exists(), \
            "an empty run must NOT write a sidecar beside a previous good output"


@check("a BLOCKED run reports EXIT_BLOCKED even with products present AND --allow-empty set (the exact precedence bug stockx-scraper's audit found)")
def _():
    with tempfile.TemporaryDirectory() as d:
        out = str(Path(d) / "out.json")
        p1 = _mk_product("a")
        code = output_writer.finish_run(
            products=[p1], out_path=out, fmt="json", engine="test", url="https://x",
            pages_requested=5, pages_completed=5, failed_pages=[], blocked=True,
            remote_api_error=False, allow_empty=True, started_at=0,
        )
        assert code == output_writer.EXIT_BLOCKED, (
            "blocked must win even when products are present and --allow-empty is set — "
            "this is the outcome-precedence fix ported from stockx-scraper's finish_run(), "
            "tested here so it can never silently regress in THIS repo either"
        )


@check("a remote-API-error run with zero products also writes nothing — data OR sidecar")
def _():
    with tempfile.TemporaryDirectory() as d:
        out = str(Path(d) / "out.json")
        Path(out).write_text('[{"sku": "previous-good-run"}]', encoding="utf-8")
        code = output_writer.finish_run(
            products=[], out_path=out, fmt="json", engine="test", url="https://x",
            pages_requested=1, pages_completed=0, failed_pages=[], blocked=False,
            remote_api_error=True, allow_empty=False, started_at=0,
        )
        assert code == output_writer.EXIT_REMOTE_API_ERROR
        assert json.loads(Path(out).read_text()) == [{"sku": "previous-good-run"}]
        assert not Path(out + ".meta.json").exists()


@check("empty CSV still carries its header")
def _():
    with tempfile.TemporaryDirectory() as d:
        out = str(Path(d) / "out.csv")
        output_writer.write_csv([], out)
        with open(out, newline="", encoding="utf-8") as f:
            rows = list(csv.reader(f))
        assert rows == [output_writer.PRODUCT_FIELD_NAMES]


@check("exit codes are distinct integers 0-6")
def _():
    codes = [
        output_writer.EXIT_OK, output_writer.EXIT_CRASH, output_writer.EXIT_BAD_USAGE,
        output_writer.EXIT_BLOCKED, output_writer.EXIT_ZERO_PRODUCTS,
        output_writer.EXIT_REMOTE_API_ERROR, output_writer.EXIT_PARTIAL,
    ]
    assert codes == sorted(set(codes)) == list(range(7))


# --------------------------------------------------------------------------- #
# proxy_pool / redact_credentials — reused verbatim from the family
# --------------------------------------------------------------------------- #
@check("proxy formats parse; credentials never appear in the masked/server-only strings")
def _():
    p1 = proxy_pool.parse_proxy_line("http://alice:s3cr3t@1.2.3.4:8080")  # scan: fake-credential
    assert p1.host == "1.2.3.4" and p1.port == 8080 and p1.login == "alice" and p1.password == "s3cr3t"
    p2 = proxy_pool.parse_proxy_line("1.2.3.4:8080:bob:hunter2")
    assert p2.login == "bob" and p2.password == "hunter2"
    p3 = proxy_pool.parse_proxy_line("1.2.3.4:8080")
    assert p3.login is None

    assert "s3cr3t" not in p1.masked()
    assert "alice" not in p1.masked()  # the login is hidden too
    assert "s3cr3t" not in p1.server_only()
    assert "hunter2" not in p2.server_only()
    assert "***" in p1.masked()


@check("proxy_pool: dead-error classification, block after N failures, success resets it")
def _():
    p = proxy_pool.parse_proxy_line("1.2.3.4:8080")
    pool = proxy_pool.ProxyPool([p], block_retries=2)
    assert proxy_pool.is_proxy_dead_error("net::ERR_PROXY_CONNECTION_FAILED at https://x") is True
    assert proxy_pool.is_proxy_dead_error("Timeout 30000ms exceeded") is False
    pool.report_failure(p, dead=True)
    assert pool.next() is not None, "one failure must not kill the only proxy in the pool"
    pool.report_failure(p, dead=True)
    assert pool.next() is None, "block_retries=2 consecutive dead-errors should mark it dead"


@check("worker_view rotates each worker to a different starting offset (no shared cursor)")
def _():
    proxies = [proxy_pool.parse_proxy_line(f"{i}.0.0.1:80") for i in range(3)]
    pool = proxy_pool.ProxyPool(proxies)
    v0 = pool.worker_view(0, 3).next().host
    v1 = pool.worker_view(1, 3).next().host
    v2 = pool.worker_view(2, 3).next().host
    assert len({v0, v1, v2}) == 3


@check("redact_credentials scrubs URL userinfo AND key/token params, globally")
def _():
    message = (
        "connect_over_cdp failed: ws://scanner123-zone-scraping_browser:secretpass@cb.2captcha.com:9222 "  # scan: fake-credential
        "Call log:\n - ws://scanner123-zone-scraping_browser:secretpass@cb.2captcha.com:9222\n"  # scan: fake-credential
        "  clientKey=abcdEF123 also leaked here"
    )
    redacted = proxy_pool.redact_credentials(message)
    assert "secretpass" not in redacted
    assert "abcdEF123" not in redacted
    assert redacted.count("***:***@") == 2, "must scrub EVERY occurrence, not just the first"


@check("a failed --cdp-endpoint connection never leaks its credential into the raised error (playwright, puppeteer)")
def _():
    import asyncio
    import unittest.mock as mock

    bad_endpoint = "ws://scanner123-zone-scraping_browser:secretpass@cb.2captcha.com:9222"  # scan: fake-credential

    class _FakePW:
        class chromium:
            @staticmethod
            async def connect_over_cdp(_endpoint):
                raise RuntimeError(f"could not connect: {_endpoint}")

    async def _run_pw():
        try:
            await playwright_scraper._connect_over_cdp(_FakePW(), bad_endpoint)
            raise AssertionError("expected a RuntimeError")
        except RuntimeError as exc:
            assert "secretpass" not in str(exc)

    asyncio.run(_run_pw())

    async def _fake_connect(browserWSEndpoint, **_kw):
        raise RuntimeError(f"could not connect: {browserWSEndpoint}")

    async def _run_pptr():
        with mock.patch.object(puppeteer_scraper, "pyppeteer_connect", _fake_connect):
            try:
                await puppeteer_scraper._launch(headless=True, proxy=None, cdp_endpoint=bad_endpoint)
                raise AssertionError("expected a RuntimeError")
            except RuntimeError as exc:
                assert "secretpass" not in str(exc)

    asyncio.run(_run_pptr())


@check("a failed fingerprint/random request never leaks the key into the raised error")
def _():
    import unittest.mock as mock

    import fingerprint_client
    import scraper_api_client

    import requests as _requests

    client = scraper_api_client.TwoCaptchaClient(api_key="topsecretkey123")
    with mock.patch("scraper_api_client.requests.get",
                     side_effect=_requests.exceptions.RequestException("boom key=topsecretkey123")):
        try:
            client.random_fingerprint()
            raise AssertionError("expected TwoCaptchaError")
        except scraper_api_client.TwoCaptchaError as exc:
            assert "topsecretkey123" not in str(exc)
        # Inside the mock: outside it this made a real request to the
        # Fingerprint API carrying the fake key.
        profile = fingerprint_client.fetch_fingerprint(client)
    assert profile is None, "a failed fingerprint fetch must degrade to None, never crash the caller"


# --------------------------------------------------------------------------- #
# diff_runs — reused verbatim; operates on the family-common sku/price/
# price_source/title columns that this repo's Product also carries.
# --------------------------------------------------------------------------- #
@check("diff_runs refuses to compare a non-complete run")
def _():
    with tempfile.TemporaryDirectory() as d:
        old = Path(d) / "old.json"
        new = Path(d) / "new.json"
        old.write_text("[]", encoding="utf-8")
        new.write_text("[]", encoding="utf-8")
        (Path(d) / "old.json.meta.json").write_text(json.dumps({"status": "partial"}), encoding="utf-8")
        (Path(d) / "new.json.meta.json").write_text(json.dumps({"status": "complete"}), encoding="utf-8")
        try:
            diff_runs.diff(str(old), str(new))
            raise AssertionError("expected a refusal for a non-complete run")
        except SystemExit as exc:
            assert "refusing to diff" in str(exc)


@check("diff_runs separates a real price change from a price_source change")
def _():
    route = {"origin": "LHR", "destination": "JFK", "depart_date": "2027-03-15"}
    with tempfile.TemporaryDirectory() as d:
        old = Path(d) / "old.json"
        new = Path(d) / "new.json"
        old.write_text(json.dumps([
            {"sku": "a", "price": 100, "price_source": "dom", "title": "t", **route},
            {"sku": "b", "price": 200, "price_source": "dom", "title": "t", **route},
        ]), encoding="utf-8")
        new.write_text(json.dumps([
            {"sku": "a", "price": 150, "price_source": "dom", "title": "t", **route},              # real change, same source
            {"sku": "b", "price": 205, "price_source": "embedded_json", "title": "t", **route},    # price AND source both differ
        ]), encoding="utf-8")
        (Path(d) / "old.json.meta.json").write_text(json.dumps({"status": "complete"}), encoding="utf-8")
        (Path(d) / "new.json.meta.json").write_text(json.dumps({"status": "complete"}), encoding="utf-8")
        result = diff_runs.diff(str(old), str(new))
        assert [c["sku"] for c in result["changed"]] == ["a"]
        assert [c["sku"] for c in result["source_changed"]] == ["b"]


# --------------------------------------------------------------------------- #
# env_config
# --------------------------------------------------------------------------- #
@check("ENV_KEYS matches .env.example in both directions")
def _():
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    documented = set(re.findall(r"^([A-Z][A-Z0-9_]+)=", example, re.MULTILINE))
    assert documented == set(env_config.ENV_KEYS), (
        f"drift between .env.example and ENV_KEYS: "
        f"in .env.example only={documented - set(env_config.ENV_KEYS)}, "
        f"in ENV_KEYS only={set(env_config.ENV_KEYS) - documented}"
    )


@check("env_config never maps a variable onto a flag with a non-empty default")
def _():
    for mod in (playwright_scraper, selenium_scraper, puppeteer_scraper):
        parser = mod.build_arg_parser()
        defaults = {a.dest: a.default for a in parser._actions}
        for dest in env_config.ENV_KEYS.values():
            if dest in defaults:
                assert defaults[dest] in (None, ""), (
                    f"{mod.__name__}: --{dest} has a non-empty default "
                    f"({defaults[dest]!r}) — env_config.apply_env() would "
                    f"never be able to fill it, making the env var silently inert"
                )


@check("apply_env treats a pasted {...} example fragment as unset, not as a real credential")
def _():
    import argparse

    braced_value = "ws://{login}-zone-scraping_browser-country-{cc}-pid-{profileId}:{password}@cb.2captcha.com:9222"
    prev = os.environ.pop("SKYSCANNER_CDP_ENDPOINT", None)
    os.environ["SKYSCANNER_CDP_ENDPOINT"] = braced_value
    try:
        args = argparse.Namespace(cdp_endpoint=None)
        env_config.apply_env(args, dotenv_path=str(ROOT / "_no_such_file.env"))
        assert args.cdp_endpoint is None
    finally:
        del os.environ["SKYSCANNER_CDP_ENDPOINT"]
        if prev is not None:
            os.environ["SKYSCANNER_CDP_ENDPOINT"] = prev

    prev2 = os.environ.pop("SKYSCANNER_URL", None)
    os.environ["SKYSCANNER_URL"] = "https://www.skyscanner.com/transport/flights/lhr/jfk/260915/"
    try:
        args2 = argparse.Namespace(url=None)
        env_config.apply_env(args2, dotenv_path=str(ROOT / "_no_such_file.env"))
        assert args2.url == "https://www.skyscanner.com/transport/flights/lhr/jfk/260915/"
    finally:
        del os.environ["SKYSCANNER_URL"]
        if prev2 is not None:
            os.environ["SKYSCANNER_URL"] = prev2


# --------------------------------------------------------------------------- #
# CLI validation — the family's --pages-0 audit fix, adapted to this
# repo's own positive-int flags (--adults/--max-results/--max-scrolls/
# --stall-rounds)
# --------------------------------------------------------------------------- #
@check("each engine rejects --max-results 0 / negative --adults with a clean argparse error, not a silent misleading run")
def _():
    for mod in (playwright_scraper, selenium_scraper, puppeteer_scraper):
        parser = mod.build_arg_parser()
        for bad_args in (["--max-results", "0"], ["--adults", "-1"], ["--max-scrolls", "0"], ["--stall-rounds", "0"]):
            try:
                parser.parse_args(bad_args)
                raise AssertionError(f"{mod.__name__}: {bad_args} should have been rejected")
            except SystemExit:
                pass  # argparse's own clean rejection — the expected outcome


@check("--url resolves standalone; --origin/--destination/--depart-date builds the same shape search_url() would")
def _():
    for mod in (playwright_scraper, selenium_scraper, puppeteer_scraper):
        args = mod.build_arg_parser().parse_args(["--url", "https://example.invalid/x"])
        assert mod._resolve_start_url(args) == "https://example.invalid/x"

        args2 = mod.build_arg_parser().parse_args(["--origin", "LHR", "--destination", "JFK", "--depart-date", "2026-09-15"])
        resolved = mod._resolve_start_url(args2)
        assert resolved == fp.search_url(origin="LHR", destination="JFK", depart_date="2026-09-15",
                                          return_date=None, adults=1, currency="USD", cabin_class="economy",
                                          stops="any", sort="best")

        args3 = mod.build_arg_parser().parse_args([])
        assert mod._resolve_start_url(args3) is None, "no --url and no origin/destination/depart-date must resolve to nothing, not a broken URL"


# --------------------------------------------------------------------------- #
# sample_output.{json,csv} — schema check ONLY. Unlike stockx-scraper's
# sample_output (drawn from a REAL capture), this repo has no live capture
# to draw from (see module docstring) — sample_output here is a clearly
# fictional illustration of the schema, and is documented as such in
# README, not asserted to be "non-fabricated" the way a real capture could be.
# --------------------------------------------------------------------------- #
@check("sample_output.json/csv columns match the Product dataclass")
def _():
    sample_json = json.loads((ROOT / "sample_output.json").read_text(encoding="utf-8"))
    assert sample_json, "sample_output.json must not be empty"
    assert set(sample_json[0].keys()) == set(output_writer.PRODUCT_FIELD_NAMES)

    with (ROOT / "sample_output.csv").open(newline="", encoding="utf-8") as f:
        header = next(csv.reader(f))
    assert header == output_writer.PRODUCT_FIELD_NAMES


# --------------------------------------------------------------------------- #
# "Five checks worth stealing" — the family's own
# pre-publication audit checklist, ported here rather than re-copied blind:
# each one found a real defect somewhere in that family before it was
# written down as a standing check. See CHANGELOG for what each one found
# HERE (a real, live bug in one case — the ProxyParseError case below).
# --------------------------------------------------------------------------- #
@check("every engine's _maybe_solve_captcha binds against captcha_solver.solve_when_blocked's real signature")
def _():
    import inspect
    # Sanity: the callee itself accepts the shape every engine below claims
    # to call it with.
    inspect.signature(captcha_solver.solve_when_blocked).bind(
        client=None, page_url="https://example.invalid", html="<html></html>",
        count_product_links=lambda h: 0, extra_markers=(), proxyless=True, min_score=0.3,
    )
    # `classify(html, status, url)` took `status` positionally while two of
    # three engines called it `classify(html, url=…)` is the exact incident
    # this check is modeled on — both crashed on their FIRST live fetch,
    # invisible to import/--help/compileall and every offline assertion
    # that doesn't actually call the function the way a live run does.
    # Binding against each engine's OWN `_maybe_solve_captcha` signature (not
    # just calling captcha_solver directly) is what would have caught a
    # typo introduced in one engine's copy of the wiring but not the other
    # two's — e.g. the --min-score plumbing added to all three engines in
    # the same change.
    for mod in (playwright_scraper, selenium_scraper, puppeteer_scraper):
        sig = inspect.signature(mod._maybe_solve_captcha)
        sig.bind(html="<html></html>", url="https://example.invalid", client=None, policy="off", min_score=0.3)


@check("all three engines expose the identical --flag set")
def _():
    def flag_set(mod):
        return {opt for a in mod.build_arg_parser()._actions for opt in a.option_strings if opt.startswith("--")}

    pw, se, pu = flag_set(playwright_scraper), flag_set(selenium_scraper), flag_set(puppeteer_scraper)
    all_engines = pw | se | pu
    for name, flags in (("playwright_scraper", pw), ("selenium_scraper", se), ("puppeteer_scraper", pu)):
        missing = all_engines - flags
        # selenium_scraper legitimately has no per-site-fingerprint story of
        # its own to diverge on here, so no engine-specific exemption exists
        # in this repo (unlike stockx-scraper's --category, which is N/A to
        # a flight search and was never added to any of the three engines
        # in the first place, so it never shows up in `all_engines`).
        assert not missing, f"{name} is missing {sorted(missing)} that (an)other engine(s) define — flag sets have drifted apart"


@check("--proxy-api/--min-score are actually READ, not just defined — a policy flag with no consumer is a documented feature that does nothing")
def _():
    for mod in (playwright_scraper, selenium_scraper, puppeteer_scraper):
        src = (ROOT / f"{mod.__name__}.py").read_text(encoding="utf-8")
        assert "args.captcha_api" in src, f"{mod.__name__}: --captcha-api is defined but never read (dead flag)"
        assert "args.min_score" in src, f"{mod.__name__}: --min-score is defined but never read (dead flag)"
    task = captcha_solver._task_payload(
        captcha_solver.CaptchaSignal(captcha_solver.CaptchaType.RECAPTCHA_V3, sitekey="site_key_123"),
        "https://example.invalid", proxyless=True, min_score=0.7,
    )
    assert task["minScore"] == 0.7, "min_score must reach the actual createTask payload's minScore field"
    # A non-v3 task type must NOT carry minScore — 2Captcha's own
    # TurnstileTask/RecaptchaV2Task/HCaptchaTask payloads don't document
    # that field, and sending an extra, unexpected key to a billed API
    # neither of us can inspect live is exactly the kind of unverified
    # guess ("never present a guess as a fact").
    turnstile_task = captcha_solver._task_payload(
        captcha_solver.CaptchaSignal(captcha_solver.CaptchaType.CLOUDFLARE_TURNSTILE, sitekey="site_key_123"),
        "https://example.invalid", proxyless=True, min_score=0.7,
    )
    assert "minScore" not in turnstile_task


@check("--captcha-api actually redirects TwoCaptchaClient's REST calls")
def _():
    client_default = scraper_api_client.TwoCaptchaClient("fakekey")
    assert client_default.api_base == scraper_api_client.API_BASE
    client_override = scraper_api_client.TwoCaptchaClient("fakekey", api_base="http://127.0.0.1:1/mock")
    assert client_override.api_base == "http://127.0.0.1:1/mock"
    try:
        client_override.get_balance()
        raise AssertionError("a mock base URL with nothing listening must not succeed")
    except scraper_api_client.TwoCaptchaError:
        pass  # expected: connection failure to the OVERRIDDEN host, not the real api.2captcha.com


@check(".env.example round-trips through the real loader with every credential reading as unset")
def _():
    import argparse
    example_path = ROOT / ".env.example"
    tmp_env = ROOT / "_smoke_roundtrip.env"
    try:
        tmp_env.write_text(example_path.read_text(encoding="utf-8"), encoding="utf-8")
        args = argparse.Namespace(**{dest: None for dest in env_config.ENV_KEYS.values()})
        for env_key in env_config.ENV_KEYS:
            os.environ.pop(env_key, None)  # isolate from whatever this shell already exports
        env_config.apply_env(args, dotenv_path=str(tmp_env))
        for env_key, dest in env_config.ENV_KEYS.items():
            assert getattr(args, dest) is None, (
                f"a freshly copied .env.example must read {env_key} as UNSET, not as a real "
                f"credential — got {getattr(args, dest)!r}"
            )
    finally:
        tmp_env.unlink(missing_ok=True)


def asyncio_run_maybe(mod, args):
    """playwright_scraper.run()/puppeteer_scraper.run() are coroutines;
    selenium_scraper.run() is plain sync. One helper, used only by the
    check below, so the check itself doesn't need to know which engine is
    async — same reasoning as keeping engine-dialect
    differences out of shared/cross-engine code."""
    import asyncio
    import inspect as _inspect
    result = mod.run(args)
    if _inspect.iscoroutine(result):
        return asyncio.run(result)
    return result


@check("a malformed --proxy is EXIT_BAD_USAGE (2), not an uncaught crash (dead-name audit — found live in this repo)")
def _():
    # Regression test for a real bug found by this session's own audit:
    # `proxy_pool.ProxyParseError` was raised by `load_proxies()` in every
    # engine's `run()`, before that function's own try/except even starts,
    # so it reached the top level as a raw traceback — Python's default
    # exit code for an uncaught exception (1) happened to collide with this
    # scraper's own EXIT_CRASH (also 1), which made it easy to miss in a
    # quick smoke check, but it never went through the intended
    # EXIT_CRASH path (no log.exception, no clean message) and, more to
    # the point, a malformed proxy STRING is a usage mistake
    # (EXIT_BAD_USAGE=2), not evidence the scraper itself crashed.
    # Every engine checks "is my driver library even installed" BEFORE any
    # CLI-usage validation (including load_proxies()) — deliberate,
    # consistent across all three, and already covered by "engines import
    # cleanly regardless of installed drivers" above. On a machine with
    # none/some of the three driver packages installed, THIS check can
    # only exercise the ones that are — skipping the rest is honest,
    # rather than asserting something that engine can't reach yet.
    _IMPORT_ERROR_ATTR = {
        "playwright_scraper": "_PLAYWRIGHT_IMPORT_ERROR",
        "selenium_scraper": "_SELENIUM_IMPORT_ERROR",
        "puppeteer_scraper": "_PYPPETEER_IMPORT_ERROR",
    }
    exercised = 0
    for mod in (playwright_scraper, selenium_scraper, puppeteer_scraper):
        if getattr(mod, _IMPORT_ERROR_ATTR[mod.__name__], None) is not None:
            continue
        exercised += 1
        with tempfile.TemporaryDirectory() as td:
            out = str(Path(td) / "out.json")
            args = mod.build_arg_parser().parse_args([
                "--origin", "LHR", "--destination", "JFK", "--depart-date", "2026-10-15",
                "--proxy", "not a proxy!!", "--out", out,
            ])
            code = asyncio_run_maybe(mod, args)
            assert code == output_writer.EXIT_BAD_USAGE, (
                f"{mod.__name__}: a malformed --proxy must exit {output_writer.EXIT_BAD_USAGE} "
                f"(bad usage), got {code}"
            )
            assert not Path(out).exists(), f"{mod.__name__}: a bad-usage run must never write output"
    # If NONE of the three drivers are installed, this check hasn't
    # actually verified anything — that's a real gap in coverage on this
    # machine, not a pass, so say so rather than reporting a silent green.
    if exercised == 0:
        # Visible skip: the offline CI job installs no driver;
        # each engine-smoke job runs this same check with its driver and
        # separately asserts that driver imported.
        print("  SKIP engine CLI check: no engine driver installed here (engine-smoke runs it per driver)")


# --------------------------------------------------------------------------- #
# PerimeterX gap mitigations (2026-09-20): honest vendor naming plus
# --cdp-block-retries / --cookies-file, implemented across all three engines
# per the flag-parity rule. See captcha_solver.py's module
# docstring and CHANGELOG for the real incident this responds to — a live
# skyscanner.com PerimeterX challenge that 2Captcha confirmed it has no
# automated solve for at all, even through a real Scraping Browser session.
# --------------------------------------------------------------------------- #
@check("identify_unsupported_vendor names PerimeterX/DataDome/a bare Cloudflare challenge, and returns None for a solvable widget or a clean page")
def _():
    px_fragment = '<div id="px-captcha">Are you a human?</div>'
    assert captcha_solver.identify_unsupported_vendor(px_fragment) == "perimeterx"
    dd_fragment = '<script src="https://ct.datadome.co/tags.js"></script>'
    assert captcha_solver.identify_unsupported_vendor(dd_fragment) == "datadome"
    cf_fragment = '<title>Just a moment...</title><div class="cf-browser-verification">'
    assert captcha_solver.identify_unsupported_vendor(cf_fragment) == "cloudflare_managed_challenge"
    solvable = '<div class="g-recaptcha" data-sitekey="abc123"></div>'
    assert captcha_solver.identify_unsupported_vendor(solvable) is None
    assert captcha_solver.identify_unsupported_vendor("<html><body>clean page</body></html>") is None


@check("solve_when_blocked reports action='unsupported_vendor' (not the vague 'detected_unidentified_widget') for a real PerimeterX block with zero products")
def _():
    html = '<html><body><div id="px-captcha">Are you a human?</div></body></html>'

    class _FakeClient:
        api_key = "x"

    result = captcha_solver.solve_when_blocked(
        client=_FakeClient(), page_url="https://x", html=html, count_product_links=fp.count_result_cards,
    )
    assert result == {"action": "unsupported_vendor", "vendor": "perimeterx"}

    # A genuinely unidentifiable marker (no known vendor's substring
    # present) must still fall back to the old, honestly-vague action —
    # this must never regress into claiming a vendor it can't actually name.
    unknown_widget_html = '<html><body><div class="g-recaptcha"></div></body></html>'  # no data-sitekey
    result2 = captcha_solver.solve_when_blocked(
        client=_FakeClient(), page_url="https://x", html=unknown_widget_html, count_product_links=fp.count_result_cards,
    )
    assert result2["action"] == "detected_unidentified_widget"


@check("all three engines' _maybe_solve_captcha pass the new 'unsupported_vendor' action through without crashing")
def _():
    import asyncio
    import inspect as _inspect
    import unittest.mock as mock

    class _FakeClient:
        api_key = "x"

    fake_result = {"action": "unsupported_vendor", "vendor": "perimeterx"}
    for mod in (playwright_scraper, selenium_scraper, puppeteer_scraper):
        with mock.patch.object(mod, "solve_when_blocked", return_value=fake_result):
            outcome = mod._maybe_solve_captcha(
                html="<html></html>", url="https://example.invalid", client=_FakeClient(),
                policy="when-blocked", min_score=0.3,
            )
            if _inspect.iscoroutine(outcome):
                outcome = asyncio.run(outcome)
            assert outcome == fake_result, f"{mod.__name__}: _maybe_solve_captcha must pass the action through unchanged"


@check("EVERY function that takes an 'autosolve' parameter actually calls the Captcha.setAutoSolve helper somewhere in its body — playwright/puppeteer only, selenium is exempt (cannot authenticate --cdp-endpoint at all). Ported from shein-scraper 2026-09-22 after a real gap was found there (a product-page scrape function took 'autosolve' but never used it) — this repo's own engines currently have only ONE autosolve-taking function each (no separate product-detail path the way shein/flippa have), so this test is a forward guard against that same class of regression if a second entry point is ever added, not a fix for a bug found here.")
def _():
    import ast as _ast

    HELPER_NAME = "_enable_scraping_browser_auto_solve"
    for path in ("playwright_scraper.py", "puppeteer_scraper.py"):
        src = (ROOT / path).read_text(encoding="utf-8")
        tree = _ast.parse(src, filename=path)
        checked_any = False
        for node in _ast.walk(tree):
            if not isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                continue
            arg_names = {a.arg for a in node.args.args} | {a.arg for a in node.args.kwonlyargs}
            if "autosolve" not in arg_names:
                continue
            checked_any = True
            calls_helper = any(
                isinstance(n, _ast.Call)
                and (
                    (isinstance(n.func, _ast.Name) and n.func.id == HELPER_NAME)
                    or (isinstance(n.func, _ast.Attribute) and n.func.attr == HELPER_NAME)
                )
                for n in _ast.walk(node)
            )
            assert calls_helper, (
                f"{path}: {node.name}() takes an 'autosolve' parameter but never calls "
                f"{HELPER_NAME}() — captcha auto-solve would silently never be armed on "
                f"this page/navigation path when --cdp-endpoint + --solve-captcha are set."
            )
        assert checked_any, f"{path}: expected at least one function with an 'autosolve' parameter (test itself may be stale)"


@check("--cdp-block-retries / --cookies-file are defined on all three engines with matching defaults, and are actually READ (not dead flags)")
def _():
    for mod in (playwright_scraper, selenium_scraper, puppeteer_scraper):
        parser = mod.build_arg_parser()
        actions = {a.dest: a for a in parser._actions}
        assert "cdp_block_retries" in actions, f"{mod.__name__}: missing --cdp-block-retries"
        assert actions["cdp_block_retries"].default == 2
        assert "cookies_file" in actions, f"{mod.__name__}: missing --cookies-file"
        assert actions["cookies_file"].default is None
        src = (ROOT / f"{mod.__name__}.py").read_text(encoding="utf-8")
        assert "args.cdp_block_retries" in src, f"{mod.__name__}: --cdp-block-retries is defined but never read (dead flag)"
        assert "args.cookies_file" in src, f"{mod.__name__}: --cookies-file is defined but never read (dead flag)"


@check("_load_cookies_file validates its JSON shape identically across all three engines (None passthrough, valid array accepted, bad shapes/missing file rejected)")
def _():
    with tempfile.TemporaryDirectory() as d:
        good = Path(d) / "cookies.json"
        good.write_text(json.dumps([{"name": "a", "value": "b", "domain": ".skyscanner.com"}]), encoding="utf-8")
        not_json = Path(d) / "bad.json"
        not_json.write_text("{not valid json", encoding="utf-8")
        not_array = Path(d) / "not_array.json"
        not_array.write_text(json.dumps({"name": "a", "value": "b"}), encoding="utf-8")
        not_dicts = Path(d) / "not_dicts.json"
        not_dicts.write_text(json.dumps(["a", "b"]), encoding="utf-8")

        for mod in (playwright_scraper, selenium_scraper, puppeteer_scraper):
            assert mod._load_cookies_file(None) is None
            loaded = mod._load_cookies_file(str(good))
            assert loaded == [{"name": "a", "value": "b", "domain": ".skyscanner.com"}]
            for bad_path in (str(not_json), str(not_array), str(not_dicts)):
                try:
                    mod._load_cookies_file(bad_path)
                    raise AssertionError(f"{mod.__name__}: {bad_path} should have been rejected")
                except ValueError:
                    pass
            try:
                mod._load_cookies_file(str(Path(d) / "does_not_exist.json"))
                raise AssertionError(f"{mod.__name__}: a missing --cookies-file path should have been rejected")
            except ValueError:
                pass


@check("a malformed --cookies-file is EXIT_BAD_USAGE (2), not an uncaught crash — same class of fix as the malformed --proxy check above")
def _():
    _IMPORT_ERROR_ATTR = {
        "playwright_scraper": "_PLAYWRIGHT_IMPORT_ERROR",
        "selenium_scraper": "_SELENIUM_IMPORT_ERROR",
        "puppeteer_scraper": "_PYPPETEER_IMPORT_ERROR",
    }
    exercised = 0
    with tempfile.TemporaryDirectory() as d:
        bad_cookies = Path(d) / "bad_cookies.json"
        bad_cookies.write_text("{not valid json", encoding="utf-8")
        for mod in (playwright_scraper, selenium_scraper, puppeteer_scraper):
            if getattr(mod, _IMPORT_ERROR_ATTR[mod.__name__], None) is not None:
                continue
            exercised += 1
            out = str(Path(d) / f"out_{mod.__name__}.json")
            args = mod.build_arg_parser().parse_args([
                "--origin", "LHR", "--destination", "JFK", "--depart-date", "2026-10-15",
                "--cookies-file", str(bad_cookies), "--out", out,
            ])
            code = asyncio_run_maybe(mod, args)
            assert code == output_writer.EXIT_BAD_USAGE, (
                f"{mod.__name__}: a malformed --cookies-file must exit {output_writer.EXIT_BAD_USAGE}, got {code}"
            )
            assert not Path(out).exists(), f"{mod.__name__}: a bad --cookies-file run must never write output"
    if exercised == 0:
        # Visible skip: the offline CI job installs no driver;
        # each engine-smoke job runs this same check with its driver and
        # separately asserts that driver imported.
        print("  SKIP engine CLI check: no engine driver installed here (engine-smoke runs it per driver)")


@check("a negative --wait-for-human is EXIT_BAD_USAGE (2) in every installed engine, before any browser starts")
def _():
    _IMPORT_ERROR_ATTR = {
        "playwright_scraper": "_PLAYWRIGHT_IMPORT_ERROR",
        "selenium_scraper": "_SELENIUM_IMPORT_ERROR",
        "puppeteer_scraper": "_PYPPETEER_IMPORT_ERROR",
    }
    exercised = 0
    with tempfile.TemporaryDirectory() as d:
        for mod in (playwright_scraper, selenium_scraper, puppeteer_scraper):
            if getattr(mod, _IMPORT_ERROR_ATTR[mod.__name__], None) is not None:
                continue
            exercised += 1
            out = str(Path(d) / f"out_{mod.__name__}.json")
            args = mod.build_arg_parser().parse_args([
                "--origin", "LHR", "--destination", "JFK", "--depart-date", "2026-10-15",
                "--wait-for-human", "-1", "--out", out,
            ])
            code = asyncio_run_maybe(mod, args)
            assert code == output_writer.EXIT_BAD_USAGE, f"{mod.__name__}: got {code}"
            assert not Path(out).exists()
    if exercised == 0:
        # Visible skip: the offline CI job installs no driver;
        # each engine-smoke job runs this same check with its driver and
        # separately asserts that driver imported.
        print("  SKIP engine CLI check: no engine driver installed here (engine-smoke runs it per driver)")


import batch_scraper


def _batch_args(**kw):
    a = batch_scraper.build_arg_parser().parse_args(["--routes-file", "x.csv"])
    a.launch_chrome = False
    for k, v in kw.items():
        setattr(a, k, v)
    return a


@check("batch_scraper.load_routes: parses optional columns and skips comments; bad files fail with the reason")
def _():
    with tempfile.TemporaryDirectory() as d:
        good = Path(d) / "r.csv"
        good.write_text("# my routes\norigin,destination,depart_date,return_date\n"
                        "LHR,JFK,2026-11-15,\n\nLHR,BCN,2026-12-01,2026-12-08\n", encoding="utf-8")
        routes = batch_scraper.load_routes(str(good))
        assert routes == [{"origin": "LHR", "destination": "JFK", "depart_date": "2026-11-15"},
                          {"origin": "LHR", "destination": "BCN", "depart_date": "2026-12-01", "return_date": "2026-12-08"}]
        for body, reason in [("origin,destination\nLHR,JFK\n", "missing required"),
                             ("origin,destination,depart_date,foo\nLHR,JFK,2026-11-15,1\n", "unknown column"),
                             ("origin,destination,depart_date\nLHR,,2026-11-15\n", "empty destination"),
                             ("origin,destination,depart_date\n", "no routes")]:
            bad = Path(d) / "bad.csv"; bad.write_text(body, encoding="utf-8")
            try:
                batch_scraper.load_routes(str(bad)); raise AssertionError(f"should have failed: {reason}")
            except ValueError as exc:
                assert reason in str(exc), (reason, exc)


@check("batch_scraper fallback: blocked locally → 2Captcha; empty stays empty; no local Chrome → straight to 2Captcha; nothing configured → honest failure")
def _():
    import unittest.mock as mock
    route = {"origin": "LHR", "destination": "JFK", "depart_date": "2026-11-15"}
    sample = json.loads(json.dumps([__import__("dataclasses").asdict(_mk_product("LHRJFK-1"))]))

    def engine(codes):
        calls = []
        def run_engine(argv):
            code = codes[len(calls)]; calls.append(argv)
            if code == output_writer.EXIT_OK:
                Path(argv[argv.index("--out") + 1]).write_text(json.dumps(sample), encoding="utf-8")
            return code
        return run_engine, calls

    with tempfile.TemporaryDirectory() as d, mock.patch.object(batch_scraper, "fallback_configured", return_value=True):
        with mock.patch.object(batch_scraper, "local_cdp_alive", return_value=True):
            fn, calls = engine([output_writer.EXIT_BLOCKED, output_writer.EXIT_OK])
            o, prods = batch_scraper.scrape_route(route, args=_batch_args(), workdir=d, run_engine=fn)
            assert (o.exit_code, o.via, o.rows, len(calls)) == (0, "2captcha", 1, 2)
            assert "--cdp-endpoint" in calls[0] and "--wait-for-human" in calls[0]
            assert "--cdp-endpoint" not in calls[1], "the fallback must use .env's 2Captcha setup, not local Chrome"

            fn, calls = engine([output_writer.EXIT_ZERO_PRODUCTS])
            o, _ = batch_scraper.scrape_route(route, args=_batch_args(), workdir=d, run_engine=fn)
            assert (o.exit_code, len(calls)) == (output_writer.EXIT_ZERO_PRODUCTS, 1), "an empty search is not retried"

            fn, calls = engine([output_writer.EXIT_BLOCKED])
            o, _ = batch_scraper.scrape_route(route, args=_batch_args(fallback=False), workdir=d, run_engine=fn)
            assert (o.exit_code, len(calls)) == (output_writer.EXIT_BLOCKED, 1)

        with mock.patch.object(batch_scraper, "local_cdp_alive", return_value=False):
            fn, calls = engine([output_writer.EXIT_OK])
            o, _ = batch_scraper.scrape_route(route, args=_batch_args(), workdir=d, run_engine=fn)
            assert (o.exit_code, o.via, len(calls)) == (0, "2captcha", 1)
            assert o.attempts[0].get("skipped") == "unreachable"

    with tempfile.TemporaryDirectory() as d, mock.patch.object(batch_scraper, "fallback_configured", return_value=False), \
            mock.patch.object(batch_scraper, "local_cdp_alive", return_value=False):
        fn, calls = engine([])
        o, _ = batch_scraper.scrape_route(route, args=_batch_args(), workdir=d, run_engine=fn)
        assert o.exit_code != output_writer.EXIT_OK and o.rows == 0 and calls == []


@check("batch_scraper → finish_run: ok+empty → 0, ok+blocked → 6 with the failed route numbered, all blocked → 3 and NOTHING written")
def _():
    O = lambda c: batch_scraper.RouteOutcome(route="r", exit_code=c, via="local", rows=0)
    E = output_writer
    with tempfile.TemporaryDirectory() as d:
        def finish(outcomes, rows):
            out = str(Path(d) / f"b{len(list(Path(d).iterdir()))}.json")
            code = output_writer.finish_run(
                products=rows, out_path=out, fmt="json", engine="batch:playwright", url="routes.csv",
                allow_empty=False, started_at=0.0, **batch_scraper.batch_outcome(outcomes, have_rows=bool(rows)))
            return code, out
        one = [_mk_product("LHRJFK-1")]
        assert finish([O(E.EXIT_OK), O(E.EXIT_ZERO_PRODUCTS)], one)[0] == E.EXIT_OK, "an empty route is an answer, not a failure"
        code, out = finish([O(E.EXIT_OK), O(E.EXIT_BLOCKED)], one)
        meta = json.loads(Path(out + ".meta.json").read_text())
        assert code == E.EXIT_PARTIAL and meta["failed_pages"] == [2] and meta["status"] == "partial"
        code, out = finish([O(E.EXIT_BLOCKED), O(E.EXIT_BLOCKED)], [])
        assert code == E.EXIT_BLOCKED and not Path(out).exists() and not Path(out + ".meta.json").exists()
        assert finish([O(E.EXIT_ZERO_PRODUCTS)], [])[0] == E.EXIT_ZERO_PRODUCTS
        assert finish([O(E.EXIT_REMOTE_API_ERROR)], [])[0] == E.EXIT_REMOTE_API_ERROR


def _docker_image_gaps(dockerfile: str, dockerignore: str) -> List[str]:
    """What the image would lack: local modules imported by a COPYed .py but
    not COPYed themselves, and COPYed files that .dockerignore drops (last
    matching pattern wins; `!` re-includes). Needs no Docker."""
    import ast
    import fnmatch
    text = re.sub(r"\\\n", " ", dockerfile)
    copied: List[str] = []
    for line in text.splitlines():
        parts = line.split()
        if parts[:1] == ["COPY"] and len(parts) >= 3:
            copied += [x for x in parts[1:-1] if not x.startswith("--")]
    files = []
    for c in copied:
        path = ROOT / c
        files += [q.relative_to(ROOT).as_posix() for q in path.rglob("*") if q.is_file()] if path.is_dir() else [c]
    patterns = [ln.strip() for ln in dockerignore.splitlines() if ln.strip() and not ln.startswith("#")]

    def ignored(rel: str) -> bool:
        verdict = False
        for pat in patterns:
            neg = pat.startswith("!")
            pat = pat[1:] if neg else pat
            if fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(Path(rel).name, pat) or rel.startswith(pat.rstrip("/") + "/"):
                verdict = not neg
        return verdict

    gaps = [f"{f} (dropped by .dockerignore)" for f in files if ignored(f)]
    local = {q.stem for q in ROOT.glob("*.py")}
    shipped = {Path(f).stem for f in files if f.endswith(".py") and "/" not in f}
    for f in [f for f in files if f.endswith(".py") and "/" not in f]:
        for node in ast.walk(ast.parse((ROOT / f).read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else (
                [node.module] if isinstance(node, ast.ImportFrom) and node.module and not node.level else [])
            gaps += [f"{n} (imported by {f})" for n in names if n.split(".")[0] in local - shipped]
        if "fixtures" in (ROOT / f).read_text(encoding="utf-8") and (ROOT / "fixtures").is_dir() \
                and not any(x.startswith("fixtures/") for x in files):
            gaps.append(f"fixtures/ (read by {f})")
    return sorted(set(gaps))


@check("the Dockerfile's COPY list covers every local import and fixture the build's smoke_test.py needs (and the check can fail)")
def _():
    if not (ROOT / "Dockerfile").exists():
        # Running INSIDE the image (it COPYs no Dockerfile): the build itself
        # is the check there. Keyed on the file's absence, stated loudly.
        print("  SKIP Dockerfile COPY check: no Dockerfile here (running inside the image)")
        return
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    gaps = _docker_image_gaps(dockerfile, dockerignore)
    assert not gaps, f"the image would lack: {gaps}"
    # Controls: the exact two gaps that shipped on 2026-09-29.
    assert any("batch_scraper" in g for g in _docker_image_gaps(dockerfile.replace(" batch_scraper.py", ""), dockerignore))
    assert any("fixtures/" in g for g in _docker_image_gaps(dockerfile, dockerignore.replace("!fixtures/*.json\n", "")))


@check("finish_run: a remote error AFTER rows were gathered is partial (6); with no rows it is 5")
def _():
    with tempfile.TemporaryDirectory() as d:
        row = fp.parse_search_json(_real_fixture(), origin="LHR", destination="JFK", depart_date="2026-11-15").products[:1]
        kw = dict(fmt="json", engine="t", url="u", pages_requested=2, pages_completed=1, failed_pages=None,
                  blocked=False, remote_api_error=True, allow_empty=False, started_at=0.0)
        assert output_writer.finish_run(products=row, out_path=str(Path(d) / "a.json"), **kw) == output_writer.EXIT_PARTIAL
        assert output_writer.finish_run(products=[], out_path=str(Path(d) / "b.json"), **kw) == output_writer.EXIT_REMOTE_API_ERROR
        assert not Path(d, "b.json").exists()


@check("SKYSCANNER_URL from .env/the environment does not override an explicit route; _mask prints no part of a value")
def _():
    import os
    import unittest.mock as mock
    with tempfile.TemporaryDirectory() as d:
        envf = Path(d) / ".env"
        envf.write_text("SKYSCANNER_URL=https://www.skyscanner.com/transport/flights/aaa/bbb/261201/\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SKYSCANNER_URL", None)
            routed = env_config.apply_env(playwright_scraper.build_arg_parser().parse_args(
                ["--origin", "LHR", "--destination", "JFK", "--depart-date", "2026-11-15"]), dotenv_path=str(envf))
            assert routed.url is None, "an explicit route must not be replaced by a saved URL"
            bare = env_config.apply_env(playwright_scraper.build_arg_parser().parse_args([]), dotenv_path=str(envf))
            assert bare.url and "aaa/bbb" in bare.url, "with no route given, SKYSCANNER_URL still applies"
    secret = "abcdef" + "0123456789" * 3
    masked = env_config._mask(secret)
    assert secret[:2] not in masked and secret[-2:] not in masked and str(len(secret)) in masked, masked


_SHARED = ("flight_parser", "captcha_solver", "output_writer", "env_config", "proxy_pool",
           "fingerprint_client", "scraper_api_client", "playwright_scraper")
_CALLERS = ("playwright_scraper.py", "puppeteer_scraper.py", "selenium_scraper.py", "batch_scraper.py")


def _shared_call_mismatches(source: str, filename: str) -> tuple:
    """Bind every call into a shared module against
    the callee's REAL signature. Returns (bound_count, mismatches). A name
    bound anywhere in the file shadows a same-named module alias (the one
    rule — `proxy_pool` is also a parameter)."""
    import ast
    import importlib
    import inspect
    tree = ast.parse(source)
    aliases, direct = {}, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name in _SHARED:
                    aliases[a.asname or a.name] = a.name
        elif isinstance(node, ast.ImportFrom) and node.module in _SHARED and not node.level:
            for a in node.names:
                direct[a.asname or a.name] = (node.module, a.name)
    bound = {n.arg for n in ast.walk(tree) if isinstance(n, ast.arg)}
    bound |= {t.id for n in ast.walk(tree) if isinstance(n, (ast.Assign, ast.AnnAssign, ast.For, ast.With, ast.NamedExpr))
              for t in ast.walk(n) if isinstance(t, ast.Name) and isinstance(t.ctx, ast.Store)}
    count, bad = 0, []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        target = None
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in aliases and f.value.id not in bound:
            target = (aliases[f.value.id], f.attr)
        elif isinstance(f, ast.Name) and f.id in direct and f.id not in bound:
            target = direct[f.id]
        if not target:
            continue
        obj = getattr(importlib.import_module(target[0]), target[1], None)
        if obj is None:
            bad.append(f"{filename}:{node.lineno}: {target[0]}.{target[1]} does not exist")
            continue
        if not callable(obj) or isinstance(obj, type) and not hasattr(obj, "__init__"):
            continue
        if any(isinstance(a, ast.Starred) for a in node.args) or any(k.arg is None for k in node.keywords):
            continue
        try:
            sig = inspect.signature(obj)
        except (TypeError, ValueError):
            continue
        try:
            sig.bind(*([None] * len(node.args)), **{k.arg: None for k in node.keywords})
            count += 1
        except TypeError as exc:
            bad.append(f"{filename}:{node.lineno}: {target[0]}.{target[1]}(...) — {exc}")
    return count, bad


@check("every call into a shared module (engines + batch_scraper) binds against the callee's real signature, with a control")
def _():
    total = 0
    for name in _CALLERS:
        n, bad = _shared_call_mismatches((ROOT / name).read_text(encoding="utf-8"), name)
        assert not bad, bad
        total += n
    assert total > 40, f"only {total} calls bound — the walk is not seeing the engines' calls"
    control = "import flight_parser as fp\nfp.search_meta(1, 2, 3)\nfp.combine_results(a=1)\n"
    _, bad = _shared_call_mismatches(control, "control.py")
    assert len(bad) == 2, f"the control's two bad calls must both be reported: {bad}"


def _dead_statements(source: str, filename: str) -> List[str]:
    """A statement after return/raise/break/continue in the
    same block (it caught a lost `def` line six times in the family)."""
    import ast
    out = []
    for node in ast.walk(ast.parse(source)):
        for field in ("body", "orelse", "finalbody", "handlers"):
            block = getattr(node, field, None)
            if not isinstance(block, list):
                continue
            for i, stmt in enumerate(block[:-1]):
                if isinstance(stmt, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
                    out.append(f"{filename}:{block[i + 1].lineno}: unreachable after line {stmt.lineno}")
    return out


@check("no statement follows a return/raise/break/continue in the same block, in any shipped .py, with a control")
def _():
    found = []
    for path in sorted(ROOT.glob("*.py")):
        found += _dead_statements(path.read_text(encoding="utf-8"), path.name)
    assert not found, found
    assert _dead_statements("def f():\n    return 1\n    x = 2\n", "control.py"), "the control must be reported"


def _readme_itinerary_counts(text: str) -> set:
    nums = set()
    for m in re.finditer(r"\b(\d{2,5})(?:\s*[–-]\s*(\d{2,5}))?\s+itineraries", text):
        nums.update(int(x) for x in m.groups() if x)
    for m in re.finditer(r"\b(\d{2,5}) of (\d{2,5})\b", text):
        nums.update(int(x) for x in m.groups())
    return nums


@check("every itinerary count README states comes from an artefact (captures/, the fixture, the sample), with a control")
def _():
    if not (ROOT / "README.md").exists():
        print("  SKIP README-number check: no README.md here (running inside the image)")
        return
    known = set()
    for f in (ROOT / "captures").glob("*.json"):
        m = json.loads(f.read_text(encoding="utf-8"))
        for k in ("product_count", "itineraries_available", "itineraries"):
            if isinstance(m.get(k), int):
                known.add(m[k])
    known.add(373)  # the fixture's source response, stated in its _note
    assert "373" in (ROOT / "fixtures" / "web_unified_search_lhr_jfk_trimmed.json").read_text(encoding="utf-8")
    assert len(known) >= 5, f"captures/ looks empty: {known}"
    if not (ROOT / "README.md").exists():
        # Inside the Docker image (no README, no captures/): keyed on the whole
        # input being absent, never on one file inside it.
        print("  SKIP README-number check: no README.md here (running inside the image)")
        return
    claimed = _readme_itinerary_counts((ROOT / "README.md").read_text(encoding="utf-8"))
    assert claimed, "found no itinerary counts in README — the pattern stopped matching"
    stray = sorted(claimed - known)
    assert not stray, f"README states itinerary counts with no artefact behind them: {stray} (known: {sorted(known)})"
    assert _readme_itinerary_counts("we got 4242 itineraries") - known == {4242}, "the control must be reported"


# --------------------------------------------------------------------------- #
# Checks added with the 2026-10-14 audit fixes. Each one was controlled by
# planting the fault it names and watching this suite go red on it.
# --------------------------------------------------------------------------- #
def _one_row(**over):
    row = fp.parse_search_json(_real_fixture(), origin="LHR", destination="JFK", depart_date="2026-11-15").products[0]
    for k, v in over.items():
        setattr(row, k, v)
    return row


_FINISH_KW = dict(engine="t", url="u", pages_requested=1, pages_completed=1, failed_pages=None,
                  blocked=False, remote_api_error=False, allow_empty=False, started_at=0.0)


@check("atomic writes: a failed rewrite leaves the previous output and sidecar intact and no temp file behind")
def _():
    import unittest.mock as mock
    with tempfile.TemporaryDirectory() as d:
        out = str(Path(d) / "out.json")
        assert output_writer.finish_run(products=[_one_row()], out_path=out, fmt="json", **_FINISH_KW) == 0
        good, good_meta = Path(out).read_bytes(), Path(out + ".meta.json").read_bytes()
        assert len(good) > 100
        with mock.patch.object(output_writer.json, "dump", side_effect=OSError("disk full")):
            try:
                output_writer.finish_run(products=[_one_row()], out_path=out, fmt="json", **_FINISH_KW)
                raise AssertionError("the planted write failure did not raise")
            except OSError:
                pass
        assert Path(out).read_bytes() == good, "a failed rewrite truncated the previous good output"
        assert Path(out + ".meta.json").read_bytes() == good_meta
        with mock.patch.object(output_writer.json, "dumps", side_effect=OSError("disk full")):
            try:
                output_writer.write_meta(out, status="complete", stop_reason="complete", engine="t", url="u",
                                         pages_requested=1, pages_completed=1, product_count=1, started_at=0.0)
                raise AssertionError("the planted sidecar failure did not raise")
            except OSError:
                pass
        assert Path(out + ".meta.json").read_bytes() == good_meta, "a failed sidecar rewrite truncated it"
        leftovers = [p.name for p in Path(d).iterdir() if p.name.endswith(".tmp")]
        assert not leftovers, leftovers


@check("atomic writes: a new file gets 0o666 & ~umask (022, 002, 077); an existing file keeps its own mode")
def _():
    if os.name != "posix":
        return
    with tempfile.TemporaryDirectory() as d:
        for umask, want in ((0o022, 0o644), (0o002, 0o664), (0o077, 0o600)):
            old = os.umask(umask)
            try:
                for fmt in ("json", "csv"):
                    out = Path(d) / f"new_{umask:o}.{fmt}"
                    output_writer.write_output([_one_row()], str(out), fmt)
                    got = out.stat().st_mode & 0o777
                    assert got == want, f"umask {umask:o}, {fmt}: mode {got:o}, expected {want:o}"
                output_writer.write_meta(str(Path(d) / f"m_{umask:o}"), status="complete", stop_reason="c",
                                         engine="t", url="u", pages_requested=1, pages_completed=1,
                                         product_count=1, started_at=0.0)
                got = Path(d, f"m_{umask:o}.meta.json").stat().st_mode & 0o777
                assert got == want, f"sidecar under umask {umask:o}: {got:o}"
            finally:
                os.umask(old)
        kept = Path(d) / "kept.json"
        kept.write_text("[]", encoding="utf-8")
        os.chmod(kept, 0o640)
        output_writer.write_json([_one_row()], str(kept))
        assert kept.stat().st_mode & 0o777 == 0o640, "an existing file's mode was not kept"


@check("CSV formula guard: a formula-shaped text cell gets a leading apostrophe in CSV only; numbers and JSON untouched; the sidecar counts it under the caller's extra")
def _():
    with tempfile.TemporaryDirectory() as d:
        row = _one_row(title='=HYPERLINK("http://x")', brand="@SUM(A1)", price=-5.0)
        out = str(Path(d) / "o.csv")
        assert output_writer.finish_run(products=[row], out_path=out, fmt="csv",
                                        extra_meta={"itineraries_available": 1}, **_FINISH_KW) == 0
        with open(out, newline="", encoding="utf-8") as f:
            cells = list(csv.DictReader(f))[0]
        assert cells["title"] == "'" + '=HYPERLINK("http://x")', cells["title"]
        assert cells["brand"] == "'@SUM(A1)", cells["brand"]
        assert cells["price"] == "-5.0", f"a negative NUMBER must stay numeric, got {cells['price']!r}"
        meta = json.loads(Path(out + ".meta.json").read_text(encoding="utf-8"))
        assert meta["csv_cells_escaped"] == 2, meta.get("csv_cells_escaped")
        # The caller's own value wins over the housekeeping count.
        output_writer.finish_run(products=[row], out_path=out, fmt="csv",
                                 extra_meta={"csv_cells_escaped": "site"}, **_FINISH_KW)
        assert json.loads(Path(out + ".meta.json").read_text(encoding="utf-8"))["csv_cells_escaped"] == "site"
        js = str(Path(d) / "o.json")
        output_writer.finish_run(products=[row], out_path=js, fmt="json", **_FINISH_KW)
        assert json.loads(Path(js).read_text(encoding="utf-8"))[0]["title"] == '=HYPERLINK("http://x")'
        assert "csv_cells_escaped" not in json.loads(Path(js + ".meta.json").read_text(encoding="utf-8"))


@check("a served search whose API states itineraries but parses to zero rows is parser_found_nothing (exit 5, nothing written), not an empty search (4)")
def _():
    with tempfile.TemporaryDirectory() as d:
        out = str(Path(d) / "p.json")
        code = output_writer.finish_run(products=[], out_path=out, fmt="json",
                                        extra_meta={"itineraries_available": 373}, **_FINISH_KW)
        assert code == output_writer.EXIT_REMOTE_API_ERROR, f"got exit {code}"
        assert not Path(out).exists() and not Path(out + ".meta.json").exists()
        out2 = str(Path(d) / "p2.json")
        output_writer.finish_run(products=[], out_path=out2, fmt="json", rows_stated=373,
                                 **{**_FINISH_KW, "allow_empty": True})
        meta = json.loads(Path(out2 + ".meta.json").read_text(encoding="utf-8"))
        assert meta["status"] == "parser_found_nothing" and meta["stop_reason"] == "parser_found_nothing", meta
        # The site stating nothing (or zero) is still a genuine empty search.
        for stated in (None, 0):
            assert output_writer.finish_run(products=[], out_path=out, fmt="json",
                                            extra_meta={"itineraries_available": stated},
                                            **_FINISH_KW) == output_writer.EXIT_ZERO_PRODUCTS
        # Blocked still wins: a challenge is not a parser failure.
        assert output_writer.finish_run(products=[], out_path=out, fmt="json", rows_stated=373,
                                        **{**_FINISH_KW, "blocked": True}) == output_writer.EXIT_BLOCKED


@check("a browser run whose search API never answered (0 responses, zero rows) is content not obtained (exit 5, search_api_not_received), not an empty search (4)")
def _():
    import flight_parser as fp
    with tempfile.TemporaryDirectory() as d:
        out = str(Path(d) / "s.json")
        # The engines pass fp.search_meta(...) as extra_meta; build it the same way.
        unanswered = fp.search_meta(fp.SearchApiCapture(), collected=0, max_results=1000)
        assert unanswered["search_api_answered"] == 0, unanswered
        code = output_writer.finish_run(products=[], out_path=out, fmt="json",
                                        extra_meta=unanswered, **_FINISH_KW)
        assert code == output_writer.EXIT_REMOTE_API_ERROR, f"got exit {code}"
        assert not Path(out).exists() and not Path(out + ".meta.json").exists()
        output_writer.finish_run(products=[], out_path=out, fmt="json", extra_meta=unanswered,
                                 **{**_FINISH_KW, "allow_empty": True})
        meta = json.loads(Path(out + ".meta.json").read_text(encoding="utf-8"))
        assert meta["status"] == "failed" and meta["stop_reason"] == "search_api_not_received", meta
        # The API answered "complete" with no itineraries: a genuine empty search.
        # That answer carries no itinerary list, so it is not kept as a
        # payload, but it still counts as an answer.
        cap = fp.SearchApiCapture()
        assert not cap.add(json.dumps({"context": {"status": "complete"}, "itineraries": {"results": []}}))
        assert not cap.add("<html>not an answer</html>")
        answered = fp.search_meta(cap, collected=0, max_results=1000)
        assert answered["search_api_answered"] == 1 and answered["search_api_responses"] == 0, answered
        assert output_writer.finish_run(products=[], out_path=out, fmt="json", extra_meta=answered,
                                        **_FINISH_KW) == output_writer.EXIT_ZERO_PRODUCTS
        # No search stats at all (the Scraper API path cannot see the XHR): unchanged.
        assert output_writer.finish_run(products=[], out_path=out, fmt="json",
                                        **_FINISH_KW) == output_writer.EXIT_ZERO_PRODUCTS
        # Blocked still wins over an unanswered search.
        assert output_writer.finish_run(products=[], out_path=out, fmt="json", extra_meta=unanswered,
                                        **{**_FINISH_KW, "blocked": True}) == output_writer.EXIT_BLOCKED


@check("every engine rejects a negative --retries/--retry-delay/--scroll-delay/--proxy-block-retries/--cdp-block-retries with an argparse error naming the flag; --retries 0 stays legal")
def _():
    import contextlib
    import io
    flags = (("--retries", "-1"), ("--retry-delay", "-1"), ("--scroll-delay", "-0.5"),
             ("--proxy-block-retries", "-1"), ("--cdp-block-retries", "-1"))
    for mod in (playwright_scraper, selenium_scraper, puppeteer_scraper):
        parser = mod.build_arg_parser()
        for flag, value in flags:
            err = io.StringIO()
            try:
                with contextlib.redirect_stderr(err):
                    parser.parse_args(["--url", "https://www.skyscanner.com/x", flag, value])
                raise AssertionError(f"{mod.__name__}: {flag} {value} was accepted")
            except SystemExit as exc:
                assert exc.code == 2, f"{mod.__name__}: {flag} exit {exc.code}"
            line = [ln for ln in err.getvalue().splitlines() if "error:" in ln]
            assert line and flag in line[0], f"{mod.__name__}: no error line naming {flag}: {err.getvalue()!r}"
        assert parser.parse_args(["--url", "https://www.skyscanner.com/x", "--retries", "0"]).retries == 0


@check("repo_scan: an untracked file is scanned, a virtualenv (pyvenv.cfg, any name) is skipped, and a private citation is found anywhere, CHANGELOG included")
def _():
    import shutil
    import subprocess
    import repo_scan
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "c.md").write_text("See " + "CLAUDE" + ".md for this.\n", encoding="utf-8")
        (root / "CHANGELOG.md").write_text("- fixed (" + "§" + "8)\n", encoding="utf-8")
        (root / "ok.md").write_text("Nothing private here; 2 + 2 = 4.\n", encoding="utf-8")
        w = repo_scan.wording_findings(sorted(root.iterdir()), root)
        assert any(x.startswith("c.md") for x in w), w
        assert any(x.startswith("CHANGELOG.md") for x in w), w
        assert not any(x.startswith("ok.md") for x in w), w
    if shutil.which("git") is None:
        return  # e.g. inside the Docker image: no git, the rglob fallback is used
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        (root / "tracked.py").write_text("x = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "tracked.py"], cwd=root, check=True)
        (root / "untracked.py").write_text("K = '" + "0123456789abcdef" * 2 + "'\n", encoding="utf-8")
        venv = root / "myenv"
        (venv / "lib").mkdir(parents=True)
        (venv / "pyvenv.cfg").write_text("home = /usr\n", encoding="utf-8")
        (venv / "lib" / "vendored.py").write_text("H = '" + "fedcba9876543210" * 2 + "'\n", encoding="utf-8")
        files = repo_scan.shipped_files(root)
        names = sorted(p.relative_to(root).as_posix() for p in files)
        assert "untracked.py" in names, f"an untracked file was not scanned: {names}"
        assert not any(n.startswith("myenv/") for n in names), f"a virtualenv was walked into: {names}"
        assert any(x.startswith("untracked.py") for x in repo_scan.credential_findings(files, root))


# --------------------------------------------------------------------------- #
# Proxy traffic savers: the pre-check before any browser, media blocking
# through a local proxy. Everything here stays on 127.0.0.1.
# --------------------------------------------------------------------------- #
_SAVERS_URL = "https://www.skyscanner.com/transport/flights/lhr/jfk/261115/"
_SAVERS_SECRET = "s3cret-Pw-not-real"  # scan: fake-credential


class _StubProxy:
    """A one-port HTTP proxy on 127.0.0.1 that answers every request with a
    fixed status and records the request heads it received."""

    def __init__(self, status):
        import socket
        import threading
        self.status, self.heads = status, []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                self.heads.append(data.decode("latin-1"))
                reason = {407: "Proxy Authentication Required",
                          402: "Payment Required", 200: "OK"}.get(self.status, "X")
                conn.sendall(f"HTTP/1.1 {self.status} {reason}\r\n"
                             "Content-Length: 0\r\nConnection: close\r\n\r\n".encode())

    def proxy(self, secret=_SAVERS_SECRET):
        return proxy_pool.Proxy(host="127.0.0.1", port=self.port,
                                login="user-zone-x", password=secret)

    def line(self, secret=_SAVERS_SECRET):
        # host:port:login:password — no line here looks like a credentialled URL.
        return "127.0.0.1:" + str(self.port) + ":user-zone-x:" + secret

    def close(self):
        self.sock.close()


def _closed_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class _Captured:
    """stdout plus every log record, as one string."""

    def __enter__(self):
        import contextlib
        import io
        import logging
        self.buf = io.StringIO()
        self._handler = logging.StreamHandler(self.buf)
        logging.getLogger().addHandler(self._handler)
        self._redirect = contextlib.redirect_stdout(self.buf)
        self._redirect.__enter__()
        return self

    def __exit__(self, *exc):
        import logging
        self._redirect.__exit__(*exc)
        logging.getLogger().removeHandler(self._handler)
        return False

    def text(self):
        return self.buf.getvalue()


def _pool(*proxies):
    return proxy_pool.ProxyPool(list(proxies))


@check("proxy pre-check: a 407 is auth_failed and fatal, sent as ONE CONNECT with the credential, and the message names SKYSCANNER_PROXY without printing it")
def _():
    import proxy_check
    stub = _StubProxy(407)
    try:
        res = proxy_check.precheck(proxy_check.proxy_url(stub.proxy()), _SAVERS_URL, timeout=5)
        assert res.outcome == "auth_failed" and res.fatal, res
        assert res.stop_reason == "proxy_auth_failed", res.stop_reason
        assert len(stub.heads) == 1, stub.heads
        head = stub.heads[0]
        assert head.startswith("CONNECT www.skyscanner.com:443 "), head[:60]
        assert "Proxy-Authorization: Basic " in head
        with _Captured() as cap:
            gated = proxy_check.gate(_pool(stub.proxy()), _SAVERS_URL, timeout=5)
        text = cap.text()
        assert gated is not None and gated.fatal, "gate() must return the fatal check on a 407"
        assert "SKYSCANNER_PROXY" in text and "refused the credential" in text, text
        assert "traffic balance is exhausted" in text, text
        assert _SAVERS_SECRET not in text and "user-zone-x" not in text, "credential printed"
    finally:
        stub.close()


@check("proxy pre-check: a 402 is balance_exhausted and fatal, message says traffic/balance exhausted")
def _():
    import proxy_check
    stub = _StubProxy(402)
    try:
        url = proxy_check.proxy_url(stub.proxy())
        res = proxy_check.precheck(url, _SAVERS_URL, timeout=5)
        assert res.outcome == "balance_exhausted" and res.fatal, res
        assert res.stop_reason == "proxy_balance_exhausted"
        msg = proxy_check.failure_message(res, url)
        assert "traffic/balance exhausted" in msg and _SAVERS_SECRET not in msg, msg
    finally:
        stub.close()


@check("proxy pre-check: a plain-http target is one HEAD for its robots.txt; a dead proxy is a transport error and NOT fatal; no pool, no check")
def _():
    import proxy_check
    stub = _StubProxy(200)
    try:
        res = proxy_check.precheck(proxy_check.proxy_url(stub.proxy()), "http://127.0.0.1:9/x", timeout=5)
        assert res.outcome == "ok" and not res.fatal, res
        assert stub.heads[-1].startswith("HEAD http://127.0.0.1:9/robots.txt "), stub.heads
    finally:
        stub.close()
    dead = proxy_pool.Proxy(host="127.0.0.1", port=_closed_port(), login="u", password=_SAVERS_SECRET)
    res = proxy_check.precheck(proxy_check.proxy_url(dead), _SAVERS_URL, timeout=5)
    assert res.outcome == "transport_error" and not res.fatal, res
    with _Captured() as cap:
        assert proxy_check.gate(_pool(dead), _SAVERS_URL, timeout=5) is None
    assert _SAVERS_SECRET not in cap.text()
    assert proxy_check.gate(None, _SAVERS_URL) is None
    assert proxy_check.precheck("socks5://127.0.0.1:1", _SAVERS_URL).outcome == "skipped"


@check("proxy pre-check: a password with # or ? reaches the proxy exactly as the browser would send it")
def _():
    import base64
    import proxy_check
    stub = _StubProxy(407)
    try:
        odd = "p#a?ss%" + _SAVERS_SECRET
        proxy_check.precheck(proxy_check.proxy_url(stub.proxy(odd)), _SAVERS_URL, timeout=5)
        token = stub.heads[-1].split("Proxy-Authorization: Basic ")[1].split("\r\n")[0]
        assert base64.b64decode(token).decode() == "user-zone-x:" + odd
    finally:
        stub.close()


@check("finish_without_fetch: exit 5, attempt sidecar says failed/proxy_auth_failed, previous output and .meta.json untouched")
def _():
    with tempfile.TemporaryDirectory() as td:
        out = str(Path(td) / "out.json")
        Path(out).write_text("[1]")
        Path(out + ".meta.json").write_text("{}")
        with _Captured():
            rc = output_writer.finish_without_fetch(
                out, stop_reason="proxy_auth_failed", engine="playwright",
                url=_SAVERS_URL, pages_requested=20, started_at=0.0)
        meta = json.loads(Path(out + ".latest_attempt.meta.json").read_text())
        assert rc == 5, rc
        assert meta["status"] == "failed" and meta["stop_reason"] == "proxy_auth_failed", meta
        assert meta["pages_completed"] == 0 and meta["product_count"] == 0, meta
        assert Path(out).read_text() == "[1]" and Path(out + ".meta.json").read_text() == "{}"


@check("media blocking: decision table (local proxy, --load-media, env 0, no proxy, CDP, forced), flags exclusive, --block-media hidden, env key mapped")
def _():
    import argparse
    import contextlib
    import io
    import proxy_check
    pool = _pool(proxy_pool.Proxy(host="127.0.0.1", port=1))
    ns = argparse.Namespace
    default = proxy_check.BLOCK_MEDIA_BY_DEFAULT
    assert proxy_check.block_media(ns(load_media=None, block_media=False), pool, False) is default
    assert not proxy_check.block_media(ns(load_media=None, block_media=False), None, False)
    assert not proxy_check.block_media(ns(load_media=None, block_media=True), pool, True)
    assert not proxy_check.block_media(ns(load_media=True, block_media=False), pool, False)
    assert not proxy_check.block_media(ns(load_media="1", block_media=False), pool, False)
    assert proxy_check.block_media(ns(load_media="0", block_media=False), pool, False) is default
    assert proxy_check.block_media(ns(load_media=None, block_media=True), None, False)
    parser = argparse.ArgumentParser()
    proxy_check.add_media_flags(parser)
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            parser.parse_args(["--load-media", "--block-media"])
        raise AssertionError("--load-media and --block-media must be mutually exclusive")
    except SystemExit:
        pass
    helptext = parser.format_help()
    assert "--load-media" in helptext
    assert ("--block-media" in helptext) is (not default), "--block-media is public only when media loads by default"
    assert env_config.ENV_KEYS.get(proxy_check.LOAD_MEDIA_ENV) == "load_media"
    # apply_env fills only a None destination: the env var must reach --load-media.
    args = parser.parse_args([])
    import os
    from unittest import mock
    with mock.patch.dict(os.environ, {proxy_check.LOAD_MEDIA_ENV: "1"}), \
            tempfile.TemporaryDirectory() as td:
        env_config.apply_env(args, dotenv_path=str(Path(td) / "none.env"))
    assert args.load_media == "1", args.load_media


@check("media blocking: Playwright route aborts image/media/font only; pyppeteer Fetch pauses only Image/Media/Font and fails them; Selenium blocks media URLs only")
def _():
    import asyncio
    import re
    from unittest import mock
    import proxy_check

    ctx = mock.MagicMock()
    ctx.route = mock.AsyncMock()

    class _Route:
        def __init__(self, rtype):
            self.request = mock.MagicMock(resource_type=rtype)
            self.verdict = None

        async def abort(self):
            self.verdict = "abort"

        async def continue_(self):
            self.verdict = "continue"

    async def _drive_playwright():
        await proxy_check.install_playwright(ctx)
        pattern, handler = ctx.route.await_args[0]
        assert pattern == "**/*", pattern
        out = {}
        for rtype in ("image", "media", "font", "document", "script", "xhr", "fetch", "stylesheet"):
            r = _Route(rtype)
            await handler(r)
            out[rtype] = r.verdict
        return out

    with _Captured():
        verdicts = asyncio.run(_drive_playwright())
    blocked = {"image", "media", "font"}
    assert all(verdicts[t] == "abort" for t in blocked), verdicts
    assert all(v == "continue" for t, v in verdicts.items() if t not in blocked), verdicts

    cdp = mock.MagicMock()
    cdp.send = mock.AsyncMock()
    page = mock.MagicMock()
    page.target.createCDPSession = mock.AsyncMock(return_value=cdp)

    async def _drive_pyppeteer():
        await proxy_check.install_pyppeteer(page)
        event, on_paused = cdp.on.call_args[0]
        assert event == "Fetch.requestPaused", event
        on_paused({"requestId": "r1", "resourceType": "Image"})
        await asyncio.sleep(0)

    with _Captured():
        asyncio.run(_drive_pyppeteer())
    calls = [c[0] for c in cdp.send.await_args_list]
    enable = next(c[1] for c in calls if c[0] == "Fetch.enable")
    assert sorted(pt["resourceType"] for pt in enable["patterns"]) == ["Font", "Image", "Media"], enable
    assert ("Fetch.failRequest", {"requestId": "r1", "errorReason": "BlockedByClient"}) in calls, calls

    driver = mock.MagicMock()
    with _Captured():
        assert proxy_check.install_selenium(driver) is True
    sent = {c[0][0]: c[0][1] for c in driver.execute_cdp_cmd.call_args_list}
    urls = sent["Network.setBlockedURLs"]["urls"]
    assert "*.png" in urls and "*.woff2" in urls and "*.mp4?*" in urls, urls
    assert not [u for u in urls if re.search(r"\.(html?|js|json|css)\b", u)], urls
    broken = mock.MagicMock()
    broken.execute_cdp_cmd.side_effect = RuntimeError("no CDP")
    with _Captured():
        assert proxy_check.install_selenium(broken) is False


_SAVERS_ENGINE_ERR = {"playwright_scraper": "_PLAYWRIGHT_IMPORT_ERROR",
                      "selenium_scraper": "_SELENIUM_IMPORT_ERROR",
                      "puppeteer_scraper": "_PYPPETEER_IMPORT_ERROR"}
# What each engine would call to start a browser; patched to record a launch.
_SAVERS_LAUNCHER = {"playwright_scraper": "async_playwright",
                    "selenium_scraper": "_build_driver",
                    "puppeteer_scraper": "_launch"}


def _savers_engines():
    return [m for m in (playwright_scraper, selenium_scraper, puppeteer_scraper)
            if getattr(m, _SAVERS_ENGINE_ERR[m.__name__], None) is None]


def _savers_args(mod, out, *extra):
    return mod.build_arg_parser().parse_args(
        ["--origin", "LHR", "--destination", "JFK", "--depart-date", "2026-11-15",
         "--out", out, "--retries", "0", "--retry-delay", "0"] + list(extra))


@check("each installed engine: a 407 from the proxy exits 5 WITHOUT starting a browser, writes the attempt sidecar, no output, credential never logged")
def _():
    from unittest import mock
    engines = _savers_engines()
    if not engines:
        print("  SKIP proxy pre-check driving: no engine driver installed here (engine-smoke runs it per driver)")
        return
    for mod in engines:
        stub = _StubProxy(407)
        launched = []
        try:
            with tempfile.TemporaryDirectory() as td:
                out = str(Path(td) / "out.json")
                args = _savers_args(mod, out, "--proxy", stub.line())
                with mock.patch.object(mod, _SAVERS_LAUNCHER[mod.__name__],
                                       side_effect=lambda *a, **k: launched.append(1)), \
                        _Captured() as cap:
                    try:
                        rc = asyncio_run_maybe(mod, args)
                    except Exception as exc:  # fail BY NAME, not as a crash
                        rc = f"raised {type(exc).__name__}"
                side = Path(out + ".latest_attempt.meta.json")
                meta = json.loads(side.read_text()) if side.exists() else {}
                wrote = Path(out).exists() or Path(out + ".meta.json").exists()
        finally:
            stub.close()
        name = mod.__name__
        assert rc == 5 and not launched, f"{name}: a 407 must exit 5 without a browser (rc={rc}, launched={len(launched)})"
        assert meta.get("status") == "failed" and meta.get("stop_reason") == "proxy_auth_failed", f"{name}: sidecar {meta}"
        assert not wrote, f"{name}: a refused proxy must write no output"
        assert _SAVERS_SECRET not in cap.text(), f"{name}: credential reached the log"


def _savers_installed_blocking(mod, args, proxy):
    """Drive the engine's scrape_search on fakes far enough to open its page,
    then fail navigation. True if media blocking was installed."""
    from unittest import mock
    pool = _pool(proxy) if proxy else None
    name = mod.__name__
    nav_error = RuntimeError("stub navigation stops here")
    if name == "playwright_scraper":
        ctx = mock.MagicMock()
        for attr in ("route", "add_init_script", "add_cookies", "new_page", "close"):
            setattr(ctx, attr, mock.AsyncMock())
        page = mock.MagicMock()
        page.goto = mock.AsyncMock(side_effect=nav_error)
        for attr in ("close", "content", "wait_for_timeout", "evaluate"):
            setattr(page, attr, mock.AsyncMock())
        ctx.new_page.return_value = page
        browser = mock.MagicMock(contexts=[])
        browser.new_context = mock.AsyncMock(return_value=ctx)
        import asyncio
        try:
            asyncio.run(mod.scrape_search(args=args, start_url=_SAVERS_URL, browser=browser,
                                          proxy_pool=pool, client=None, autosolve=False,
                                          user_agent=None, stats={}))
        except Exception:
            pass
        return ctx.route.await_count > 0
    if name == "puppeteer_scraper":
        cdp = mock.MagicMock()
        cdp.send = mock.AsyncMock()
        page = mock.MagicMock()
        page.target.createCDPSession = mock.AsyncMock(return_value=cdp)
        page.goto = mock.AsyncMock(side_effect=nav_error)
        for attr in ("evaluateOnNewDocument", "setUserAgent", "authenticate", "setCookie",
                     "close", "content", "evaluate", "setViewport"):
            setattr(page, attr, mock.AsyncMock())
        browser = mock.MagicMock()
        browser.newPage = mock.AsyncMock(return_value=page)
        browser.close = mock.AsyncMock()

        async def fake_launch(**kw):
            return browser
        import asyncio
        with mock.patch.object(mod, "_launch", fake_launch):
            try:
                asyncio.run(mod.scrape_search(args=args, start_url=_SAVERS_URL, proxy_pool=pool,
                                              client=None, autosolve=False, user_agent=None, stats={}))
            except Exception:
                pass
        return any(c[0][0] == "Fetch.enable" for c in cdp.send.await_args_list)
    driver = mock.MagicMock()
    driver.get.side_effect = nav_error
    with mock.patch.object(mod, "_build_driver", return_value=driver):
        try:
            mod.scrape_search(args=args, start_url=_SAVERS_URL, proxy_pool=pool,
                              client=None, user_agent=None, stats={})
        except Exception:
            pass
    return any(c[0][0] == "Network.setBlockedURLs" for c in driver.execute_cdp_cmd.call_args_list)


@check("each installed engine: media blocking is installed through a local proxy per the site default, never with --load-media or without a proxy, and when forced")
def _():
    import proxy_check
    engines = _savers_engines()
    if not engines:
        print("  SKIP media blocking driving: no engine driver installed here (engine-smoke runs it per driver)")
        return
    proxy = proxy_pool.Proxy(host="127.0.0.1", port=1)
    for mod in engines:
        for label, use_proxy, extra, want in (
                ("through a proxy", True, (), proxy_check.BLOCK_MEDIA_BY_DEFAULT),
                ("with --load-media", True, ("--load-media",), False),
                ("without a proxy", False, (), False),
                ("forced, no proxy", False, ("--block-media",), True)):
            with tempfile.TemporaryDirectory() as td, _Captured():
                args = _savers_args(mod, str(Path(td) / "o.json"), *extra)
                got = _savers_installed_blocking(mod, args, proxy if use_proxy else None)
            assert got is want, f"{mod.__name__}: media blocking {label} should be {want}, got {got}"



# --------------------------------------------------------------------------- #
# Proxy traffic meter and budget (proxy_meter.py). The shared unit checks are
# written as `_mcheck(label, condition)` calls inside grouped functions; each
# one lands in RESULTS like any @check above.
# --------------------------------------------------------------------------- #
import contextlib as _contextlib
import io as _io


def _mcheck(label, condition):
    RESULTS.append((label, bool(condition), "" if condition else "condition was false"))
    print(("  ok    " if condition else "  FAIL  ") + label)
    return bool(condition)


def _mgroup(title):
    print(f"== {title}")


@_contextlib.contextmanager
def _captured_output():
    with _Captured() as cap:
        yield cap.buf


def _meter_pool():
    return _pool(proxy_pool.Proxy(host="127.0.0.1", port=1))


def _meter_rows():
    return [_mk_product(f"m{i}") for i in range(3)]


def _meter_finish(rows, out, stop_reason, proxy_extra):
    extra = {"site_fact": 1}
    if proxy_extra:
        extra.update(proxy_extra)
    return output_writer.finish_run(
        products=rows, out_path=out, fmt="json", engine="test", url=_SAVERS_URL,
        pages_requested=2, pages_completed=1 if rows else 0, failed_pages=None,
        blocked=False, remote_api_error=False, allow_empty=False, started_at=0.0,
        extra_meta=extra,
        stop_reason=None if stop_reason == "completed" else stop_reason)


def _meter_engine_args(mod, out, *extra):
    return _savers_args(mod, out, "--max-scrolls", "3", "--scroll-delay", "0",
                        "--stall-rounds", "9", *extra)


_SEARCH_API_URL = "https://www.skyscanner.com/g/radar/api/v2/web-unified-search/"


def _drive_scrape_search(mod, args, pool, on_content=None, html="<html><body>nothing</body></html>", out=None,
                         search_api_status=None):
    """scrape_search on fakes: navigation succeeds, every page read calls
    `on_content` (to spend bytes) and serves `html`, the scroll loop runs.
    Returns (navigations, scrolls, meter_installed); scrape_search's own
    return value goes to out["ret"] when `out` is given. With
    `search_api_status`, the navigation is followed by one search-API response
    with that status and no usable body, delivered the way each engine
    receives it (a `response` event, or a performance-log entry)."""
    from unittest import mock
    import asyncio
    name = mod.__name__
    if out is None:
        out = {}

    def content(*a, **k):
        if on_content:
            on_content()
        return html

    if name == "playwright_scraper":
        ctx = mock.MagicMock()
        for attr in ("route", "add_init_script", "add_cookies", "new_page", "close"):
            setattr(ctx, attr, mock.AsyncMock())
        page = mock.MagicMock()
        response = mock.MagicMock(status=200)
        page.goto = mock.AsyncMock(return_value=response)
        if search_api_status is not None:
            _deliver_search_api_response(page, search_api_status, response)
        page.content = mock.AsyncMock(side_effect=content)
        page.mouse.wheel = mock.AsyncMock()
        for attr in ("close", "wait_for_timeout", "evaluate"):
            setattr(page, attr, mock.AsyncMock())
        ctx.new_page.return_value = page
        browser = mock.MagicMock(contexts=[])
        browser.new_context = mock.AsyncMock(return_value=ctx)
        with mock.patch.object(mod.asyncio, "sleep", mock.AsyncMock()):
            out["ret"] = asyncio.run(mod.scrape_search(args=args, start_url=_SAVERS_URL, browser=browser,
                                          proxy_pool=pool, client=None, autosolve=False,
                                          user_agent=None, stats={}))
        installed = any(c[0][0] == "requestfinished" for c in ctx.on.call_args_list)
        return page.goto.await_count, page.mouse.wheel.await_count, installed
    if name == "puppeteer_scraper":
        cdp = mock.MagicMock()
        cdp.send = mock.AsyncMock()
        page = mock.MagicMock()
        page.target.createCDPSession = mock.AsyncMock(return_value=cdp)
        page.goto = mock.AsyncMock(return_value=mock.MagicMock(status=200))
        if search_api_status is not None:
            _deliver_search_api_response(page, search_api_status, mock.MagicMock(status=200))
        page.content = mock.AsyncMock(side_effect=content)
        for attr in ("evaluateOnNewDocument", "setUserAgent", "authenticate", "setCookie",
                     "close", "evaluate", "setViewport"):
            setattr(page, attr, mock.AsyncMock())
        browser = mock.MagicMock()
        browser.newPage = mock.AsyncMock(return_value=page)
        browser.close = mock.AsyncMock()

        async def fake_launch(**kw):
            return browser
        with mock.patch.object(mod, "_launch", fake_launch), \
                mock.patch.object(mod.asyncio, "sleep", mock.AsyncMock()):
            out["ret"] = asyncio.run(mod.scrape_search(args=args, start_url=_SAVERS_URL, proxy_pool=pool,
                                          client=None, autosolve=False, user_agent=None, stats={}))
        scrolls = sum(1 for c in page.evaluate.await_args_list if "scrollBy" in str(c))
        installed = any(c[0][0] == "Network.enable" for c in cdp.send.await_args_list)
        return page.goto.await_count, scrolls, installed
    driver = mock.MagicMock()
    driver.get_log.return_value = []
    if search_api_status is not None:
        entry = {"message": json.dumps({"message": {"method": "Network.responseReceived", "params": {
            "requestId": "s1", "response": {"status": search_api_status, "url": _SEARCH_API_URL}}}})}
        batches = [[entry]]
        driver.get_log.side_effect = lambda kind: batches.pop(0) if batches else []
    type(driver).page_source = mock.PropertyMock(side_effect=content)
    driver.execute_script.return_value = 200
    with mock.patch.object(mod, "_build_driver", return_value=driver), \
            mock.patch.object(mod.time, "sleep"):
        out["ret"] = mod.scrape_search(args=args, start_url=_SAVERS_URL, proxy_pool=pool,
                          client=None, user_agent=None, stats={})
    scrolls = sum(1 for c in driver.execute_script.call_args_list if "scrollBy" in str(c))
    counter = getattr(driver, "_proxy_meter_counter", None)
    import proxy_meter
    return driver.get.call_count, scrolls, isinstance(counter, proxy_meter.CdpCounter)


def _deliver_search_api_response(page, status, nav_response):
    """Make page.goto fire the engine's own `response` handler once with a
    search-API response of `status`, as the browser does after a page load."""
    from unittest import mock
    import inspect
    handlers = []
    page.on = mock.MagicMock(side_effect=lambda event, fn: handlers.append(fn) if event == "response" else None)

    async def goto(*a, **k):
        resp = mock.MagicMock(status=status, url=_SEARCH_API_URL)
        resp.text = mock.AsyncMock(side_effect=RuntimeError("no body: the page navigated away"))
        for fn in handlers:
            got = fn(resp)
            if inspect.isawaitable(got):
                await got
        return nav_response
    page.goto = mock.AsyncMock(side_effect=goto)


def _engine_run(mod, args, fake_search):
    """mod.run(args) with scrape_search replaced and no browser."""
    from unittest import mock
    patches = [mock.patch.object(mod, "scrape_search", side_effect=fake_search)]
    if mod.__name__ == "playwright_scraper":
        pw = mock.MagicMock()
        browser = mock.MagicMock()
        browser.close = mock.AsyncMock()
        pw.chromium.launch = mock.AsyncMock(return_value=browser)
        cm = mock.MagicMock()
        cm.__aenter__ = mock.AsyncMock(return_value=pw)
        cm.__aexit__ = mock.AsyncMock(return_value=False)
        patches.append(mock.patch.object(mod, "async_playwright", return_value=cm))
    with _contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        cap = stack.enter_context(_Captured())
        try:
            rc = asyncio_run_maybe(mod, args)
        except BaseException as exc:  # noqa: BLE001 — fail BY NAME
            rc = f"raised {type(exc).__name__}"
    return rc, cap.text()


@check("SearchApiCapture: a 401/403/429 from the search API is a refusal until a payload arrives; other statuses are not")
def _():
    cap = fp.SearchApiCapture()
    cap.note_status(500); cap.note_status(None)
    assert not cap.refused and cap.refusals == []
    cap.note_status(403)
    assert cap.refused and cap.refusals == [403]
    cap.add(_real_fixture())
    assert not cap.refused, "a search that answered with itineraries is not refused"


@check("each installed engine: a 403 from the search API is blocked (exit 3), not 'no itineraries recognised' (exit 5)")
def _():
    # Live, 2026-12-13/14, Scraping Browser API with a US exit: the search
    # page's HTML was served, `web-unified-search` answered 403, and the page
    # then moved to the challenge page. The run reported exit 5 and blamed the
    # selectors.
    engines = _savers_engines()
    if not engines:
        print("  SKIP search-API refusal driving: no engine driver installed here (engine-smoke runs it per driver)")
        return
    for mod in engines:
        name = mod.__name__
        for status, want_blocked in ((403, True), (429, True), (500, False)):
            got = {}
            with tempfile.TemporaryDirectory() as td, _Captured():
                args = _savers_args(mod, str(Path(td) / "o.json"), "--max-scrolls", "2",
                                    "--scroll-delay", "0", "--stall-rounds", "9", "--max-results", "50")
                _drive_scrape_search(mod, args, None, out=got, search_api_status=status)
                merged, blocked, remote_api_error, rounds, scroll_error = got["ret"]
                assert not merged, (name, status, len(merged))
                assert blocked is want_blocked, f"{name}: search API {status}: blocked={blocked}, want {want_blocked}"
                if want_blocked:
                    rc, _text = _engine_run(mod, args, lambda **kw: got["ret"])
                    assert rc == output_writer.EXIT_BLOCKED, f"{name}: search API {status}: exit {rc}, want 3"
                    assert not Path(args.out).exists(), f"{name}: wrote output for a refused search"


# What each driver raises once its browser is gone (class name and text
# measured 2026-11-27 by killing a local Chromium under each driver).
_GONE_SHAPES = {
    "playwright_scraper": ("TargetClosedError", "Page.content: Target page, context or browser has been closed"),
    "puppeteer_scraper": ("NetworkError", "Protocol Error (Runtime.callFunctionOn): Session closed. "
                                          "Most likely the page has been closed."),
    "selenium_scraper": ("InvalidSessionIdException", "Message: invalid session id"),
}


def _gone(mod):
    name, message = _GONE_SHAPES[mod.__name__]
    base = getattr(mod, "WebDriverException", Exception) if mod.__name__ == "selenium_scraper" else Exception
    return type(name, (base,), {})(message)


@check("each installed engine: a browser that closes mid-run keeps the itineraries collected before it (exit 6) or exits 5 with none — never a crash (exit 1) or an empty result (exit 4)")
def _():
    # Live, 2026-11-27: with Chromium killed under the run, Selenium's
    # InvalidSessionIdException and pyppeteer's "Session closed" escaped the
    # scroll loop's page read and the run ended as a crash (exit 1).
    # Playwright read the same failure as a navigation race and reported a
    # run with no rows as empty.
    engines = _savers_engines()
    if not engines:
        print("  SKIP closed-browser driving: no engine driver installed here (engine-smoke runs it per driver)")
        return
    for mod in engines:
        name = mod.__name__
        for gone_on, want_rows, want_rc in ((2, 2, output_writer.EXIT_PARTIAL),
                                            (1, 0, output_writer.EXIT_REMOTE_API_ERROR)):
            reads = []

            def on_content():
                reads.append(1)
                if len(reads) >= gone_on:
                    raise _gone(mod)
            got = {}
            with tempfile.TemporaryDirectory() as td, _Captured():
                args = _savers_args(mod, str(Path(td) / "o.json"), "--max-scrolls", "3",
                                    "--scroll-delay", "0", "--stall-rounds", "9", "--max-results", "50")
                try:
                    _drive_scrape_search(mod, args, None, on_content=on_content, html=_SYNTHETIC_DOM_HTML, out=got)
                except BaseException as exc:  # noqa: BLE001 — fail BY NAME
                    raise AssertionError(f"{name}: a closed browser on read {gone_on} escaped scrape_search: "
                                         f"{type(exc).__name__}") from None
                merged, blocked, remote_api_error, rounds, scroll_error = got["ret"]
                assert len(merged) == want_rows and remote_api_error and scroll_error and not blocked, (
                    name, gone_on, len(merged), blocked, remote_api_error, scroll_error)
                assert rounds == gone_on - 2, f"{name}: the round the browser closed in counted as done ({rounds})"
                rc, _text = _engine_run(mod, args, lambda **kw: got["ret"])
                assert rc == want_rc, f"{name}: closed on read {gone_on}: exit {rc}, want {want_rc}"
                meta = Path(args.out + ".meta.json")
                if want_rows:
                    m = json.loads(meta.read_text())
                    assert m["product_count"] == 2 and m["failed_pages"] == [gone_on], (name, m)
                else:
                    assert not Path(args.out).exists(), f"{name}: wrote output for a run that obtained nothing"


@check("browser_gone: a closed browser, never a page that is navigating")
def _():
    # + pyppeteer, when the browser dies with the read already in flight (2026-11-30)
    for name, message in list(_GONE_SHAPES.values()) + [("NetworkError", "Protocol error Runtime.callFunctionOn: Target closed.")]:
        assert proxy_pool.browser_gone(type(name, (Exception,), {})(message)), message
    assert proxy_pool.browser_gone(proxy_pool.BrowserClosed("the CDP connection dropped"))
    for message in ("Page.content: Unable to retrieve content because the page is navigating and changing the content.",
                    "Execution context was destroyed, most likely because of a navigation.",
                    "Page.goto: net::ERR_CONNECTION_CLOSED at https://www.skyscanner.net/"):
        assert not proxy_pool.browser_gone(Exception(message)), message


@check("pyppeteer: a page read that never settles on a dropped CDP connection is a closed browser, not a hang")
def _():
    class _Conn:
        _connected = False

    class _Browser:
        _connection = _Conn()

    import asyncio
    saved = puppeteer_scraper.READ_TIMEOUT_S
    puppeteer_scraper.READ_TIMEOUT_S = 0.05
    try:
        asyncio.run(puppeteer_scraper._read(_Browser(), asyncio.sleep(60)))
        raise AssertionError("a read that never settles returned")
    except proxy_pool.BrowserClosed:
        pass
    finally:
        puppeteer_scraper.READ_TIMEOUT_S = saved


def test_proxy_meter_in_the_engines():
    _mgroup("Proxy traffic meter: wired into every installed engine")
    import proxy_meter
    engines = _savers_engines()
    if not engines:
        print("  SKIP proxy meter driving: no engine driver installed here (engine-smoke runs it per driver)")
        return
    for mod in engines:
        name = mod.__name__
        for label, use_proxy, want in (("through a proxy", True, True),
                                       ("without a proxy", False, False)):
            with tempfile.TemporaryDirectory() as td:
                args = _meter_engine_args(mod, str(Path(td) / "o.json"))
                pool = _meter_pool() if use_proxy else None
                proxy_meter.start(args, pool)
                with _Captured():
                    _, _, got = _drive_scrape_search(mod, args, pool)
            _mcheck(f"{name}: meter installed {label} = {want} (got {got})", got is want)

        with tempfile.TemporaryDirectory() as td:
            args = _meter_engine_args(mod, str(Path(td) / "o.json"), "--proxy-budget-mb", "0.001")
            pool = _meter_pool()
            proxy_meter.start(args, pool).add(5_000)
            with _Captured():
                navs, scrolls, _ = _drive_scrape_search(mod, args, pool)
        _mcheck(f"{name}: over budget, the search page is never navigated to (navigations={navs})",
                navs == 0)

        with tempfile.TemporaryDirectory() as td:
            args = _meter_engine_args(mod, str(Path(td) / "o.json"), "--proxy-budget-mb", "0.01")
            pool = _meter_pool()
            meter = proxy_meter.start(args, pool)
            if name == "selenium_scraper":
                # Selenium is fed from the performance log: nothing before the
                # navigation, then 20 kB once the page has loaded.
                from unittest import mock
                big = [{"message": json.dumps({"message": {
                    "method": "Network.responseReceived",
                    "params": {"requestId": "z", "response": {
                        "url": "https://www.skyscanner.com/x", "status": 200}}}})},
                    {"message": json.dumps({"message": {
                        "method": "Network.loadingFinished",
                        "params": {"requestId": "z", "encodedDataLength": 20_000}}})}]
                reads = {"n": 0}

                def get_log(kind):
                    reads["n"] += 1
                    return [] if reads["n"] == 1 else big
                built = []

                def build(**kw):
                    d = mock.MagicMock()
                    d.get_log.side_effect = get_log
                    type(d).page_source = mock.PropertyMock(return_value="<html></html>")
                    d.execute_script.return_value = 200
                    built.append(d)
                    return d
                with mock.patch.object(mod, "_build_driver", side_effect=build), \
                        mock.patch.object(mod.time, "sleep"), _Captured():
                    mod.scrape_search(args=args, start_url=_SAVERS_URL, proxy_pool=pool,
                                      client=None, user_agent=None, stats={})
                d = built[0]
                navs = d.get.call_count
                scrolls = sum(1 for c in d.execute_script.call_args_list if "scrollBy" in str(c))
            else:
                with _Captured():
                    navs, scrolls, _ = _drive_scrape_search(
                        mod, args, pool, on_content=lambda: meter.add(20_000))
            _mcheck(f"{name}: crossing the budget in the first round stops scrolling "
                    f"(navigations={navs}, scrolls={scrolls}, bytes={meter.bytes})",
                    navs == 1 and scrolls == 0 and meter.exceeded)

        # run(): the budget decides the exit code and the sidecars.
        for rows_kept, want_rc in ((True, 6), (False, 5)):
            with tempfile.TemporaryDirectory() as td:
                out = str(Path(td) / "o.json")
                args = _meter_engine_args(mod, out, "--proxy", "http://127.0.0.1:" + str(_closed_port()),
                                          "--proxy-budget-mb", "0.01")
                calls = []

                def fake(**kw):
                    calls.append(1)
                    proxy_meter.of(kw["args"]).add(20_000)
                    # mock.patch makes an async scrape_search an AsyncMock, which
                    # awaits nothing itself: return the tuple for every engine.
                    return ((_meter_rows() if rows_kept else []), False, not rows_kept, 0, False)
                rc, log_text = _engine_run(mod, args, fake)
                meta_p, att_p = Path(out + ".meta.json"), Path(out + ".latest_attempt.meta.json")
                meta = json.loads(meta_p.read_text()) if meta_p.exists() else {}
                att = json.loads(att_p.read_text()) if att_p.exists() else {}
            label = "with rows" if rows_kept else "with no rows"
            _mcheck(f"{name}: run() over budget {label} → exit {want_rc} (rc={rc}, searches={len(calls)})",
                    rc == want_rc and len(calls) == 1)
            _mcheck(f"{name}: ...stop_reason proxy_budget_exceeded and the proxy fields in the "
                    f"attempt sidecar{' and .meta.json' if rows_kept else ' (no .meta.json)'}",
                    att.get("stop_reason") == "proxy_budget_exceeded"
                    and att.get("proxy_bytes") == 20_000 and att.get("proxy_budget_bytes") == 10_000
                    and att.get("proxy_budget_exceeded") is True
                    and ((meta.get("stop_reason") == "proxy_budget_exceeded"
                          and meta.get("proxy_bytes") == 20_000) if rows_kept else not meta))
            _mcheck(f"{name}: ...and the log says 'Proxy traffic: 0.0 MB of 0.0 MB budget'",
                    "Proxy traffic: 0.0 MB of 0.0 MB budget" in log_text)


def _closed_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ---------------------------------------------------------------------------
# Proxy traffic meter and budget
# ---------------------------------------------------------------------------

class _ByteCountingProxy:
    """A forward HTTP proxy on 127.0.0.1 that serves every plain-http GET
    itself with a body of a known size, and counts every byte it received
    and sent. The meter is judged against these two numbers."""

    def __init__(self, sizes):
        import socket
        import threading
        self.sizes = dict(sizes)            # path -> body length
        self.received = self.sent = 0
        # CONNECTs are the browser's own background connections (a system
        # Chromium phones home through its proxy too); they are not page
        # requests, this stub refuses them, and they are kept apart.
        self.connects = 0
        self.paths = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(32)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        import threading
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        from urllib.parse import urlparse
        with conn:
            buf = b""
            while True:
                while b"\r\n\r\n" not in buf:
                    try:
                        chunk = conn.recv(65536)
                    except OSError:
                        return
                    if not chunk:
                        return
                    buf += chunk
                head, _, buf = buf.partition(b"\r\n\r\n")
                lines = head.decode("latin-1").split("\r\n")
                if lines[0].startswith("CONNECT "):
                    self.connects += 1
                    try:
                        conn.sendall(b"HTTP/1.1 403 Forbidden\r\n"
                                     b"Content-Length: 0\r\n\r\n")
                    except OSError:
                        pass
                    return
                self.received += len(head) + 4
                length = 0
                for line in lines[1:]:
                    if line.lower().startswith("content-length:"):
                        length = int(line.split(":", 1)[1])
                while len(buf) < length:
                    chunk = conn.recv(65536)
                    if not chunk:
                        return
                    buf += chunk
                self.received += length
                buf = buf[length:]
                path = urlparse(lines[0].split(" ")[1]).path or "/"
                self.paths.append(path)
                size = self.sizes.get(path, 0)
                ctype = ("text/html" if path == "/" else "text/css"
                         if path.endswith(".css") else
                         "application/javascript" if path.endswith(".js")
                         else "application/octet-stream")
                body = (b"<html><head><link rel=stylesheet href=/s.css>"
                        b"<script src=/a.js></script></head><body><p id=t>"
                        if path == "/" else b"")
                body = body + b"x" * max(0, size - len(body))
                if path == "/":
                    body = body[:-11] + b"</p></body>"
                status = b"200 OK" if path in self.sizes else b"404 Not Found"
                out = (b"HTTP/1.1 " + status + b"\r\nContent-Type: "
                       + ctype.encode() + b"\r\nContent-Length: "
                       + str(len(body)).encode()
                       + b"\r\nCache-Control: no-store\r\n\r\n" + body)
                try:
                    conn.sendall(out)
                except OSError:
                    return
                self.sent += len(out)

    @property
    def total(self):
        return self.received + self.sent

    def url(self):
        return "http://127.0.0.1:" + str(self.port)

    def close(self):
        self.sock.close()


def _base_exception(fn):
    try:
        fn()
    except BaseException as e:  # noqa: BLE001 — the point is to see it
        return e
    return None


def test_proxy_meter_units(skips):
    _mgroup("Proxy traffic meter: counting, the budget, the sidecar")
    import argparse
    from unittest import mock
    import output_writer
    import proxy_meter
    ok = True
    ns = argparse.Namespace

    # -- the meter itself ----------------------------------------------------
    m = proxy_meter.ProxyMeter(1)
    fired = []
    m.on_exceed(lambda: fired.append(1))
    m.add(600_000)
    m.add(400_000)
    ok &= _mcheck("1 MB budget: exactly 1,000,000 bytes is not over it",
                m.bytes == 1_000_000 and not m.exceeded and not fired)
    m.add(1)
    ok &= _mcheck("...one byte more is, and the refusal hook fires",
                m.exceeded and fired == [1])
    m.add(50)
    ok &= _mcheck("...the hook fires once, not per request", fired == [1])
    err = _base_exception(m.check)
    ok &= _mcheck("check() raises ProxyBudgetExceeded once over budget",
                isinstance(err, proxy_meter.ProxyBudgetExceeded))
    ok &= _mcheck("ProxyBudgetExceeded passes an `except Exception` (a retry "
                "loop cannot swallow it)",
                not issubclass(proxy_meter.ProxyBudgetExceeded, Exception))
    ok &= _mcheck("sidecar fields: bytes, budget in bytes, exceeded",
                m.sidecar() == {"proxy_bytes": 1_000_051,
                                "proxy_budget_bytes": 1_000_000,
                                "proxy_budget_exceeded": True})
    ok &= _mcheck(f"summary line ({m.summary()})",
                m.summary() == "Proxy traffic: 1.0 MB of 1.0 MB budget")
    late = []
    m.on_exceed(lambda: late.append(1))
    ok &= _mcheck("a hook added after the cap was crossed runs at once",
                late == [1])
    free = proxy_meter.ProxyMeter(0)
    free.add(10 ** 12)
    ok &= _mcheck("--proxy-budget-mb 0 means no cap (null budget in the "
                "sidecar)", not free.exceeded and _base_exception(free.check)
                is None and free.sidecar()["proxy_budget_bytes"] is None)

    # -- the flag and the environment ----------------------------------------
    parser = argparse.ArgumentParser()
    proxy_meter.add_budget_flag(parser)
    for bad in ("-1", "abc", "nan", "inf"):
        try:
            with _contextlib.redirect_stderr(_io.StringIO()):
                parser.parse_args(["--proxy-budget-mb", bad])
            refused = False
        except SystemExit as e:
            refused = e.code == 2
        ok &= _mcheck(f"--proxy-budget-mb {bad} is a usage error (exit 2)",
                    refused)
    ok &= _mcheck("--proxy-budget-mb 0 and 2.5 parse",
                parser.parse_args(["--proxy-budget-mb", "0"]).proxy_budget_mb
                == 0.0 and parser.parse_args(
                    ["--proxy-budget-mb", "2.5"]).proxy_budget_mb == 2.5)
    env = proxy_meter.BUDGET_ENV
    with mock.patch.dict(os.environ, {env: ""}):
        ok &= _mcheck("default budget is 10 MB",
                    proxy_meter.budget_mb(ns(proxy_budget_mb=None)) == 10.0
                    and proxy_meter.DEFAULT_BUDGET_MB == 10.0)
    with mock.patch.dict(os.environ, {env: "2.5"}):
        ok &= _mcheck(f"{env} sets the budget",
                    proxy_meter.budget_mb(ns(proxy_budget_mb=None)) == 2.5)
        ok &= _mcheck("...and the flag wins over it",
                    proxy_meter.budget_mb(ns(proxy_budget_mb=1.0)) == 1.0)
    with mock.patch.dict(os.environ, {env: "lots"}):
        ok &= _mcheck(f"an unparseable {env} stops the run instead of "
                    "silently using a default",
                    isinstance(_base_exception(lambda: proxy_meter.budget_mb(
                        ns(proxy_budget_mb=None))), SystemExit))
    if hasattr(env_config, "ENV_KEYS"):
        ok &= _mcheck(f"{env} maps onto --proxy-budget-mb",
                    env_config.ENV_KEYS.get(env) == "proxy_budget_mb")
    pool = _meter_pool()
    ok &= _mcheck("metered only through a local proxy: not without one, not "
                "over --cdp-endpoint",
                proxy_meter.start(ns(proxy_budget_mb=None), None) is None
                and proxy_meter.start(ns(proxy_budget_mb=None), pool,
                                      remote=True) is None
                and isinstance(proxy_meter.start(ns(proxy_budget_mb=None),
                                                 pool), proxy_meter.ProxyMeter))

    a = ns(proxy_budget_mb=0.001)
    proxy_meter.start(a, pool).add(5_000)
    ok &= _mcheck("proxy_meter.check(args) stops a run that is over budget",
                isinstance(_base_exception(lambda: proxy_meter.check(a)),
                           proxy_meter.ProxyBudgetExceeded)
                and _base_exception(lambda: proxy_meter.check(
                    ns(proxy_budget_mb=None))) is None)

    # -- CDP events with known sizes (pyppeteer, Selenium) ------------------
    m = proxy_meter.ProxyMeter(0)
    c = proxy_meter.CdpCounter(m)
    req = {"method": "GET", "url": "http://x.test/a", "headers": {"A": "b"}}
    est = len("GET http://x.test/a HTTP/1.1\r\n") + 2 + len("A: b\r\n")

    def _resp(rid, **extra):
        return {"requestId": rid,
                "response": dict({"url": "http://x.test/a", "status": 200},
                                 **extra)}
    c.feed("Network.requestWillBeSent", {"requestId": "1", "request": req})
    c.feed("Network.responseReceived", _resp("1"))
    c.feed("Network.dataReceived", {"requestId": "1", "encodedDataLength": 99})
    c.feed("Network.loadingFinished", {"requestId": "1",
                                       "encodedDataLength": 1234})
    ok &= _mcheck(f"CDP: a finished request = its request + encodedDataLength "
                f"({m.bytes} vs {est + 1234})", m.bytes == est + 1234)
    c.feed("Network.requestWillBeSent", {"requestId": "2", "request": req})
    c.feed("Network.loadingFailed", {"requestId": "2",
                                     "errorText": "net::ERR_BLOCKED_BY_CLIENT"})
    c.feed("Network.requestWillBeSent", {"requestId": "2b", "request": req})
    c.feed("Network.loadingFailed", {"requestId": "2b", "errorText": "x",
                                     "blockedReason": "inspector"})
    ok &= _mcheck("CDP: a request the browser blocked costs nothing",
                m.bytes == est + 1234)
    c.feed("Network.requestWillBeSent", {"requestId": "3", "request": req})
    c.feed("Network.responseReceived", _resp("3"))
    c.feed("Network.dataReceived", {"requestId": "3", "encodedDataLength": 50})
    c.feed("Network.loadingFailed", {"requestId": "3",
                                     "errorText": "net::ERR_CONNECTION_RESET"})
    ok &= _mcheck("CDP: a request that failed mid-body costs what arrived",
                m.bytes == 2 * est + 1234 + 50)
    c.feed("Network.requestWillBeSent", {"requestId": "4", "request": req})
    c.feed("Network.requestWillBeSent", {
        "requestId": "4", "request": req,
        "redirectResponse": {"encodedDataLength": 300}})
    c.feed("Network.responseReceived", _resp("4"))
    c.feed("Network.loadingFinished", {"requestId": "4",
                                       "encodedDataLength": 500})
    ok &= _mcheck("CDP: a redirect hop is counted as its own exchange",
                m.bytes == 4 * est + 1234 + 50 + 300 + 500)

    # Only what crossed the network. A sibling repo's Selenium run counted
    # Chrome's own new-tab page (chrome:// scripts, ~2.8 MB of
    # loadingFinished) while its proxy carried ~6 KB.
    before = m.bytes
    tab = {"method": "GET", "url": "chrome://new-tab-page/x.js",
           "headers": {"A": "b"}}
    c.feed("Network.requestWillBeSent", {"requestId": "t", "request": tab})
    c.feed("Network.responseReceived", {"requestId": "t", "response": {
        "url": "chrome://new-tab-page/x.js", "status": 200}})
    c.feed("Network.dataReceived", {"requestId": "t",
                                    "encodedDataLength": 2_779_683})
    c.feed("Network.loadingFinished", {"requestId": "t",
                                       "encodedDataLength": 2_779_683})
    for scheme_url in ("data:text/plain,x", "blob:http://x.test/1"):
        c.feed("Network.requestWillBeSent", {"requestId": scheme_url,
               "request": dict(req, url=scheme_url)})
        c.feed("Network.loadingFinished", {"requestId": scheme_url,
                                           "encodedDataLength": 900})
    ok &= _mcheck(f"CDP: a chrome:// new-tab load, data: and blob: cost nothing "
                f"({m.bytes - before} B)", m.bytes == before)
    c.feed("Network.requestWillBeSent", {"requestId": "k1", "request": req})
    c.feed("Network.requestServedFromCache", {"requestId": "k1"})
    c.feed("Network.responseReceived", _resp("k1"))
    c.feed("Network.loadingFinished", {"requestId": "k1",
                                       "encodedDataLength": 5000})
    for flag in ("fromDiskCache", "fromPrefetchCache", "fromServiceWorker"):
        c.feed("Network.requestWillBeSent", {"requestId": flag, "request": req})
        c.feed("Network.responseReceived", _resp(flag, **{flag: True}))
        c.feed("Network.loadingFinished", {"requestId": flag,
                                           "encodedDataLength": 5000})
    ok &= _mcheck(f"CDP: a cache hit (requestServedFromCache, fromDiskCache, "
                f"fromPrefetchCache, fromServiceWorker) costs nothing "
                f"({m.bytes - before} B)", m.bytes == before)
    c.feed("Network.requestWillBeSent", {"requestId": "e", "request": req})
    c.feed("Network.loadingFinished", {"requestId": "e",
                                       "encodedDataLength": 250_000})
    ok &= _mcheck(f"CDP: Chrome's own error page (no responseReceived) costs only "
                f"the request that was attempted ({m.bytes - before} B)",
                m.bytes - before == est)

    # -- Playwright: sizes() of every finished/failed request ---------------
    m = proxy_meter.ProxyMeter(0.001)
    ctx = mock.MagicMock()
    proxy_meter.install_playwright(ctx, m)
    on = {call[0][0]: call[0][1] for call in ctx.on.call_args_list}
    request = mock.MagicMock()
    request.sizes.return_value = {"requestHeadersSize": 100,
                                  "requestBodySize": 20,
                                  "responseHeadersSize": 200,
                                  "responseBodySize": 500}
    on.get("requestfinished", lambda r: None)(request)
    dead = mock.MagicMock()
    dead.sizes.side_effect = RuntimeError("no response")
    on.get("requestfailed", lambda r: None)(dead)
    ok &= _mcheck(f"Playwright: request.sizes() summed on requestfinished "
                f"({m.bytes} of 820), a failed one without sizes is 0",
                m.bytes == 820 and "requestfailed" in on)
    pattern, gate = ctx.route.call_args[0]
    route = mock.MagicMock()
    gate(route)
    ok &= _mcheck(f"Playwright: under budget the route falls through to the "
                f"next handler ({pattern})", pattern == "**/*"
                and route.fallback.called and not route.abort.called)
    on["requestfinished"](request)
    route = mock.MagicMock()
    gate(route)
    ok &= _mcheck("Playwright: over budget every new request is aborted",
                route.abort.called and not route.fallback.called)
    ok &= _mcheck("no meter, nothing installed",
                proxy_meter.install_playwright(ctx, None) is None
                and ctx.route.call_count == 1)

    # -- Selenium: the performance log --------------------------------------
    m = proxy_meter.ProxyMeter(0.001)
    driver = mock.MagicMock()
    log = [{"message": json.dumps({"message": {
        "method": "Network.requestWillBeSent",
        "params": {"requestId": "9", "request": req}}})},
        {"message": json.dumps({"message": {
            "method": "Network.responseReceived", "params": _resp("9")}})},
        {"message": json.dumps({"message": {
            "method": "Network.loadingFinished",
            "params": {"requestId": "9", "encodedDataLength": 2000}}})},
        {"message": "not json"}]
    driver.get_log.return_value = log
    proxy_meter.install_selenium(driver, m)
    entries = proxy_meter.selenium_log(driver)
    ok &= _mcheck(f"Selenium: the performance log is counted ({m.bytes} = "
                f"{est + 2000}) and handed back to the engine's own reader",
                m.bytes == est + 2000 and entries == log)
    blocked = [call[0] for call in driver.execute_cdp_cmd.call_args_list]
    ok &= _mcheck("Selenium: over budget, every URL is blocked over CDP",
                ("Network.setBlockedURLs", {"urls": ["*"]}) in blocked)
    options = mock.MagicMock()
    proxy_meter.selenium_options(options, m)
    ok &= _mcheck("Selenium: the performance log is requested",
                options.set_capability.call_args[0] ==
                ("goog:loggingPrefs", {"performance": "ALL"}))

    # -- pyppeteer: its own CDP session -------------------------------------
    import asyncio
    m = proxy_meter.ProxyMeter(0.001)
    cdp = mock.MagicMock()
    cdp.send = mock.AsyncMock()
    page = mock.MagicMock()
    page.target.createCDPSession = mock.AsyncMock(return_value=cdp)

    async def _drive():
        await proxy_meter.install_pyppeteer(page, m)
        on = {call[0][0]: call[0][1] for call in cdp.on.call_args_list}
        on["Network.requestWillBeSent"]({"requestId": "p", "request": req})
        on["Network.responseReceived"](_resp("p"))
        on["Network.loadingFinished"]({"requestId": "p",
                                       "encodedDataLength": 1500})
        await asyncio.sleep(0)

    asyncio.run(_drive())
    sent = [call[0] for call in cdp.send.await_args_list]
    ok &= _mcheck(f"pyppeteer: Network events counted ({m.bytes} = "
                f"{est + 1500})", m.bytes == est + 1500
                and ("Network.enable", {}) in sent)
    ok &= _mcheck("pyppeteer: over budget, every URL is blocked over CDP",
                ("Network.setBlockedURLs", {"urls": ["*"]}) in sent)

    # The cap can be crossed on another thread (a concurrent worker) that has
    # no event loop: the block must still reach this page's own loop.
    import threading
    m = proxy_meter.ProxyMeter(0.001)
    cdp = mock.MagicMock()
    cdp.send = mock.AsyncMock()
    page = mock.MagicMock()
    page.target.createCDPSession = mock.AsyncMock(return_value=cdp)
    crossed = []

    async def _drive_threaded():
        await proxy_meter.install_pyppeteer(page, m)
        worker = threading.Thread(target=lambda: crossed.append(
            _base_exception(lambda: m.add(5_000))))
        worker.start()
        worker.join()
        for _ in range(5):
            await asyncio.sleep(0)

    asyncio.run(_drive_threaded())
    sent = [call[0] for call in cdp.send.await_args_list]
    ok &= _mcheck(f"pyppeteer: a budget crossed on a worker thread still "
                f"blocks every URL on the page's loop (thread raised "
                f"{crossed})", crossed == [None]
                and ("Network.setBlockedURLs", {"urls": ["*"]}) in sent)

    # -- an HTTP client, through a real stub proxy with known sizes ---------
    import requests
    stub = _ByteCountingProxy({"/": 20_000})
    try:
        m = proxy_meter.ProxyMeter(0)
        r = requests.get("http://meter.test/", proxies={"http": stub.url()},
                         timeout=10)
        proxy_meter.count_response(m, r)
        import time as _time
        for _ in range(50):
            if stub.sent:
                break
            _time.sleep(0.02)
        drift = abs(m.bytes - stub.total) / stub.total
        ok &= _mcheck(f"HTTP client through a stub proxy: metered {m.bytes} B, "
                    f"the proxy carried {stub.total} B ({drift:.1%}, "
                    f"tolerance 5%)", drift <= 0.05)
    finally:
        stub.close()

    # -- the sidecars --------------------------------------------------------
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "out")
        metered = proxy_meter.ProxyMeter(10)
        metered.add(123_456)
        rows = _meter_rows()
        with _contextlib.redirect_stdout(_io.StringIO()):
            rc = _meter_finish(rows, out, "completed", metered.sidecar())
        meta = json.load(open(out + ".meta.json"))
        attempt = json.load(open(out + ".latest_attempt.meta.json"))
        ok &= _mcheck(f"a metered run records proxy_bytes / proxy_budget_bytes "
                    f"/ proxy_budget_exceeded in .meta.json (rc={rc})",
                    rc == 0 and meta.get("proxy_bytes") == 123_456
                    and meta.get("proxy_budget_bytes") == 10_000_000
                    and meta.get("proxy_budget_exceeded") is False)
        ok &= _mcheck("...and the same in .latest_attempt.meta.json",
                    attempt.get("proxy_bytes") == 123_456
                    and attempt.get("status") == meta.get("status"))

    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "out")
        over = proxy_meter.ProxyMeter(0.0001)
        over.add(5_000)
        with _contextlib.redirect_stdout(_io.StringIO()):
            rc = _meter_finish(_meter_rows(), out,
                               proxy_meter.STOP_BUDGET_EXCEEDED, over.sidecar())
        meta = json.load(open(out + ".meta.json"))
        ok &= _mcheck(f"over budget WITH rows: exit 6, partial, "
                    f"stop_reason proxy_budget_exceeded (rc={rc})",
                    rc == 6 and meta.get("status") == "partial"
                    and meta.get("stop_reason") == "proxy_budget_exceeded"
                    and meta.get("proxy_budget_exceeded") is True)

    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "out")
        for name, body in (("out.json", "[1]"), ("out.meta.json", "{}")):
            with open(os.path.join(tmp, name), "w") as f:
                f.write(body)
        with _contextlib.redirect_stdout(_io.StringIO()):
            rc = _meter_finish([], out, proxy_meter.STOP_BUDGET_EXCEEDED,
                               over.sidecar())
        attempt = json.load(open(out + ".latest_attempt.meta.json"))
        untouched = (open(out + ".json").read() == "[1]"
                     and open(out + ".meta.json").read() == "{}")
        ok &= _mcheck(f"over budget with NO rows: exit 5 (rc={rc}), the "
                    f"attempt sidecar says so, the previous output is kept",
                    rc == 5 and untouched
                    and attempt.get("stop_reason") == "proxy_budget_exceeded"
                    and attempt.get("proxy_budget_exceeded") is True
                    and attempt.get("status") == "failed")

    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "out")
        with _contextlib.redirect_stdout(_io.StringIO()):
            _meter_finish(_meter_rows(), out, "completed", None)
        ok &= _mcheck("an unmetered run writes no attempt sidecar and no "
                    "proxy fields (unchanged)",
                    not os.path.exists(out + ".latest_attempt.meta.json")
                    and "proxy_bytes" not in json.load(
                        open(out + ".meta.json")))

    a = ns(proxy_budget_mb=None)
    setattr(a, "_proxy_meter", metered)
    # Read off the logger calls, not a handler: the root logger's level
    # differs between entry points and would hide an INFO line.
    with mock.patch.object(proxy_meter.logger, "info") as info, \
            mock.patch.object(proxy_meter.logger, "warning") as warn:
        extra = proxy_meter.finish(a, {"site": 1})
    said = [c[0][0] % c[0][1:] for c in
            info.call_args_list + warn.call_args_list]
    ok &= _mcheck(f"the run ends with 'Proxy traffic: X.X MB of Y MB budget' "
                f"({said})",
                "Proxy traffic: 0.1 MB of 10.0 MB budget" in said
                and extra.get("site") == 1 and extra.get("proxy_bytes"))
    return ok


# A request the PAGE makes after the cap. Navigations are stopped by the
# engines' own check() before they are issued; this is what the in-browser
# refusal (a route abort, CDP Network.setBlockedURLs) is for.
_LATE_FETCH = ("fetch('/n').then(r => r.status).catch(e => 'refused')")


def test_proxy_meter_in_a_real_browser(skips):
    """Opt-in (PROXY_METER_BROWSER=1): each installed driver loads a page
    through _ByteCountingProxy, and the meter must agree with what the proxy
    carried. Needs a Chromium; not run in CI, which installs none."""
    _mgroup("Proxy traffic meter in a real browser (opt-in)")
    if os.environ.get("PROXY_METER_BROWSER") != "1":
        print("  not run — set PROXY_METER_BROWSER=1 with a Chromium "
              "installed to measure the meter against a stub proxy")
        return True
    import proxy_meter
    import time as _time
    ok = True
    sizes = {"/": 60_000, "/s.css": 30_000, "/a.js": 90_000, "/n": 40_000}
    chromium = os.environ.get("PROXY_METER_CHROMIUM", "/usr/bin/chromium")
    target = "http://meter.test/"
    ran = 0
    for driver in ("playwright", "pyppeteer", "selenium"):
        try:
            __import__(driver)
        except ImportError:
            continue
        ran += 1
        stub = _ByteCountingProxy(sizes)
        meter = proxy_meter.ProxyMeter(0.15)
        stopped = None
        try:
            if driver == "playwright":
                from playwright.sync_api import sync_playwright
                with sync_playwright() as pw:
                    b = pw.chromium.launch(headless=True,
                                           proxy={"server": stub.url()})
                    ctx = b.new_context()
                    proxy_meter.install_playwright(ctx, meter)
                    p = ctx.new_page()
                    p.goto(target)
                    p.wait_for_timeout(800)
                    first = (meter.bytes, stub.total)
                    p.evaluate(_LATE_FETCH)
                    p.wait_for_timeout(500)
                    stopped = _base_exception(meter.check)
                    b.close()
            elif driver == "pyppeteer":
                import asyncio
                from pyppeteer import launch

                async def go():
                    b = await launch(headless=True, executablePath=chromium,
                                     args=["--no-sandbox",
                                           f"--proxy-server={stub.url()}"],
                                     handleSIGINT=False, handleSIGTERM=False,
                                     handleSIGHUP=False)
                    p = await b.newPage()
                    await proxy_meter.install_pyppeteer(p, meter)
                    await p.goto(target)
                    await asyncio.sleep(0.8)
                    snap = (meter.bytes, stub.total)
                    await p.evaluate(_LATE_FETCH, force_expr=True)
                    await asyncio.sleep(0.5)
                    await b.close()
                    return snap
                first = asyncio.new_event_loop().run_until_complete(go())
                stopped = _base_exception(meter.check)
            else:
                from selenium import webdriver
                from selenium.webdriver.chrome.options import Options
                from selenium.webdriver.chrome.service import Service
                o = Options()
                o.add_argument("--headless=new")
                o.add_argument("--no-sandbox")
                o.add_argument(f"--proxy-server={stub.url()}")
                o.binary_location = chromium
                proxy_meter.selenium_options(o, meter)
                d = webdriver.Chrome(options=o, service=Service(
                    os.environ.get("PROXY_METER_CHROMEDRIVER",
                                   "/usr/bin/chromedriver")))
                proxy_meter.install_selenium(d, meter)
                d.get(target)
                _time.sleep(0.8)
                proxy_meter.drain_selenium(d)
                first = (meter.bytes, stub.total)
                d.execute_script("return " + _LATE_FETCH)
                _time.sleep(0.5)
                proxy_meter.drain_selenium(d)
                stopped = _base_exception(meter.check)
                d.quit()
        except Exception as e:  # noqa: BLE001 — report by name
            ok &= _mcheck(f"{driver}: real-browser meter run ({e!r:.160})", False)
            stub.close()
            continue
        stub.close()
        metered, carried = first
        drift = abs(metered - carried) / max(1, carried)
        ok &= _mcheck(f"{driver}: page + css + js through the stub proxy: "
                    f"metered {metered} B, the proxy carried {carried} B "
                    f"({drift:.1%}, tolerance 10%)", drift <= 0.10)
        ok &= _mcheck(f"{driver}: past the 0.15 MB budget a request the page "
                    f"makes never reaches the proxy, and check() stops the "
                    f"run before its next navigation (proxy saw {stub.paths})",
                    isinstance(stopped, proxy_meter.ProxyBudgetExceeded)
                    and "/a.js" in stub.paths and "/n" not in stub.paths)
    if not ran:
        print("  no browser driver installed")
    return ok


def test_canary_reports_proxy_traffic():
    _mgroup("Canary: proxy traffic in the step summary, budget enforced")
    if not (ROOT / ".github" / "workflows" / "canary.yml").exists():
        # The Docker image runs this suite without .github/ in the tree.
        print("  not run — no .github/workflows in this tree")
        return True
    import subprocess
    ok = True
    text = open(str(ROOT / ".github" / "workflows" / "canary.yml"),
                encoding="utf-8").read()
    steps = re.split(r"\n\s*- (?:name|uses):", text)
    # Only the job that goes out through SKYSCANNER_PROXY is metered; the
    # Scraping Browser job has no local proxy.
    runs = [s for s in steps if re.search(r"\w+_scraper\.py", s)
            and "--out" in s and "secrets.SKYSCANNER_PROXY" in s]
    ok &= _mcheck(f"every canary scrape passes --proxy-budget-mb 10 "
                f"({len(runs)} run step(s))", bool(runs) and all(
                    "--proxy-budget-mb 10" in r for r in runs))
    outs = set()
    for r in runs:
        outs.update(re.findall(r"--out\s+(\S+)", r))
    reporters = [s for s in steps if ".github/proxy_traffic.py" in s
                 and "!cancelled()" in s]
    reported = set()
    for s in reporters:
        reported.update(re.findall(r"proxy_traffic\.py\s+\S+\s+(\S+)", s))
    ok &= _mcheck(f"each run's proxy traffic goes to the step summary, even "
                f"after a failed step (runs {sorted(outs)}, reported "
                f"{sorted(reported)})", bool(outs) and outs <= reported)

    script = str(ROOT / ".github" / "proxy_traffic.py")
    with tempfile.TemporaryDirectory() as tmp:
        summary = os.path.join(tmp, "summary.md")
        results = {}
        for case, meta in (
                ("over", {"proxy_bytes": 12_300_000,
                          "proxy_budget_bytes": 10_000_000,
                          "proxy_budget_exceeded": True}),
                ("under", {"proxy_bytes": 2_340_000,
                           "proxy_budget_bytes": 10_000_000,
                           "proxy_budget_exceeded": False}),
                ("plain", {"status": "complete"}),
                ("missing", None)):
            out = os.path.join(tmp, case)
            if meta is not None:
                with open(out + ".latest_attempt.meta.json", "w") as f:
                    json.dump(meta, f)
            proc = subprocess.run(
                [sys.executable, script, "live/" + case, out],
                capture_output=True, text=True,
                env={**os.environ, "GITHUB_STEP_SUMMARY": summary})
            results[case] = (proc.returncode, proc.stdout)
        written = open(summary).read() if os.path.exists(summary) else ""
    rc, out = results["over"]
    ok &= _mcheck(f"over budget: '::error::stopped: proxy budget 10 MB "
                f"exceeded' and the step fails (rc={rc})", rc == 1
                and "::error::stopped: proxy budget 10 MB exceeded" in out)
    ok &= _mcheck("under budget: '**live/under**: proxy traffic 2.3 MB of "
                "10 MB' in the summary, step passes",
                results["under"][0] == 0
                and "**live/under**: proxy traffic 2.3 MB of 10 MB" in written
                and "**live/over**: proxy traffic 12.3 MB of 10 MB" in written)
    ok &= _mcheck("no proxy fields / no sidecar: reported, not a crash",
                results["plain"][0] == 0 and results["missing"][0] == 0
                and "not metered" in written and "unknown" in written)
    return ok


def test_async_playwright_meter_in_a_real_browser():
    """Opt-in twin of the check above for THIS repo's Playwright engine,
    which uses the async API (proxy_meter.install_playwright_async)."""
    if os.environ.get("PROXY_METER_BROWSER") != "1":
        return
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        return
    import asyncio
    import proxy_meter
    stub = _ByteCountingProxy({"/": 60_000, "/s.css": 30_000, "/a.js": 90_000, "/n": 40_000})
    meter = proxy_meter.ProxyMeter(0.15)

    async def go():
        async with async_playwright() as pw:
            b = await pw.chromium.launch(headless=True, proxy={"server": stub.url()})
            ctx = await b.new_context()
            await proxy_meter.install_playwright_async(ctx, meter)
            p = await ctx.new_page()
            await p.goto("http://meter.test/")
            await p.wait_for_timeout(800)
            snap = (meter.bytes, stub.total)
            await p.evaluate(_LATE_FETCH)
            await p.wait_for_timeout(500)
            await b.close()
            return snap
    try:
        metered, carried = asyncio.run(go())
    finally:
        stub.close()
    drift = abs(metered - carried) / max(1, carried)
    _mcheck(f"playwright (async API, as this repo's engine uses it): metered {metered} B, the "
            f"proxy carried {carried} B ({drift:.1%}, tolerance 10%)", drift <= 0.10)
    _mcheck(f"playwright (async API): past the budget a page request never reaches the proxy "
            f"(proxy saw {stub.paths})", meter.exceeded and "/n" not in stub.paths)


def test_batch_proxy_budget():
    """batch_scraper: ONE budget for the whole batch. Each route's engine is
    handed what is left; past the cap the remaining routes are not run."""
    _mgroup("batch_scraper: one proxy budget across all routes")
    from unittest import mock
    with tempfile.TemporaryDirectory() as d:
        routes = Path(d) / "routes.csv"
        routes.write_text("origin,destination,depart_date\nLHR,JFK,2026-11-01\n"
                          "LHR,CDG,2026-11-02\nLHR,MAD,2026-11-03\n", encoding="utf-8")
        out = str(Path(d) / "batch.json")
        seen = []

        def fake_engine(argv):
            budget = argv[argv.index("--proxy-budget-mb") + 1]
            target = argv[argv.index("--out") + 1]
            seen.append(float(budget))
            Path(target).write_text(json.dumps([_mk_product(f"b{len(seen)}").__dict__]),
                                    encoding="utf-8")
            Path(target + ".latest_attempt.meta.json").write_text(json.dumps(
                {"proxy_bytes": 6_000_000, "proxy_budget_bytes": 10_000_000,
                 "proxy_budget_exceeded": False}), encoding="utf-8")
            return 0
        orig_route = batch_scraper.scrape_route
        with mock.patch.object(batch_scraper, "scrape_route",
                               lambda r, **kw: orig_route(r, run_engine=fake_engine, **kw)), \
                mock.patch.object(batch_scraper, "local_cdp_alive", return_value=True), \
                mock.patch.object(batch_scraper.time, "sleep"), _Captured() as cap:
            rc = batch_scraper.main(["--routes-file", str(routes), "--out", out,
                                     "--no-launch-chrome", "--proxy-budget-mb", "10"])
        meta = json.loads(Path(out + ".meta.json").read_text()) if Path(out + ".meta.json").exists() else {}
        att = Path(out + ".latest_attempt.meta.json")
        att = json.loads(att.read_text()) if att.exists() else {}
    _mcheck(f"batch: each route gets the budget that is LEFT ({seen})",
            len(seen) == 2 and abs(seen[0] - 10.0) < 1e-6 and abs(seen[1] - 4.0) < 1e-6)
    _mcheck(f"batch: past the cap the third route is not run, exit 6 with the rows kept (rc={rc})",
            rc == 6 and meta.get("product_count") == 2)
    _mcheck("batch: stop_reason proxy_budget_exceeded and the batch total in both sidecars",
            meta.get("stop_reason") == "proxy_budget_exceeded"
            and meta.get("proxy_bytes") == 12_000_000 and meta.get("proxy_budget_exceeded") is True
            and meta.get("routes_requested") == 3 and att.get("proxy_bytes") == 12_000_000)
    _mcheck("batch: the log ends with the batch's proxy traffic",
            "Proxy traffic: 12.0 MB of 10.0 MB budget" in cap.text())


test_proxy_meter_units([])
test_proxy_meter_in_the_engines()
test_proxy_meter_in_a_real_browser([])
test_async_playwright_meter_in_a_real_browser()
test_canary_reports_proxy_traffic()
test_batch_proxy_budget()



def run() -> int:
    """All @check-decorated functions above already ran at import time
    (that's the point — see the `check()` docstring) and self-registered
    into RESULTS. This just reports them."""
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    failed = [(n, d) for n, ok, d in RESULTS if not ok]
    print(f"smoke_test: {passed}/{len(RESULTS)} checks passed")
    # Skips must be visible: engine checks run only against
    # the drivers installed in THIS environment.
    engines = {"playwright": playwright_scraper._PLAYWRIGHT_IMPORT_ERROR,
               "selenium": selenium_scraper._SELENIUM_IMPORT_ERROR,
               "puppeteer": puppeteer_scraper._PYPPETEER_IMPORT_ERROR}
    ran = [n for n, err in engines.items() if err is None]
    skipped = [n for n, err in engines.items() if err is not None]
    print(f"  engines exercised: {', '.join(ran) or 'none'}"
          + (f"; SKIPPED (driver not installed here): {', '.join(skipped)}" if skipped else ""))
    for name, detail in failed:
        print(f"  FAIL: {name}\n        {detail}")
    return 0 if not failed else 1



# --------------------------------------------------------------------------- #
# README-literal test, 2026-12-17
# --------------------------------------------------------------------------- #
@check("2026-12-17: CLI input checks — bad date, foreign --url, return before depart, 2-letter code")
def _():
    import argparse as _ap
    ns = lambda **kw: _ap.Namespace(**{**dict(url=None, origin="LHR", destination="JFK",
                                              depart_date="2027-03-15", return_date=None), **kw})
    assert fp.search_args_problem(ns()) is None
    assert "real date" in fp.search_args_problem(ns(depart_date="2027-13-45"))
    assert "before" in fp.search_args_problem(ns(return_date="2027-03-01"))
    assert "3-letter" in fp.search_args_problem(ns(origin="LH"))
    assert "skyscanner" in fp.search_args_problem(ns(url="https://example.com/x"))
    for ok in ("https://www.skyscanner.com/transport/flights/lhr/jfk/270315/",
               "https://www.skyscanner.net/transport/flights/lhr/jfk/270315/",
               "https://www.skyscanner.co.uk/transport/flights/lond/nyca/270315/270322/?adultsv2=2", "http://127.0.0.1:8000/x"):
        assert fp.search_args_problem(ns(url=ok)) is None, ok
    assert "in the past" in fp.past_date_warning(ns(depart_date="2020-01-01"))
    assert fp.past_date_warning(ns()) is None


@check("2026-12-17: every finish_run outcome logs one closing line with exit, status and stop_reason")
def _():
    import logging as _lg
    seen = []
    h = _lg.Handler(); h.emit = lambda r: seen.append(r.getMessage())
    lg = _lg.getLogger("output_writer"); lg.addHandler(h); lg.setLevel(_lg.INFO)
    try:
        with tempfile.TemporaryDirectory() as td:
            code = output_writer.finish_run(
                products=[], out_path=os.path.join(td, "o.json"), fmt="json", engine="t", url="u",
                pages_requested=1, pages_completed=1, failed_pages=None, blocked=False,
                remote_api_error=False, allow_empty=False, started_at=0.0,
                extra_meta={"search_api_answered": 0})
    finally:
        lg.removeHandler(h)
    assert code == 5
    assert any("Result: exit 5" in m and "search_api_not_received" in m and "nothing written" in m
               for m in seen), seen


@check("2026-12-17: diff_runs usage errors exit 2 (1 is --fail-on-change), sample_output gets a hint")
def _():
    import subprocess as _sp
    r = _sp.run([sys.executable, str(ROOT / "diff_runs.py"), str(ROOT / "sample_output.json"),
                 str(ROOT / "sample_output.json")], capture_output=True, text=True)
    assert r.returncode == 2, (r.returncode, r.stderr)
    assert "schema example" in r.stderr


@check("2026-12-17: Scraping Browser URL builder takes the account login/password, not the API key")
def _():
    u = scraper_api_client.TwoCaptchaClient.scraping_browser_connection_url(
        login="acc", password="pw", country="gb", profile_id="p1")
    assert u == "ws://acc-country-gb-pid-p1:pw@cb.2captcha.com:9222", u
    src = (ROOT / "browser_profiles.py").read_text(encoding="utf-8")
    assert '"/browser/profiles"' in src and "connectionUri" in src


@check("2026-12-17: pyppeteer runs under asyncio.run and recognises an x86_64-only Chromium")
def _():
    src = (ROOT / "puppeteer_scraper.py").read_text(encoding="utf-8")
    assert "asyncio.get_event_loop().run_until_complete" not in src
    assert "asyncio.run(run(args))" in src
    if importlib.util.find_spec("pyppeteer") is None:
        return
    import puppeteer_scraper as ps
    with tempfile.TemporaryDirectory() as td:
        x86 = os.path.join(td, "x86"); arm = os.path.join(td, "arm")
        open(x86, "wb").write(b"\xcf\xfa\xed\xfe\x07\x00\x00\x01" + b"\0" * 8)
        open(arm, "wb").write(b"\xcf\xfa\xed\xfe\x0c\x00\x00\x01" + b"\0" * 8)
        assert ps._macho_is_x86_64_only(x86) and not ps._macho_is_x86_64_only(arm)


@check("2026-12-17: Selenium sets aside a credentialed CDP endpoint from .env, refuses a typed one")
def _():
    src = (ROOT / "selenium_scraper.py").read_text(encoding="utf-8")
    assert '_cdp_endpoint_source' in src and "set aside" in src
    assert "answered HTTP 407" in src and '"proxy_auth_failed"' in src


@check("2026-12-17: a batch where every route failed or was partial but rows exist is partial (6), not complete")
def _():
    import batch_scraper as bs
    outs = [bs.RouteOutcome(route=r, exit_code=c, via="2captcha", rows=n)
            for r, c, n in (("A", 5, 0), ("B", 6, 10), ("C", 5, 0))]
    kw = bs.batch_outcome(outs, have_rows=True)
    with tempfile.TemporaryDirectory() as td:
        code = output_writer.finish_run(products=[_one_row()], out_path=os.path.join(td, "b.json"),
                                        fmt="json", engine="batch", url="r", allow_empty=False,
                                        started_at=0.0, **kw)
    assert code == 6, code

_NET_URL = "https://www.skyscanner.net/transport/flights/lhr/jfk/270315/?adults=2&cabinclass=business&currency=GBP"


@check("2026-12-23: --url accepts skyscanner sites and day searches only")
def _():
    import argparse as _ap
    bad = lambda u: fp.search_args_problem(_ap.Namespace(url=u))
    tail = "/transport/flights/lhr/jfk/270315/"
    for host in ("skyscanner.net", "www.skyscanner.net", "ru.skyscanner.com", "www.skyscanner.com.au", "www.skyscanner.de"):
        assert bad("https://" + host + tail) is None, host
    for host in ("skyscanner.evil.com", "www.skyscanner.evil.com", "notskyscanner.net", "skyscanner.net.evil.com",
                 "evil.com"):
        assert "got host" in bad("https://" + host + tail), host
    assert "https://" in bad("www.skyscanner.net" + tail)
    for path in ("/", "/transport/flights/lhr/jfk/", "/transport/flights/lhr/jfk/271345/",
                 "/transport/flights/lhr/jfk/270322/270315/", tail + "?adults=x"):
        assert bad("https://www.skyscanner.net" + path), path


@check("2026-12-23: a --url run records the URL's own search in every engine, and says which flags it ignored")
def _():
    for name in ("playwright_scraper", "puppeteer_scraper", "selenium_scraper"):
        mod = importlib.import_module(name)
        args = mod.build_arg_parser().parse_args(["--url", _NET_URL, "--adults", "3", "--origin", "LHR"])
        assert fp.adopt_url_search(args) == ["--adults"], name
        assert (args.origin, args.destination, args.depart_date, args.return_date, args.adults, args.cabin_class,
                args.currency) == ("LHR", "JFK", "2027-03-15", None, 2, "business", "GBP"), (name, args)
        src = (ROOT / f"{name}.py").read_text(encoding="utf-8")
        assert src.count("fp.in_market(merged, start_url)") == 2 and "fp.adopt_url_search(args)" in src, name
        args = mod.build_arg_parser().parse_args(["--origin", "LHR", "--destination", "JFK", "--depart-date",
                                                  "2027-03-15", "--market", "net"])
        assert mod._resolve_start_url(args).startswith("https://www.skyscanner.net/transport/flights/LHR/JFK/270315/")
        args.market = "com"
        assert mod._resolve_start_url(args).startswith("https://www.skyscanner.com/"), name


def _fixture_rows(url):
    data = json.loads((ROOT / "fixtures" / "web_unified_search_lhr_jfk_trimmed.json").read_text(encoding="utf-8"))
    s = fp.parse_search_url(url)
    rows = fp.parse_search_json(data, origin=s["origin"], destination=s["destination"], depart_date=s["depart_date"],
                                cabin_class=s["cabin_class"], adults=s["adults"]).products
    assert rows
    return fp.in_market(rows, url)


@check("2026-12-23: .net rows carry their own source, sku and links; .com rows are unchanged")
def _():
    net = _fixture_rows("https://www.skyscanner.net/transport/flights/lhr/jfk/270315/")
    com = _fixture_rows("https://www.skyscanner.com/transport/flights/lhr/jfk/270315/")
    for n, c in zip(net, com):
        assert (n.source, c.source) == ("skyscanner.net", "skyscanner.com")
        assert n.sku == c.sku + "-net" and n.price == c.price
        assert n.product_url.startswith("https://www.skyscanner.net/transport_deeplink/"), n.product_url
        assert c.product_url.startswith("https://www.skyscanner.com/transport_deeplink/"), c.product_url


@check("2026-12-23: diff_runs refuses two sites, two --url routes, and old files with no route recorded")
def _():
    import diff_runs
    com = _fixture_rows("https://www.skyscanner.com/transport/flights/lhr/jfk/270315/")
    net = _fixture_rows("https://www.skyscanner.net/transport/flights/lhr/jfk/270315/")
    bcn = _fixture_rows("https://www.skyscanner.net/transport/flights/lhr/bcn/270315/")
    old = [dataclasses.replace(r, origin=None, destination=None, depart_date=None) for r in com]
    with tempfile.TemporaryDirectory() as td:
        paths = []
        for i, rows in enumerate((com, net, bcn, old)):
            paths.append(os.path.join(td, f"{i}.json"))
            output_writer.finish_run(products=rows, out_path=paths[-1], fmt="json", engine="t", url="u",
                                     pages_requested=1, pages_completed=1, failed_pages=None, blocked=False,
                                     remote_api_error=False, allow_empty=False, started_at=0.0)
        assert diff_runs.diff(paths[1], paths[1])["added"] == []
        paths.append(os.path.join(td, "old.csv"))
        output_writer.finish_run(products=old, out_path=paths[-1], fmt="csv", engine="t", url="u",
                                 pages_requested=1, pages_completed=1, failed_pages=None, blocked=False,
                                 remote_api_error=False, allow_empty=False, started_at=0.0)
        for a, b, word in ((0, 1, "source"), (1, 2, "destination"), (3, 3, "not recorded"), (4, 4, "not recorded")):
            try:
                diff_runs.diff(paths[a], paths[b])
            except SystemExit as exc:
                assert word in str(exc), exc
            else:
                raise AssertionError((a, b))


@check("2026-12-23: --scraper-api with no flights on the page is exit 5 (search_api_not_received), not 'no flights'")
def _():
    from types import SimpleNamespace
    page = "<html><title>Cheap flights</title><div id='root'>" + "x" * 6000 + "</div></html>"
    for name in ("playwright_scraper", "puppeteer_scraper", "selenium_scraper"):
        mod = importlib.import_module(name)
        driver = {"playwright_scraper": "playwright", "puppeteer_scraper": "pyppeteer",
                  "selenium_scraper": "selenium"}[name]
        if importlib.util.find_spec(driver) is None:
            continue
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "o.json")
            args = mod.build_arg_parser().parse_args(["--url", _NET_URL, "--scraper-api", "--twocaptcha-key", "k",
                                                      "--out", out, "--allow-empty"])
            with mock.patch.object(mod.TwoCaptchaClient, "scrape_url",
                                   return_value=SimpleNamespace(body=page, target_status=200)):
                code = mod.run(args)
                code = asyncio.run(code) if asyncio.iscoroutine(code) else code
            meta = json.loads(Path(out + ".meta.json").read_text(encoding="utf-8"))
        assert code == 5 and meta["stop_reason"] == "search_api_not_received", (name, code, meta)


@check("2026-12-23: batch routes take a market column, refuse an unknown one")
def _():
    import batch_scraper as bs
    with tempfile.TemporaryDirectory() as td:
        f = os.path.join(td, "r.csv")
        Path(f).write_text("origin,destination,depart_date,market\nLHR,JFK,2027-03-15,net\nLHR,JFK,2027-03-15,\n")
        routes = bs.load_routes(f)
        assert routes[0]["market"] == "net" and "market" not in routes[1]
        argv = bs.engine_argv(routes[0], out="o.json", max_results=5)
        assert argv[argv.index("--market") + 1] == "net"
        assert bs.route_label(routes[0]) != bs.route_label(routes[1])
        Path(f).write_text("origin,destination,depart_date,market\nLHR,JFK,2027-03-15,xx\n")
        try:
            bs.load_routes(f)
        except ValueError as exc:
            assert "market" in str(exc)
        else:
            raise AssertionError("unknown market accepted")


if __name__ == "__main__":
    sys.exit(run())
