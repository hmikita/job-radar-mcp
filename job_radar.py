"""job-radar: a read-only MCP server that lets an AI agent search Estonian job ads on cvkeskus.ee.

Safety by design:
- Allowlist: the server only ever fetches https://www.cvkeskus.ee. Ad URLs given by the agent must match a
  strict pattern, and a redirect off the host is refused before it is followed (no SSRF).
- Read-only: GET requests only, no cookies, no login, no personal data sent anywhere.
- Polite: at most one request per second, in-memory cache for 15 minutes, response size cap.
"""

from __future__ import annotations

import html
import http.client
import json
import re
import threading
import time
import urllib.request
from typing import Literal, TypedDict

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

BASE = "https://www.cvkeskus.ee"
CATEGORIES = {
    "it": "toopakkumised-infotehnoloogia-valdkonnas",
    "assisteerimine": "toopakkumised-assisteerimise-administreerimise-valdkonnas",
    "muuk": "toopakkumised-muugi-valdkonnas",
    "logistika": "toopakkumised-transpordi-logistika-valdkonnas",
}
LISTING_URL = re.compile(r"^https://www\.cvkeskus\.ee/[a-z0-9-]+-(\d{7})$")
LISTING_HREF = re.compile(r'href="/([a-z0-9-]+-1\d{6})"')
PAGE_SIZE = 25
MAX_BYTES = 2_000_000
CACHE_TTL = 900
CACHE_MAX_ENTRIES = 200
MIN_INTERVAL = 1.0
USER_AGENT = "job-radar-mcp/0.2 (read-only job search tool)"
REMOTE_WORDS = re.compile(r"(?<!\w)(?:kaugtöö|kodukontor|remote)", flags=re.I)
# Heading of the "other ads you may like" block; text after it describes other employers' ads.
RELATED_ADS_HEADING = "Teistele pakkusid huvi"


class Blocked(ToolError, ValueError):
    """Request refused by the allowlist or size guard. Shown to the agent as a clean tool error."""


class Job(TypedDict):
    url: str
    title: str
    company: str
    posted: str
    valid_through: str
    employment_type: str
    salary: str | None
    remote_possible: bool
    bullet_points: list[str]


class Match(TypedDict):
    url: str
    title: str
    company: str
    score: int
    hits: list[str]
    misses: list[str]


class Ranking(TypedDict):
    matches: list[Match]
    scanned: int
    skipped: list[str]


_cache: dict[str, tuple[float, str]] = {}
_last_request = 0.0
_fetch_lock = threading.Lock()  # sync tools run in worker threads; keeps the rate limit and cache consistent


class _AllowlistRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse a redirect that leaves BASE before any request is sent to its target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith(BASE + "/"):
            fp.close()
            raise Blocked("blocked: redirect left the allowlisted host")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_AllowlistRedirectHandler)


def _fetch(url: str) -> str:
    """GET an allowlisted cvkeskus.ee URL with rate limit, cache and size cap."""
    global _last_request
    if not url.startswith(BASE + "/"):
        raise Blocked(f"blocked: only {BASE} is allowed")
    with _fetch_lock:
        hit = _cache.get(url)
        if hit and time.time() - hit[0] < CACHE_TTL:
            return hit[1]
        wait = MIN_INTERVAL - (time.time() - _last_request)
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with _opener.open(req, timeout=20) as resp:
                body = resp.read(MAX_BYTES + 1)
        finally:
            _last_request = time.time()  # failed requests count against the rate limit too
        if len(body) > MAX_BYTES:
            raise Blocked("response too large")
        text = body.decode("utf-8", errors="ignore")
        _cache.pop(url, None)
        while len(_cache) >= CACHE_MAX_ENTRIES:
            del _cache[next(iter(_cache))]  # oldest insert first
        _cache[url] = (time.time(), text)
        return text


def _clean(fragment: str) -> str:
    fragment = re.sub(r"<[^>]+>", " ", fragment)
    return re.sub(r"\s+", " ", html.unescape(fragment)).strip()


def _job_posting(page: str) -> dict:
    def walk(node):
        if isinstance(node, dict):
            if node.get("@type") == "JobPosting":
                yield node
            for value in node.values():
                yield from walk(value)
        elif isinstance(node, list):
            for value in node:
                yield from walk(value)

    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, flags=re.S):
        try:
            for posting in walk(json.loads(block)):
                return posting
        except json.JSONDecodeError:
            continue
    return {}


