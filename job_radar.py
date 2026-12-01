"""job-radar: a read-only MCP server that lets an AI agent search Estonian job ads on cvkeskus.ee.

Safety by design:
- Allowlist: the server only ever fetches https://www.cvkeskus.ee. URLs are parsed with urlsplit() to enforce
  scheme, exact host, no userinfo/port/control chars, and no path traversal; redirects off-host are refused
  before any socket is opened (no SSRF).
- Read-only: GET requests only, no cookies, no login, no personal data sent anywhere.
- Polite: at most one request per second, bounded in-memory cache for 15 minutes, 2 MB response cap.
"""

from __future__ import annotations

import html
import http.client
import importlib.metadata
import json
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Literal, TypedDict

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

try:
    __version__ = importlib.metadata.version("job-radar-mcp")
except importlib.metadata.PackageNotFoundError:
    __version__ = "0.3.0"

HOST = "www.cvkeskus.ee"
BASE = f"https://{HOST}"
CATEGORIES = {
    "it": "toopakkumised-infotehnoloogia-valdkonnas",
    "assisteerimine": "toopakkumised-assisteerimise-administreerimise-valdkonnas",
    "muuk": "toopakkumised-muugi-valdkonnas",
    "logistika": "toopakkumised-transpordi-logistika-valdkonnas",
}
# \A and \Z prevent trailing newline bypasses; [0-9] prevents non-ASCII Unicode digits.
LISTING_URL = re.compile(r"\Ahttps://www\.cvkeskus\.ee/[a-z0-9-]+-[0-9]{7}\Z")
LISTING_HREF = re.compile(r'href="/([a-z0-9-]+-[0-9]{7})"')
PAGE_SIZE = 25
MAX_BYTES = 2_000_000
CACHE_TTL = 900
CACHE_MAX_ENTRIES = 200
MIN_INTERVAL = 1.0
MAX_REDIRECTS = 3
USER_AGENT = f"job-radar-mcp/{__version__} (read-only job search tool)"
REMOTE_WORDS = re.compile(r"(?<!\w)(?:kaugtöö|kodukontor|remote)", flags=re.I)
# Heading of the "other ads you may like" block; text after it describes other employers' ads.
RELATED_ADS_HEADING = "Teistele pakkusid huvi"
# Standard cvkeskus.ee subheadings that leak into <p>/<br> fallback splitting.
_BOILERPLATE_HEADINGS = frozenset({
    "töö kirjeldus",
    "ootused kandidaadile",
    "ettevõte pakub",
    "sinu peamised ülesanded",
    "peamised ülesanded",
    "ootame sinult",
    "kasuks tuleb",
    "pakume sulle",
    "job description",
    "requirements",
    "we offer",
})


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


def _assert_allowlisted(url: str, *, message: str) -> None:
    """Reject any URL that is not a clean HTTPS request to HOST (no userinfo, port, traversal, or control chars)."""
    if not isinstance(url, str) or not url or "\\" in url or any(ord(c) <= 0x20 or ord(c) == 0x7F for c in url):
        raise Blocked(message)
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.netloc != HOST or not parts.path.startswith("/"):
        raise Blocked(message)
    if ".." in urllib.parse.unquote(parts.path).split("/"):
        raise Blocked(message)


