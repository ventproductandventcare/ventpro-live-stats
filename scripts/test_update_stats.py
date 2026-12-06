#!/usr/bin/env python3
"""Tests for the public stats builder. No network. No real customer data."""

import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import update_stats as stats

NOW = datetime(2026, 12, 6, 18, 0, 0, tzinfo=timezone.utc)
SECRET = "super-secret-hcp-key"
PLACES_SECRET = "super-secret-places-key"
EMAIL = "pat.customer@example.com"
NAME = "Pat Customer"
PHONE = "928-555-0100"
ADDRESS = "123 Hidden Ridge Road"


def job(cid, amount=150, balance=0, deleted=None, **extra):
    payload = {
        "id": f"job-{cid}",
        "work_status": "completed",
        "deleted_at": deleted,
        "outstanding_balance": balance,
        "total_amount": amount,
        "customer": {
            "id": cid,
            "name": NAME,
            "email": EMAIL,
            "mobile_number": PHONE,
            "addresses": [{"street": ADDRESS}],
        },
        "description": "dryer vent cleaning",
    }
    payload.update(extra)
    return payload


def page(jobs, total_pages=1):
    return {"jobs": jobs, "total_pages": total_pages, "total_items": len(jobs)}


class CountTests(unittest.TestCase):
    def test_definition(self):
        pages = [
            page(
                [
                    job("a"),
                    job("a", amount=80),
                    job("b", balance=0.0001),
                    job("c", balance=0.0002),
                    job("d", amount=0),
                    job("e", deleted="2026-01-01T00:00:00Z"),
                    job("f", amount="225.50", balance="0.00"),
                    {"deleted_at": None, "outstanding_balance": 0, "total_amount": 40},
                    "not-a-job",
                ]
            )
        ]

        def fetch(params):
            self.assertEqual(params["work_status[]"], "completed")
            self.assertEqual(params["page_size"], 100)
            return pages.pop(0)

        counted = stats.count_jobs(fetch)
        # a twice, b, f, and the job with no customer. c has a balance, d is $0, e is deleted.
        self.assertEqual(counted, {"jobs_completed": 5, "homes_served": 3})

    def test_pages_and_midway_failure_discards_partial(self):
        def fetch(params):
            if params["page"] == 1:
                return page([job("a"), job("b")], total_pages=2)
            raise stats.ApiError("Housecall Pro", 500)

        with self.assertRaises(stats.ApiError):
            stats.count_jobs(fetch)

    def test_stops_at_last_page(self):
        seen = []

        def fetch(params):
            seen.append(params["page"])
            if params["page"] == 1:
                return page([job(1), job(1)], total_pages=2)
            return page([job(2)], total_pages=2)

        counted = stats.count_jobs(fetch)
        self.assertEqual(seen, [1, 2])
        self.assertEqual(counted["jobs_completed"], 3)
        self.assertEqual(counted["homes_served"], 2)


class MergeTests(unittest.TestCase):
    def test_floor_when_api_is_lower_or_missing(self):
        env = {"HCP_API_KEY": SECRET}

        def fetch(params):
            return page([job("only")])

        built = stats.build_stats(None, env, NOW, fetch_page=fetch)
        self.assertEqual(built["jobs_completed"], stats.FLOOR_JOBS)
        self.assertEqual(built["homes_served"], stats.FLOOR_HOMES)
        self.assertEqual(built["updated_at"], "2026-12-06T18:00:00Z")
        self.assertNotIn("reviews", built)

    def test_monotonic_each_field_and_timestamp_on_success(self):
        previous = {
            "jobs_completed": 9700,
            "homes_served": 5800,
            "updated_at": "2026-12-06T17:18:42Z",
        }
        # Many jobs, one customer. Job total rises. Home total stays at the published number.
        def fetch(params):
            return page([job("same") for _ in range(9800)])

        built = stats.build_stats(previous, {"HCP_API_KEY": SECRET}, NOW, fetch_page=fetch)
        self.assertEqual(built["jobs_completed"], 9800)
        self.assertEqual(built["homes_served"], 5800)
        self.assertEqual(built["updated_at"], "2026-12-06T18:00:00Z")

    def test_api_failure_keeps_previous_and_does_not_publish_zeros(self):
        previous = {
            "jobs_completed": 9700,
            "homes_served": 5800,
            "updated_at": "2026-12-06T17:18:42Z",
            "reviews": {
                "prescott": {"rating": 5.0, "count": 40, "updated_at": "2026-12-05T18:00:00Z"},
                "phoenix": {"rating": 5.0, "count": 60, "updated_at": "2026-12-05T18:00:00Z"},
            },
        }

        def fetch(params):
            raise stats.ApiError("Housecall Pro", 503)

        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            built = stats.build_stats(previous, {"HCP_API_KEY": SECRET}, NOW, fetch_page=fetch)
        self.assertEqual(built["jobs_completed"], 9700)
        self.assertEqual(built["homes_served"], 5800)
        self.assertEqual(built["updated_at"], "2026-12-06T17:18:42Z")
        self.assertEqual(built["reviews"]["prescott"]["count"], 40)
        self.assertNotIn(SECRET, buf.getvalue())
        self.assertNotIn(EMAIL, buf.getvalue())

    def test_missing_key_keeps_previous(self):
        previous = {
            "jobs_completed": 9617,
            "homes_served": 5759,
            "updated_at": "2026-12-06T17:18:42Z",
        }
        built = stats.build_stats(previous, {}, NOW, fetch_page=lambda params: page([job("a")] * 3))
        self.assertEqual(built["jobs_completed"], 9617)
        self.assertEqual(built["updated_at"], "2026-12-06T17:18:42Z")

    def test_output_has_no_customer_fields(self):
        def fetch(params):
            return page([job("a")])

        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            built = stats.build_stats(None, {"HCP_API_KEY": SECRET}, NOW, fetch_page=fetch)
        encoded = stats.dumps(built)
        for secret in (SECRET, EMAIL, NAME, PHONE, ADDRESS, "dryer vent"):
            self.assertNotIn(secret, encoded)
            self.assertNotIn(secret, buf.getvalue())
        self.assertEqual(set(built), {"jobs_completed", "homes_served", "updated_at"})


