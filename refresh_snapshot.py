"""Refresh docs/jobs_snapshot.json, the data behind the web demo, with live cvkeskus.ee ads.

All network access goes through job_radar (search_jobs and job_details), so the host allowlist, the
one-request-per-second limit and the response size cap apply here too.

Fail-safe: on a network error, or when fewer than MIN_JOBS ads are usable, the script exits non-zero and
leaves the existing snapshot file untouched.
"""

from __future__ import annotations

import datetime as dt
import http.client
import json
import os
import pathlib
import re
import sys
import tempfile
import urllib.error
from zoneinfo import ZoneInfo

import job_radar

SNAPSHOT_PATH = pathlib.Path(__file__).resolve().parent / "docs" / "jobs_snapshot.json"
SOURCE = "cvkeskus.ee"
MIN_JOBS = 3
MAX_JOBS = 12
MAX_PER_COMPANY = 2
MAX_DETAIL_REQUESTS = 35
# An ad with fewer lines is usually just an image or a PDF, with nothing to score.
MIN_BULLETS = 3
PAGES = 4
# search_jobs matches these as substrings of the ad's URL slug.
DEVELOPER_WORDS = ["arendaja", "developer", "programmeerija", "software", "tehisaru", "ai-", "-ai-", "mlai", "devops", "arhitekt", "architect"]
AI_TOKENS = {"ai", "ml", "mlai", "llm", "tehisaru", "tehisintellekti"}
DEVELOPER_TOKENS = {"developer", "programmeerija", "software", "devops", "devsecops", "backend", "frontend", "fullstack"}
IT_TOKENS = {
    "it", "engineer", "insener", "data", "andmebaasi", "andmehalduse", "security", "cloud", "architect",
    "turbearhitekt", "susteemiadministraator", "linuxi", "vorguadministraator", "network",
}
# Recruiter e-mail addresses (including "(at)" / "[at]") and phone numbers (international or Estonian local
# with spaces/hyphens) are personal data, so such lines are not republished.
CONTACT = re.compile(
    r"[\w.+-]+(?:\s*@\s*|\s*[\(\[]\s*at\s*[\)\]]\s*)[\w-]+(?:\.[\w-]+)+"
    r"|\+\d{3}[\d ()-]{6,}"
    r"|(?<!\d)\d{7,8}(?!\d)"
    r"|(?<!\d)5\d{3}[ -]\d{4}(?!\d)(?!\s*(?:€|eur\b))"
    r"|(?<!\d)[3-9]\d{2}[ -]\d{4}(?!\d)"
    r"|(?<!\d)[567]\d{3}[ -]\d{3}(?!\d)"
    r"|(?<!\d)[567]\d{2}[ -]\d{2}[ -]\d{2}(?!\d)"
    r"|(?<!\d)5\d[ -]\d{2}[ -]\d{2}[ -]\d{2}(?!\d)",
    flags=re.I,
)


class RefreshError(RuntimeError):
    """The snapshot must not be replaced."""


def relevance(slug: str) -> int:
    """How strongly the slug (title + company) looks like an AI, developer or IT role. 0 means not at all."""
    tokens = set(slug.split("-")[:-1])  # the last token is the ad id
    score = 0
    if tokens & AI_TOKENS:
        score += 5
    if tokens & DEVELOPER_TOKENS or any(t.endswith("arendaja") for t in tokens):
        score += 3
    if tokens & IT_TOKENS:
        score += 1
    return score


def find_candidates() -> list[dict]:
    """Developer/AI query plus the whole IT category, deduplicated by URL, most relevant first."""
    unique: dict[str, dict] = {}
    for words in (DEVELOPER_WORDS, None):
        for ad in job_radar.search_jobs("it", words, PAGES):
            unique.setdefault(ad["url"], ad)
    relevant = [ad for ad in unique.values() if relevance(ad["slug"]) > 0]
    return sorted(relevant, key=lambda ad: relevance(ad["slug"]), reverse=True)  # stable: ties keep site order


def is_active(valid_through: str, today: dt.date) -> bool:
    """An ad without a readable end date cannot be shown to be active, so it counts as expired."""
    try:
        return dt.date.fromisoformat(valid_through) >= today
    except ValueError:
        return False


def snapshot_entry(slug: str, job: job_radar.Job) -> dict:
    return {
        **job,
        "slug": slug,
        "bullet_points": [b for b in job["bullet_points"] if not CONTACT.search(b)],
    }


def collect_jobs(today: dt.date) -> list[dict]:
    jobs: list[dict] = []
    per_company: dict[str, int] = {}
    for ad in find_candidates()[:MAX_DETAIL_REQUESTS]:
        if len(jobs) == MAX_JOBS:
            break
        if not job_radar.LISTING_URL.fullmatch(ad["url"]):
            continue
        try:
            job = job_radar.job_details(ad["url"])
        except urllib.error.HTTPError as exc:
            if exc.code not in (404, 410):  # a removed ad is skipped; anything else is a site or network failure
                raise
            continue
        except job_radar.Blocked as exc:
            print(f"skipped {ad['url']}: {exc}", file=sys.stderr)
            continue
        if not (job["title"] and job["company"] and is_active(job["valid_through"], today)):
            continue
        entry = snapshot_entry(ad["slug"], job)
        company = job["company"].casefold()
        if len(entry["bullet_points"]) < MIN_BULLETS or per_company.get(company, 0) >= MAX_PER_COMPANY:
            continue
        per_company[company] = per_company.get(company, 0) + 1
        jobs.append(entry)
    return jobs


def build_snapshot(now: dt.datetime) -> dict:
    today = now.astimezone(ZoneInfo("Europe/Tallinn")).date()  # ad end dates are Estonian calendar dates
    try:
        jobs = collect_jobs(today)
    except (OSError, http.client.HTTPException, job_radar.Blocked) as exc:
        raise RefreshError(f"network error: {exc}") from exc
    if len(jobs) < MIN_JOBS:
        raise RefreshError(f"only {len(jobs)} usable ads, need at least {MIN_JOBS}")
    updated_at = now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"updated_at": updated_at, "source": SOURCE, "jobs": jobs}


def write_snapshot(snapshot: dict, path: pathlib.Path) -> None:
    """Write to a temporary file first, so an interrupted run cannot leave a half-written snapshot."""
    handle, temp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(snapshot, out, ensure_ascii=False, indent=2)
            out.write("\n")
        os.chmod(temp, 0o644)  # mkstemp creates the file as 0600
        os.replace(temp, path)
    finally:
        pathlib.Path(temp).unlink(missing_ok=True)


def main(path: pathlib.Path = SNAPSHOT_PATH) -> int:
    try:
        snapshot = build_snapshot(dt.datetime.now(dt.timezone.utc))
    except RefreshError as exc:
        print(f"refresh failed, {path.name} left unchanged: {exc}", file=sys.stderr)
        return 1
    write_snapshot(snapshot, path)
    print(f"wrote {len(snapshot['jobs'])} ads to {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
