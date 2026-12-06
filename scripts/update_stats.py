#!/usr/bin/env python3
"""Build the public stats.json for ventpro.com.

Housecall Pro definition (authoritative):
  jobs_completed = work_status completed, deleted_at empty,
                   outstanding_balance <= 0.0001, total_amount > 0.
  homes_served   = unique customer ids on those jobs.

The Google step reads Place Details (rating and userRatingCount) only.
Nothing here writes to Housecall Pro or Google.

Prints aggregate counts only. Never prints the API keys, place ids,
customer records, or job payloads.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# Exact snapshot from 2026-12-06. Published totals never fall below this
# or below the totals already published, whichever is higher.
FLOOR_JOBS = 9617
FLOOR_HOMES = 5759
FLOOR_UPDATED_AT = "2026-12-06T17:18:42Z"

HCP_URL = "https://api.housecallpro.com/jobs"
PLACES_URL = "https://places.googleapis.com/v1/places/"
PLACES_FIELD_MASK = "rating,userRatingCount"
REVIEW_MAX_AGE_SECONDS = 24 * 60 * 60
USER_AGENT = "VentProLiveStats/1.0"
ISO_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
CITIES = ("prescott", "phoenix")
MAX_STATS_BYTES = 4000


class ApiError(Exception):
    def __init__(self, service: str, status) -> None:
        super().__init__(f"{service} request failed ({status})")
        self.service = service
        self.status = status


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so the API key cannot be sent to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ApiError("API", f"redirect {code}")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def format_time(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def warn(message: str) -> None:
    print(f"::warning::{message}", flush=True)


def log(message: str) -> None:
    print(message, flush=True)


def opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(NoRedirect)


def read_json(response) -> dict:
    payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise ApiError("API", "unexpected payload")
    return payload


def request_json(req: urllib.request.Request, service: str, retries: int, sleep) -> dict:
    last_status = "network"
    for attempt in range(retries):
        try:
            with opener().open(req, timeout=90) as response:
                return read_json(response)
        except urllib.error.HTTPError as exc:
            last_status = exc.code
            try:
                exc.read()
            except Exception:
                pass
            if exc.code in (429, 500, 502, 503, 504) and attempt + 1 < retries:
                sleep(2 + 2 * attempt)
                continue
            raise ApiError(service, exc.code) from None
        except ApiError:
            raise
        except Exception:
            last_status = "network"
            if attempt + 1 < retries:
                sleep(1 + attempt)
                continue
            raise ApiError(service, "network") from None
    raise ApiError(service, last_status)


def hcp_page(params: dict, key: str, sleep=time.sleep) -> dict:
    url = HCP_URL + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Token {key}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="GET",
    )
    return request_json(req, "Housecall Pro", retries=6, sleep=sleep)


def is_counted_job(job: dict) -> bool:
    if not isinstance(job, dict):
        return False
    if job.get("deleted_at"):
        return False
    balance = float(job.get("outstanding_balance") or 0)
    amount = float(job.get("total_amount") or 0)
    return balance <= 0.0001 and amount > 0


def customer_id(job: dict):
    customer = job.get("customer")
    if not isinstance(customer, dict):
        return None
    cid = customer.get("id")
    if isinstance(cid, bool) or not isinstance(cid, (str, int)):
        return None
    if isinstance(cid, str) and not cid.strip():
        return None
    return cid


def count_jobs(fetch_page) -> dict:
    """Walk completed jobs. fetch_page receives the query params and returns one page."""
    page = 1
    jobs = 0
    homes: set = set()
    while True:
        if page > 5000:
            raise ApiError("Housecall Pro", "too many pages")
        payload = fetch_page(
            {"work_status[]": "completed", "page": page, "page_size": 100}
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise ApiError("Housecall Pro", "unexpected payload")
        if "total_pages" not in payload:
            raise ApiError("Housecall Pro", "unexpected payload")
        for job in payload["jobs"]:
            if not is_counted_job(job):
                continue
            jobs += 1
            cid = customer_id(job)
            if cid is not None:
                homes.add(cid)
        total_pages = int(payload["total_pages"])
        if page >= total_pages:
            break
        page += 1
    return {"jobs_completed": jobs, "homes_served": len(homes)}


def clean_place_id(value: str | None) -> str:
    text = (value or "").strip()
    if not text or len(text) > 512:
        return ""
    if any(ch.isspace() or ord(ch) < 32 for ch in text):
        return ""
    return text


def fetch_place(place_id: str, key: str, sleep=time.sleep) -> dict:
    safe_id = urllib.parse.quote(place_id, safe="")
    url = PLACES_URL + safe_id
    req = urllib.request.Request(
        url,
        headers={
            "X-Goog-Api-Key": key,
            "X-Goog-FieldMask": PLACES_FIELD_MASK,
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="GET",
    )
    payload = request_json(req, "Google Places", retries=4, sleep=sleep)
    if "rating" not in payload or "userRatingCount" not in payload:
        raise ApiError("Google Places", "missing rating fields")
    rating = round(float(payload["rating"]), 1)
    count = payload["userRatingCount"]
    if isinstance(count, bool) or not isinstance(count, int):
        raise ApiError("Google Places", "unexpected review count")
    if rating < 1 or rating > 5 or count < 0:
        raise ApiError("Google Places", "unexpected rating")
    return {"rating": rating, "count": count}


def reviews_configured(env: dict) -> bool:
    key = (env.get("GOOGLE_PLACES_API_KEY") or "").strip()
    prescott = clean_place_id(env.get("PLACE_ID_PRESCOTT"))
    phoenix = clean_place_id(env.get("PLACE_ID_PHOENIX"))
    return bool(key and prescott and phoenix)


def review_timestamp(reviews: dict, city: str):
    block = reviews.get(city) if isinstance(reviews, dict) else None
    if not isinstance(block, dict):
        return None
    stamp = block.get("updated_at")
    if not isinstance(stamp, str):
        return None
    try:
        return parse_time(stamp)
    except ValueError:
        return None


def reviews_due(previous: dict | None, now: datetime, force: bool) -> bool:
    if force:
        return True
    reviews = (previous or {}).get("reviews")
    if not isinstance(reviews, dict):
        return True
    times = [review_timestamp(reviews, city) for city in CITIES]
    if any(moment is None for moment in times):
        return True
    oldest = min(times)
    return (now - oldest).total_seconds() >= REVIEW_MAX_AGE_SECONDS


def valid_review_block(block) -> bool:
    if not isinstance(block, dict) or set(block) - {"rating", "count", "updated_at"}:
        return False
    rating = block.get("rating")
    count = block.get("count")
    stamp = block.get("updated_at")
    if isinstance(rating, bool) or not isinstance(rating, (int, float)):
        return False
    if isinstance(count, bool) or not isinstance(count, int):
        return False
    if not isinstance(stamp, str):
        return False
    try:
        parse_time(stamp)
    except ValueError:
        return False
    return count >= 0 and 1 <= float(rating) <= 5


def merge_reviews(previous: dict | None, fetched: dict | None, now: datetime) -> dict | None:
    old = (previous or {}).get("reviews") if isinstance(previous, dict) else None
    old_ok = isinstance(old, dict) and all(valid_review_block(old.get(city)) for city in CITIES)
    if fetched is None:
        return old if old_ok else None
    merged = {}
    stamp = format_time(now)
    for city in CITIES:
        fresh = fetched.get(city)
        if not fresh:
            return old if old_ok else None
        count = fresh["count"]
        if old_ok:
            count = max(count, int(old[city]["count"]))
        merged[city] = {
            "rating": float(fresh["rating"]),
            "count": int(count),
            "updated_at": stamp,
        }
    return merged


def floor_counts(previous: dict | None) -> dict:
    jobs = FLOOR_JOBS
    homes = FLOOR_HOMES
    updated = FLOOR_UPDATED_AT
    if previous:
        jobs = max(jobs, int(previous["jobs_completed"]))
        homes = max(homes, int(previous["homes_served"]))
        updated = previous.get("updated_at") or updated
    return {
        "jobs_completed": jobs,
        "homes_served": homes,
        "updated_at": format_time(parse_time(updated)),
    }


def build_stats(
    previous: dict | None,
    env: dict,
    now: datetime,
    *,
    fetch_page=None,
    fetch_place_fn=None,
    force_reviews: bool = False,
) -> dict:
    base = floor_counts(previous)
    hcp_key = (env.get("HCP_API_KEY") or "").strip()
    if not hcp_key:
        warn("HCP_API_KEY is not set. Job and home counts were left unchanged.")
    else:
        try:
            if fetch_page is None:
                fresh = count_jobs(lambda params: hcp_page(params, hcp_key))
            else:
                fresh = count_jobs(fetch_page)
        except ApiError as exc:
            warn(f"{exc}. Published job and home counts were left unchanged.")
        except Exception:
            warn(
                "Housecall Pro response could not be read. "
                "Published job and home counts were left unchanged."
            )
        else:
            base["jobs_completed"] = max(base["jobs_completed"], int(fresh["jobs_completed"]))
            base["homes_served"] = max(base["homes_served"], int(fresh["homes_served"]))
            base["updated_at"] = format_time(now)
            log(
                f"Housecall Pro counts: jobs_completed={base['jobs_completed']} "
                f"homes_served={base['homes_served']}"
            )

    reviews = merge_reviews(previous, None, now)
    if not reviews_configured(env):
        log(
            "Google reviews skipped: GOOGLE_PLACES_API_KEY, PLACE_ID_PRESCOTT, "
            "or PLACE_ID_PHOENIX is not set. Existing review numbers were kept."
        )
    elif not reviews_due(previous, now, force_reviews):
        log("Google reviews are current. Next read is after 24 hours.")
    else:
        place_key = (env.get("GOOGLE_PLACES_API_KEY") or "").strip()
        ids = {
            "prescott": clean_place_id(env.get("PLACE_ID_PRESCOTT")),
            "phoenix": clean_place_id(env.get("PLACE_ID_PHOENIX")),
        }
        fetched = {}
        failed = False
        for city in CITIES:
            try:
                getter = fetch_place_fn or fetch_place
                fetched[city] = getter(ids[city], place_key)
            except ApiError as exc:
                failed = True
                warn(f"{city} Google reviews were not updated ({exc}). Previous review numbers were kept.")
            except Exception:
                failed = True
                warn(f"{city} Google reviews were not updated. Previous review numbers were kept.")
        if failed:
            pass
        else:
            reviews = merge_reviews(previous, fetched, now)
            log("Google reviews updated for Prescott and Phoenix.")

    stats = {
        "jobs_completed": int(base["jobs_completed"]),
        "homes_served": int(base["homes_served"]),
        "updated_at": base["updated_at"],
    }
    if reviews:
        stats["reviews"] = {
            city: {
                "rating": round(float(reviews[city]["rating"]), 1),
                "count": int(reviews[city]["count"]),
                "updated_at": format_time(parse_time(reviews[city]["updated_at"])),
            }
            for city in CITIES
        }
    return validate_public(stats, previous)


def validate_public(stats: dict, previous: dict | None) -> dict:
    allowed = {"jobs_completed", "homes_served", "updated_at", "reviews"}
    if set(stats) - allowed:
        raise SystemExit("refusing to publish unexpected stats fields")
    for key in ("jobs_completed", "homes_served"):
        value = stats.get(key)
        if type(value) is not int or value < 1:
            raise SystemExit(f"refusing to publish invalid {key}")
    if not isinstance(stats.get("updated_at"), str) or not ISO_Z.match(stats["updated_at"]):
        raise SystemExit("refusing to publish invalid updated_at")
    if previous:
        if stats["jobs_completed"] < int(previous["jobs_completed"]):
            raise SystemExit("refusing to publish a lower jobs_completed")
        if stats["homes_served"] < int(previous["homes_served"]):
            raise SystemExit("refusing to publish a lower homes_served")
        old_reviews = previous.get("reviews")
        if isinstance(old_reviews, dict) and "reviews" not in stats:
            raise SystemExit("refusing to drop review fields")
        if isinstance(old_reviews, dict) and "reviews" in stats:
            for city in CITIES:
                old_block = old_reviews.get(city) or {}
                new_block = stats["reviews"].get(city) or {}
                if not old_block:
                    continue
                if "count" in old_block and int(new_block.get("count", -1)) < int(old_block["count"]):
                    raise SystemExit(f"refusing to publish a lower review count for {city}")
    reviews = stats.get("reviews")
    if reviews is not None:
        if set(reviews) != set(CITIES):
            raise SystemExit("refusing to publish partial review cities")
        for city in CITIES:
            block = reviews[city]
            if set(block) != {"rating", "count", "updated_at"}:
                raise SystemExit("refusing to publish unexpected review fields")
            if type(block["count"]) is not int or block["count"] < 0:
                raise SystemExit("refusing to publish invalid review count")
            if not isinstance(block["rating"], (int, float)) or isinstance(block["rating"], bool):
                raise SystemExit("refusing to publish invalid rating")
            if not ISO_Z.match(block["updated_at"]):
                raise SystemExit("refusing to publish invalid review timestamp")
    encoded = dumps(stats)
    if len(encoded.encode("utf-8")) > MAX_STATS_BYTES or "@" in encoded:
        raise SystemExit("refusing to publish stats.json")
    return stats


def dumps(stats: dict) -> str:
    return json.dumps(stats, indent=2, ensure_ascii=True) + "\n"


def load_previous(path: str | None) -> dict | None:
    if not path:
        return None
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError):
        raise SystemExit("Previous stats.json could not be read. Nothing was published.")
    if not isinstance(payload, dict):
        raise SystemExit("Previous stats.json could not be read. Nothing was published.")
    try:
        jobs = payload["jobs_completed"]
        homes = payload["homes_served"]
        if type(jobs) is not int or type(homes) is not int:
            raise TypeError
        if jobs < 1 or homes < 1:
            raise ValueError
        parse_time(payload["updated_at"])
    except (KeyError, TypeError, ValueError):
        raise SystemExit("Previous stats.json could not be read. Nothing was published.")
    reviews = payload.get("reviews")
    if reviews is not None:
        if not isinstance(reviews, dict) or not all(
            valid_review_block(reviews.get(city)) for city in CITIES
        ):
            raise SystemExit("Previous stats.json could not be read. Nothing was published.")
    return payload


def truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes"}


def write_stats(path: str, stats: dict) -> None:
    text = dumps(stats)
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(temporary, path)


def main(argv: list[str] | None = None, env: dict | None = None, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the public Vent Pro stats.json")
    parser.add_argument("--previous", default="")
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    environment = os.environ if env is None else env
    moment = now or utc_now()
    previous = load_previous(args.previous or None)
    stats = build_stats(
        previous,
        environment,
        moment,
        force_reviews=truthy(environment.get("REVIEWS_FORCE")),
    )
    write_stats(args.output, stats)
    log(
        f"Wrote stats.json jobs_completed={stats['jobs_completed']} "
        f"homes_served={stats['homes_served']}"
    )
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY") if environment is os.environ else ""
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as handle:
            handle.write(f"jobs_completed: {stats['jobs_completed']}  \n")
            handle.write(f"homes_served: {stats['homes_served']}  \n")
            if "reviews" in stats:
                handle.write("reviews: included  \n")
            else:
                handle.write("reviews: not included  \n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ApiError as exc:
        warn(str(exc))
        sys.exit(1)