class ReviewTests(unittest.TestCase):
    def previous(self, age_hours=1, count=10, rating=5.0):
        stamp = stats.format_time(NOW - timedelta(hours=age_hours))
        return {
            "jobs_completed": 9617,
            "homes_served": 5759,
            "updated_at": "2026-12-06T17:18:42Z",
            "reviews": {
                "prescott": {"rating": rating, "count": count, "updated_at": stamp},
                "phoenix": {"rating": rating, "count": count + 5, "updated_at": stamp},
            },
        }

    def env(self):
        return {
            "HCP_API_KEY": "",
            "GOOGLE_PLACES_API_KEY": PLACES_SECRET,
            "PLACE_ID_PRESCOTT": "ChIJprescott",
            "PLACE_ID_PHOENIX": "ChIJphoenix",
        }

    def test_skips_cleanly_when_any_credential_missing(self):
        previous = self.previous()
        for missing in ("GOOGLE_PLACES_API_KEY", "PLACE_ID_PRESCOTT", "PLACE_ID_PHOENIX"):
            env = self.env()
            env[missing] = "  "
            built = stats.build_stats(previous, env, NOW, force_reviews=True)
            self.assertEqual(built["reviews"], previous["reviews"])

    def test_fresh_reviews_are_not_reread_until_a_day_passes(self):
        calls = []

        def fetch_place(place_id, key):
            calls.append(place_id)
            return {"rating": 4.8, "count": 1}

        built = stats.build_stats(
            self.previous(age_hours=2),
            self.env(),
            NOW,
            fetch_place_fn=fetch_place,
            force_reviews=False,
        )
        self.assertEqual(calls, [])
        self.assertEqual(built["reviews"]["prescott"]["count"], 10)

    def test_stale_reviews_refresh_and_count_cannot_fall(self):
        def fetch_place(place_id, key):
            self.assertEqual(key, PLACES_SECRET)
            return {"rating": 4.9, "count": 3}

        built = stats.build_stats(
            self.previous(age_hours=25, count=10, rating=5.0),
            self.env(),
            NOW,
            fetch_place_fn=fetch_place,
        )
        self.assertEqual(built["reviews"]["prescott"]["rating"], 4.9)
        self.assertEqual(built["reviews"]["prescott"]["count"], 10)
        self.assertEqual(built["reviews"]["phoenix"]["count"], 15)
        self.assertEqual(built["reviews"]["prescott"]["updated_at"], "2026-12-06T18:00:00Z")

    def test_manual_force_refreshes_early_and_count_can_rise(self):
        def fetch_place(place_id, key):
            return {"rating": 5, "count": 30 if "prescott" in place_id else 40}

        built = stats.build_stats(
            self.previous(age_hours=1),
            self.env(),
            NOW,
            fetch_place_fn=fetch_place,
            force_reviews=True,
        )
        self.assertEqual(built["reviews"]["prescott"]["count"], 30)
        self.assertEqual(built["reviews"]["phoenix"]["count"], 40)
        self.assertEqual(built["reviews"]["prescott"]["rating"], 5.0)

    def test_one_city_failing_keeps_both_previous_values(self):
        def fetch_place(place_id, key):
            if "phoenix" in place_id:
                raise stats.ApiError("Google Places", 403)
            return {"rating": 5.0, "count": 99}

        previous = self.previous()
        built = stats.build_stats(
            previous, self.env(), NOW, fetch_place_fn=fetch_place, force_reviews=True
        )
        self.assertEqual(built["reviews"], previous["reviews"])

    def test_failure_with_no_previous_omits_reviews(self):
        def fetch_place(place_id, key):
            raise stats.ApiError("Google Places", 500)

        built = stats.build_stats(
            None, self.env(), NOW, fetch_place_fn=fetch_place, force_reviews=True
        )
        self.assertNotIn("reviews", built)
        self.assertEqual(built["jobs_completed"], stats.FLOOR_JOBS)

    def test_blank_place_id_is_treated_as_missing(self):
        env = self.env()
        env["PLACE_ID_PHOENIX"] = "bad id"
        built = stats.build_stats(self.previous(), env, NOW, force_reviews=True)
        self.assertEqual(built["reviews"]["phoenix"]["count"], 15)