def parse_listing(page: str, url: str) -> Job:
    """Turn a job ad page into structured fields. Pure function, tested offline."""
    posting = _job_posting(page)
    title = posting.get("title", "")
    title_tag = re.search(r"<title>(.*?)</title>", page, flags=re.S)
    page_title = _clean(title_tag.group(1)) if title_tag else ""
    page_title = re.sub(r"^CV Keskus (?:tööpakkumine|job ad)\s*", "", page_title)
    page_title = re.sub(r",\s*\d{4}-\d{2}-\d{2}.*$", "", page_title)
    company = page_title[: len(page_title) - len(title)].strip() if title and page_title.upper().endswith(title.upper()) else ""

    description = posting.get("description", "")
    items = [_clean(li) for li in re.findall(r"<li[^>]*>(.*?)</li>", description, flags=re.S)]
    if not items:
        # Some ads use <br>/<p> lines instead of <li> lists (e.g. Weekend Eesti 1065191).
        items = [_clean(x) for x in re.split(r"<br\s*/?>|</?p[^>]*>", description, flags=re.I)]
    # Script and style bodies survive _clean(), and words like "remote" are common in JavaScript.
    visible = _clean(re.sub(r"<(script|style)\b[^>]*>.*?</\1\s*>", " ", page, flags=re.S | re.I))
    visible = visible.split(RELATED_ADS_HEADING, 1)[0]
    salary = re.search(r"(\d[\d ]{2,5}\s?[-–]\s?\d[\d ]{2,5}\s?(?:€|eur|EUR|Eur))", visible)
    return {
        "url": url,
        "title": title,
        "company": company,
        "posted": posting.get("datePosted", "")[:10],
        "valid_through": posting.get("validThrough", "")[:10],
        "employment_type": posting.get("employmentType", ""),
        "salary": salary.group(1) if salary else None,
        "remote_possible": bool(REMOTE_WORDS.search(visible)) or "kodukontor" in url,
        "bullet_points": [i for i in items if 10 < len(i) < 400][:30],
    }


def _contains(haystack: str, keyword: str) -> bool:
    """Case-insensitive keyword match against an already lowercased haystack.

    Technical tokens with punctuation (C#, .NET, Node.js, CI/CD) and short keywords (<=3 chars, e.g. AI, API)
    must stand alone. Longer words and phrases match as a prefix, so Estonian inflections still hit.
    """
    word = keyword.lower().strip()
    if not word:
        return False
    pattern = rf"(?<!\w){re.escape(word)}"
    if re.search(r"[^\w\s-]", word):
        pattern += r"(?!\w)"
    elif len(word) <= 3:
        pattern += r"(?![\w#+])"  # "C" must not match "C#" or "C++"
    return re.search(pattern, haystack) is not None


def _score(job: Job, profile_keywords: list[str]) -> Match:
    haystack = " ".join([job["title"], *job["bullet_points"]]).lower()
    hits = [k for k in profile_keywords if _contains(haystack, k)]
    misses = [k for k in profile_keywords if k not in hits]
    score = round(100 * len(hits) / max(len(profile_keywords), 1))
    return {"url": job["url"], "title": job["title"], "company": job["company"], "score": score, "hits": hits, "misses": misses}


mcp = MCPServer(
    name="job-radar",
    instructions="Read-only search of Estonian job ads on cvkeskus.ee. Use search_jobs, then job_details on the best matches.",
)
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True, idempotent_hint=True)


@mcp.tool(annotations=READ_ONLY)
def search_jobs(
    category: Literal["it", "assisteerimine", "muuk", "logistika"],
    keywords: list[str] | None = None,
    max_pages: int = 4,
) -> list[dict]:
    """List job ads in a cvkeskus.ee category. Optional keywords filter on the ad's URL slug (title + company).

    Returns up to 25 ads per page as {url, slug}. max_pages is capped at 20.
    """
    slug_cat = CATEGORIES[category]
    words = [w.lower() for w in (keywords or []) if w.strip()]
    seen: dict[str, dict] = {}
    for page in range(min(max(max_pages, 1), 20)):
        text = _fetch(f"{BASE}/{slug_cat}?start={page * PAGE_SIZE}")
        found = LISTING_HREF.findall(text)
        if not found:
            break
        for slug in found:
            if slug not in seen and (not words or any(w in slug for w in words)):
                seen[slug] = {"url": f"{BASE}/{slug}", "slug": slug}
    return list(seen.values())


@mcp.tool(annotations=READ_ONLY)
def job_details(url: str) -> Job:
    """Read one cvkeskus.ee job ad: title, company, dates, salary, remote option and duty/requirement bullets."""
    if not LISTING_URL.match(url):
        raise Blocked("url must look like https://www.cvkeskus.ee/<slug>-<7 digit id>")
    return parse_listing(_fetch(url), url)


@mcp.tool(annotations=READ_ONLY)
def match_profile(url: str, profile_keywords: list[str]) -> Match:
    """Score how well one job ad matches a list of profile keywords (case-insensitive). Returns hits and misses."""
    return _score(job_details(url), profile_keywords)


@mcp.tool(annotations=READ_ONLY)
def rank_jobs(
    category: Literal["it", "assisteerimine", "muuk", "logistika"],
    profile_keywords: list[str],
    keywords: list[str] | None = None,
    max_pages: int = 2,
    top_n: int = 5,
) -> Ranking:
    """Search a category, score every found ad against profile_keywords and return the best ones, highest score first.

    Optional keywords pre-filter ads by URL slug. Each uncached ad costs one request (max 1/second), so a broad
    search takes about a minute; narrow it with keywords. max_pages is capped at 4 and top_n at 25.
    Returns {matches, scanned, skipped}; skipped lists ads that could not be read.
    """
    if not any(k.strip() for k in profile_keywords):
        raise ToolError("profile_keywords must contain at least one non-empty keyword")
    found = search_jobs(category, keywords, min(max_pages, 4))
    matches: list[Match] = []
    skipped: list[str] = []
    for ad in found:
        try:
            matches.append(_score(job_details(ad["url"]), profile_keywords))
        except (Blocked, OSError, http.client.HTTPException):
            skipped.append(ad["url"])
    matches.sort(key=lambda m: m["score"], reverse=True)  # stable: ties keep the site's listing order
    return {"matches": matches[: min(max(top_n, 1), 25)], "scanned": len(matches), "skipped": skipped}


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