class _AllowlistRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse a redirect that leaves BASE before any request is sent to its target."""

    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            _assert_allowlisted(newurl, message="blocked: redirect left the allowlisted host")
        except Blocked:
            fp.close()
            raise
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_AllowlistRedirectHandler)


def _fetch(url: str) -> str:
    """GET an allowlisted cvkeskus.ee URL with rate limit, cache and size cap."""
    global _last_request
    _assert_allowlisted(url, message=f"blocked: only {BASE} is allowed")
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
    text = re.sub(r"\s+", " ", html.unescape(fragment)).strip()
    # Removing inline tags (e.g. <strong>foo</strong>, bar) leaves spaces before punctuation;
    # require whitespace or end-of-string after the mark so tokens like ".NET" stay intact.
    return re.sub(r"\s+([,.;:!?])(?=\s|$)", r"\1", text)


def _is_heading_noise(line: str) -> bool:
    low = line.rstrip(":").strip().casefold()
    if low in _BOILERPLATE_HEADINGS:
        return True
    # Short ALL-CAPS section headers without sentence punctuation (e.g. "TÖÖÜLESANDED")
    if len(line) <= 45 and line.isupper() and not any(p in line for p in ".!?,;"):
        return True
    return False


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

    for block in re.findall(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', page, flags=re.S | re.I):
        try:
            for posting in walk(json.loads(block)):
                return posting
        except json.JSONDecodeError:
            continue
    return {}


def _format_base_salary(posting: dict) -> str | None:
    sal = posting.get("baseSalary")
    if not isinstance(sal, dict):
        return None
    val = sal.get("value")
    if not isinstance(val, dict):
        return None
    lo, hi = val.get("minValue"), val.get("maxValue")
    cur = sal.get("currency", "€")
    symbol = "€" if str(cur).upper() == "EUR" else str(cur)
    if lo is not None and hi is not None:
        return f"{lo} - {hi} {symbol}"
    if lo is not None:
        return f"{lo} {symbol}"
    return None


def parse_listing(page: str, url: str) -> Job:
    """Turn a job ad page into structured fields. Pure function, tested offline."""
    posting = _job_posting(page)
    title = _clean(str(posting.get("title") or ""))
    title_tag = re.search(r"<title>(.*?)</title>", page, flags=re.S | re.I)
    page_title = _clean(title_tag.group(1)) if title_tag else ""
    page_title = re.sub(r"^CV Keskus (?:tööpakkumine|job ad)\s*", "", page_title)
    page_title = re.sub(r",\s*\d{4}-\d{2}-\d{2}.*$", "", page_title)
    company = page_title[: len(page_title) - len(title)].strip() if title and page_title.upper().endswith(title.upper()) else ""
    if not company:
        org = posting.get("hiringOrganization")
        if isinstance(org, dict) and isinstance(org.get("name"), str):
            company = _clean(org["name"])

    raw_desc = posting.get("description")
    description = raw_desc if isinstance(raw_desc, str) else ""
    items = [_clean(li) for li in re.findall(r"<li[^>]*>(.*?)</li>", description, flags=re.S | re.I)]
    if not items:
        # Some ads use <br>/<p> lines instead of <li> lists (e.g. Weekend Eesti 1065191).
        items = [
            x
            for x in (_clean(part) for part in re.split(r"<br\s*/?>|</?p[^>]*>", description, flags=re.I))
            if not _is_heading_noise(x)
        ]
    # Strip script/style/nav/footer chrome so JS variables or global nav labels never trigger heuristics.
    stripped = re.sub(r"<(script|style|nav|footer|noscript)\b[^>]*>.*?</\1\s*>", " ", page, flags=re.S | re.I)
    visible = _clean(stripped).split(RELATED_ADS_HEADING, 1)[0]
    salary_text = _format_base_salary(posting)
    if not salary_text:
        salary_match = re.search(r"(\d[\d ,]{2,6}\s?[-–]\s?\d[\d ,]{2,6}\s?(?:€|eur|EUR|Eur))", visible)
        if salary_match:
            salary_text = salary_match.group(1)
        else:
            euro_prefix = re.search(r"(€\s?\d[\d ,]{2,6}\s?[-–]\s?€?\s?\d[\d ,]{2,6})", visible)
            salary_text = euro_prefix.group(1) if euro_prefix else None
    emp_type = posting.get("employmentType") or ""
    if isinstance(emp_type, list):
        emp_type = ", ".join(str(x) for x in emp_type if x is not None)
    return {
        "url": url,
        "title": title,
        "company": company,
        "posted": str(posting.get("datePosted") or "")[:10],
        "valid_through": str(posting.get("validThrough") or "")[:10],
        "employment_type": str(emp_type),
        "salary": salary_text,
        "remote_possible": bool(REMOTE_WORDS.search(visible)) or "kodukontor" in url,
        "bullet_points": [i for i in items if 10 < len(i) < 400][:30],
    }


# Tech names that collide as prefixes of unrelated words (Java/JavaScript, React/reactive/reacts,
# REST/rests/restore, Scala/scalable) allow Estonian case endings only: vowel-ending words take bare
# endings (Javas, Scalas), consonant-ending words require stem vowel i/e first (Reactis, RESTi, Redises).
_EXACT_TECH_VOWEL = frozenset({"java", "scala"})
_EXACT_TECH_CONSONANT = frozenset({"react", "rest", "redis", "rust", "swift"})
_ET_VOWEL_SUFFIX = r"(?:s|t|ga|le|st|ni|na|ta|ks|l|lt|d)?"
_ET_CONSONANT_SUFFIX = r"(?:[ie](?:s|t|ga|le|st|ni|na|ta|ks|l|lt|d)?)?"
# Human-readable UI words mapped to shared bilingual roots under the hood.
_STEM_ALIASES = {
    "automation": "automat",
    "automated": "automat",
    "automate": "automat",
    "automatiseerimine": "automat",
}


def _contains(haystack: str, keyword: str) -> bool:
    """Case-insensitive keyword match against an already lowercased haystack.

    Technical tokens with punctuation (C#, .NET, Node.js, CI/CD) and short keywords (<=2 chars exact,
    3 chars allowing English plural 's' e.g. API -> APIs) require word boundaries. Collision-prone tech
    names allow Estonian case endings only. Longer words and phrases match as a prefix for Estonian stems,
    and clean bilingual UI labels (e.g. 'Automation') map to their universal root under the hood.
    """
    word = re.sub(r"\s+", " ", keyword.lower().strip())
    if not word:
        return False
    word = _STEM_ALIASES.get(word, word)
    escaped = re.escape(word).replace(r"\ ", r"\s+")
    pattern = rf"(?<!\w){escaped}"
    if re.search(r"[^\w\s-]", word):
        pattern += r"(?!\w)"
    elif len(word) <= 2:
        pattern += r"(?![\w#+])"  # "C" must not match "C#"/"C++"/"CS"; "AI" must not match "aitab"
    elif len(word) == 3:
        pattern += r"s?(?![\w#+])"  # allow English plurals like "APIs", "LLMs", "apps", "devs"
    elif word in _EXACT_TECH_VOWEL:
        pattern += rf"{_ET_VOWEL_SUFFIX}(?!\w)"
    elif word in _EXACT_TECH_CONSONANT:
        pattern += rf"{_ET_CONSONANT_SUFFIX}(?!\w)"
    return re.search(pattern, haystack) is not None


def _normalize_keywords(profile_keywords: list[str]) -> list[str]:
    """Drop blank keywords and case-insensitive duplicates while preserving original order."""
    seen: set[str] = set()
    clean: list[str] = []
    for kw in profile_keywords:
        stripped = kw.strip()
        if not stripped:
            continue
        key = stripped.casefold()
        if key not in seen:
            seen.add(key)
            clean.append(stripped)
    return clean


def _score(job: Job, profile_keywords: list[str]) -> Match:
    unique_kw = _normalize_keywords(profile_keywords)
    haystack = " ".join([job["title"], *job["bullet_points"]]).lower()
    hits = [k for k in unique_kw if _contains(haystack, k)]
    misses = [k for k in unique_kw if k not in hits]
    score = round(100 * len(hits) / max(len(unique_kw), 1))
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
    words = [w.lower().strip() for w in (keywords or []) if w.strip()]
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
    if not LISTING_URL.fullmatch(url):
        raise Blocked("url must look like https://www.cvkeskus.ee/<slug>-<7 digit id>")
    return parse_listing(_fetch(url), url)


@mcp.tool(annotations=READ_ONLY)
def match_profile(url: str, profile_keywords: list[str]) -> Match:
    """Score how well one job ad matches a list of profile keywords (case-insensitive). Returns hits and misses."""
    clean_kw = _normalize_keywords(profile_keywords)
    if not clean_kw:
        raise ToolError("profile_keywords must contain at least one non-empty keyword")
    return _score(job_details(url), clean_kw)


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
    clean_kw = _normalize_keywords(profile_keywords)
    if not clean_kw:
        raise ToolError("profile_keywords must contain at least one non-empty keyword")
    found = search_jobs(category, keywords, min(max_pages, 4))
    matches: list[Match] = []
    skipped: list[str] = []
    for ad in found:
        try:
            matches.append(_score(job_details(ad["url"]), clean_kw))
        except (Blocked, OSError, http.client.HTTPException):
            skipped.append(ad["url"])
    matches.sort(key=lambda m: m["score"], reverse=True)  # stable: ties keep the site's listing order
    return {"matches": matches[: min(max(top_n, 1), 25)], "scanned": len(matches), "skipped": skipped}


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