class HttpTests(unittest.TestCase):
    def test_places_request_is_get_and_key_stays_out_of_the_url(self):
        seen = {}

        class Response:
            def read(self):
                return json.dumps({"rating": 5, "userRatingCount": 12}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_open(opener, req, timeout=0):
            seen["url"] = req.full_url
            seen["method"] = req.get_method()
            seen["headers"] = {k.lower(): v for k, v in req.header_items()}
            return Response()

        with mock.patch.object(urllib.request.OpenerDirector, "open", fake_open):
            result = stats.fetch_place("ChIJ abc", PLACES_SECRET, sleep=lambda n: None)
        self.assertEqual(result, {"rating": 5.0, "count": 12})
        self.assertEqual(seen["method"], "GET")
        self.assertIn("ChIJ%20abc", seen["url"])
        self.assertNotIn(PLACES_SECRET, seen["url"])
        self.assertNotIn("key=", seen["url"].lower())
        self.assertEqual(seen["headers"]["x-goog-fieldmask"], "rating,userRatingCount")
        self.assertEqual(seen["headers"]["x-goog-api-key"], PLACES_SECRET)
        self.assertNotIn("reviews", seen["headers"]["x-goog-fieldmask"])

    def test_hcp_retries_then_stops_on_auth_error_without_reading_secrets_aloud(self):
        calls = {"n": 0}

        def fake_open(opener, req, timeout=0):
            calls["n"] += 1
            raise urllib.error.HTTPError(req.full_url, 401, "no", hdrs=None, fp=io.BytesIO(b'{"api_key":"super-secret-hcp-key"}'))

        buf = io.StringIO()
        with mock.patch.object(urllib.request.OpenerDirector, "open", fake_open):
            with mock.patch("sys.stdout", buf):
                with self.assertRaises(stats.ApiError) as caught:
                    stats.hcp_page({"page": 1}, SECRET, sleep=lambda n: None)
        self.assertEqual(calls["n"], 1)
        self.assertIn("401", str(caught.exception))
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertNotIn(SECRET, buf.getvalue())

    def test_redirect_is_not_followed(self):
        hit = {"second": 0}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.startswith("/jobs"):
                    self.send_response(302)
                    self.send_header("Location", "http://127.0.0.1:%d/steal" % self.server.server_address[1])
                    self.end_headers()
                    return
                hit["second"] += 1
                body = b'{"jobs":[],"total_pages":1}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, fmt, *args):
                return

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        try:
            with mock.patch.object(stats, "HCP_URL", f"http://127.0.0.1:{port}/jobs"):
                with self.assertRaises(stats.ApiError):
                    stats.hcp_page({"page": 1}, SECRET, sleep=lambda n: None)
        finally:
            server.shutdown()
        self.assertEqual(hit["second"], 0)

    def test_retries_transient_hcp_status(self):
        calls = {"n": 0}

        class Response:
            def read(self):
                return json.dumps(page([job("a")])).encode()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_open(opener, req, timeout=0):
            calls["n"] += 1
            if calls["n"] < 3:
                raise urllib.error.HTTPError(req.full_url, 503, "busy", hdrs=None, fp=io.BytesIO(b"no"))
            self.assertIn("Token ", req.get_header("Authorization"))
            self.assertNotIn(SECRET, req.full_url)
            return Response()

        with mock.patch.object(urllib.request.OpenerDirector, "open", fake_open):
            payload = stats.hcp_page({"page": 1}, SECRET, sleep=lambda n: None)
        self.assertEqual(calls["n"], 3)
        self.assertEqual(payload["total_pages"], 1)


class FileTests(unittest.TestCase):
    def test_corrupt_previous_publishes_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "previous.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("{")
            with self.assertRaises(SystemExit):
                stats.load_previous(path)

    def test_main_writes_floor_without_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            output = os.path.join(directory, "stats.json")
            self._assert_floor_file(output)

    def _assert_floor_file(self, output):
        code = stats.main(["--output", output], env={}, now=NOW)
        self.assertEqual(code, 0)
        written = json.loads(open(output, encoding="utf-8").read())
        self.assertEqual(written["jobs_completed"], 9617)
        self.assertEqual(written["homes_served"], 5759)
        self.assertEqual(written["updated_at"], "2026-12-06T17:18:42Z")
        self.assertNotIn("reviews", written)

    def test_embed_snippet_points_at_the_public_file(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        html = open(os.path.join(root, "embed", "stats-strip.html"), encoding="utf-8").read()
        self.assertIn("https://ventproductandventcare.github.io/ventpro-live-stats/stats.json", html)
        self.assertIn("9,617", html)
        self.assertIn("5,759", html)
        self.assertIn('id="vp-review-template"', html)
        self.assertIn('Google reviews', html)
        self.assertNotIn("<script src", html.lower())
        self.assertNotIn(EMAIL, html)


if __name__ == "__main__":
    unittest.main()
