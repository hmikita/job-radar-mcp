"""Refresh docs/jobs_snapshot.json, the data behind the web demo, with live cvkeskus.ee ads.

All network access goes through job_radar (search_jobs and job_details), so the host allowlist, the
one-request-per-second limit and the response size cap apply here too.

Fail-safe: on a network error, or when fewer than MIN_JOBS ads are usable, the script exits non-zero and
leaves the existing snapshot file untouched.

Ads that still lack a needed translation (no API key, API failure or rejected output) are never published. If
leaving them out would empty a sector or a translation direction, the old snapshot is kept and the script exits 0
with a warning, so a scheduled run does not fail over optional translation.
"""

from __future__ import annotations

import argparse
import datetime as dt
import http.client
import json
import os
import pathlib
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

import job_radar

SNAPSHOT_PATH = pathlib.Path(__file__).resolve().parent / "docs" / "jobs_snapshot.json"
SOURCE = "cvkeskus.ee"
MIN_JOBS = 3
MAX_JOBS = 30  # the IT sector limit
MAX_PER_COMPANY = 3
# Detail-request budgets. Russian, low-text and repeated ads are fetched and then dropped, so a non-IT sector may
# request SECTOR_DETAIL_FACTOR * limit + SECTOR_DETAIL_SLACK ads. With the limits below that is 200 requests, 260
# including IT. job_radar waits a second between requests, and refresh-demo.yml stops the whole job after 10 minutes,
# so raise these with care.
MAX_DETAIL_REQUESTS = 60  # the IT sector budget
SECTOR_DETAIL_FACTOR = 2
SECTOR_DETAIL_SLACK = 10
NON_IT_PAGES = 3  # listing pages (25 ads each) read per non-IT category
# Web-demo sectors, in display order: key -> (job_radar.CATEGORIES keys, max ads). "it" is the only sector that
# uses the IT relevance filter; every other sector takes its categories' ads in listing order, interleaved.
SECTORS: dict[str, tuple[tuple[str, ...], int]] = {
    "it": (("it",), MAX_JOBS),
    "hospitality": (("toitlustus", "turism"), 25),
    "service_sales": (("klienditeenindus", "muuk"), 20),
    "logistics_industry": (("logistika", "tootmine", "ehitus"), 20),
    "office_finance": (("assisteerimine", "finants", "turundus"), 15),
}
# An ad with fewer lines is usually just an image or a PDF, with nothing to score.
MIN_BULLETS = job_radar.LOW_TEXT_BULLETS
PAGES = 6
# search_jobs matches these against the words of the ad's URL slug.
DEVELOPER_WORDS = [
    "arendaja", "developer", "programmeerija", "software", "ai", "devops", "devsecops", "arhitekt", "architect",
    "automation", "automat", "gtm", "full-stack", "fullstack", "backend", "frontend",
]
AI_TOKENS = {"ai", "ml", "mlai", "llm", "aisaas", "tehisaru", "tehisintellekt", "tehisintellekti"}
AUTOMATION_TOKENS = {"automation", "gtm"}
DEVELOPER_TOKENS = {"developer", "programmeerija", "software", "devops", "devsecops", "backend", "frontend", "fullstack"}
IT_TOKENS = {
    "it", "engineer", "insener", "data", "andmebaasi", "andmehalduse", "security", "cloud", "architect",
    "turbearhitekt", "susteemiadministraator", "linuxi", "vorguadministraator", "network",
}
# Recruiter e-mail addresses (including "(at)" / "[at]" / "at" + "[dot]") and phone numbers (international or
# Estonian local with spaces/hyphens/dots) are personal data, so such lines are not republished.
CONTACT = re.compile(
    r"[\w.+-]+(?:\s*@\s*|\s*[\(\[]\s*(?:at|ätt?)\s*[\)\]]\s*|\s+at\s+)[\w-]+(?:\s*(?:\.|[\(\[]\s*dot\s*[\)\]])\s*[\w-]+)+"
    r"|\+\d{3}[\d ().\-]{6,}"
    r"|(?<!\d)\d{7,8}(?!\d)"
    r"|(?<!\d)5\d{3}[ .-]\d{4}(?!\d)(?!\s*(?:€|eur\b))"
    r"|(?<!\d)[3-9]\d{2}[ .-]\d{4}(?!\d)"
    r"|(?<!\d)[567]\d{3}[ .-]\d{3}(?!\d)"
    r"|(?<!\d)[567]\d{2}[ .-]\d{2}[ .-]\d{2}(?!\d)"
    r"|(?<!\d)5\d[ .-]\d{2}[ .-]\d{2}[ .-]\d{2}(?!\d)",
    flags=re.I,
)
_ET_DIACRITICS = re.compile(r"[õäöüÕÄÖÜ]")
_ET_STOPWORDS = re.compile(
    r"\b(?:ja|ning|või|kogemus|kogemust|töö|arendaja|arendamine|arendad|insener|spetsialist|ettevõtte|oskus|oskust"
    r"|tundmine|tundmist|meeskonna|tiimiga|võimalus|võimalust|kasuks|oled|sul|sinu|töötad|lood|ehitad|haldad"
    r"|haldamine|juurutamine|tarkvara|andmebaaside|süsteemide|keskkonnas|tööaeg|palk"
    r"|pakume|meie|klientide|kliendiga|kliente|klienditeenindus|vahetus|vahetustes|tööle|töötaja|töötasu|ülesanded"
    r"|nõuded|vastutus|eelis|soovitavalt|kohustuslik|valmistad|teenindad|vajalik|hea|meeskond|meeskonda|oskused"
    r"|kogemusega|täistööaeg|osaline|vene|inglise|keele|keeles|tasu|töökoht|ettevõttes|soovi|pakkuda|vastu)\b",
    flags=re.I,
)
_CYRILLIC = re.compile(r"[\u0400-\u04ff]")
MAX_CYRILLIC_SHARE = 0.2  # an Estonian ad may quote a little Russian; more than this stays unreadable in the demo
_URL_PATTERN = re.compile(r"(?:https?://|www\.)\S+", flags=re.I)
TRANSLATION_MAX_BYTES = 512_000
TRANSLATION_BATCH_ADS = 10  # ads per translation request, to stay inside free-tier rate limits and the job timeout
DEEPL_MAX_TEXTS = 50  # DeepL's limit of texts per request
# Tried in this order (after $GEMINI_MODEL, if set); a model answering 404 has been retired or renamed.
GEMINI_MODELS = ("gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-flash-latest")
GEMINI_RETRY_DELAYS = (2.0, 5.0)  # one retry per entry on HTTP 429, unless Retry-After says otherwise
GEMINI_MAX_RETRY_DELAY = 15.0
_SLEEP = time.sleep
_gemini_working_model: str | None = None  # remembered for the rest of the run
_gemini_rate_limited = False  # retries were used up, so do not wait again until a request succeeds


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects on translation API calls so auth headers are never forwarded off-host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        fp.close()
        raise ValueError("redirects are disabled for translation API requests")


_TRANSLATION_OPENER = urllib.request.build_opener(_NoRedirectHandler)


class RefreshError(RuntimeError):
    """The snapshot must not be replaced."""


def _urls_in(texts: list[str]) -> set[str]:
    return {m.group(0).rstrip(".,;:!?)").casefold() for text in texts for m in _URL_PATTERN.finditer(text)}


def is_valid_translation(title: str, bullets: list[str], title_en: object, bullets_en: object) -> bool:
    """Validate shape, PII hygiene, bounded length, and zero injected URLs on translated fields."""
    if not isinstance(title_en, str) or not title_en.strip():
        return False
    if not isinstance(bullets_en, list) or len(bullets_en) != len(bullets):
        return False
    if not all(isinstance(b, str) and b.strip() for b in bullets_en):
        return False
    if len(title_en) > max(200, len(title) * 3):
        return False
    if any(len(b_en) > max(500, len(b_orig) * 3) for b_orig, b_en in zip(bullets, bullets_en)):
        return False
    if CONTACT.search(title_en) or any(CONTACT.search(b) for b in bullets_en):
        return False
    orig_urls = _urls_in([title, *bullets])
    trans_urls = _urls_in([title_en, *bullets_en])
    if not trans_urls.issubset(orig_urls):
        return False
    return True


def needs_english_translation(title: str, bullets: list[str]) -> bool:
    """Return True when an ad is written in Estonian rather than English."""
    sample = f"{title} " + " ".join(bullets)
    et_words = {m.group(0).casefold() for m in _ET_STOPWORDS.finditer(sample)}
    if len(et_words) >= 2:
        return True
    return bool(_ET_DIACRITICS.search(sample) and et_words)


def needs_estonian_translation(title: str, bullets: list[str]) -> bool:
    """Return True for an ad that is neither Estonian nor Cyrillic (Russian), i.e. an English ad."""
    if needs_english_translation(title, bullets):
        return False
    return not _CYRILLIC.search(f"{title} " + " ".join(bullets))


def is_foreign_cyrillic(title: str, bullets: list[str]) -> bool:
    """Return True for a Cyrillic ad the ET/EN demo cannot show: neither translation direction would cover it."""
    sample = f"{title} " + " ".join(bullets)
    cyrillic = len(_CYRILLIC.findall(sample))
    if not cyrillic:
        return False
    if not needs_english_translation(title, bullets):
        return True
    return cyrillic > MAX_CYRILLIC_SHARE * sum(c.isalpha() for c in sample)


# Translation directions: field suffix of the translated fields, source and target languages.
DIRECTIONS = {
    "en": {"source": "ET", "target": "EN-GB", "needed": needs_english_translation},
    "et": {"source": "EN", "target": "ET", "needed": needs_estonian_translation},
}


def load_translation_cache(path: pathlib.Path) -> dict[str, dict]:
    """Reuse existing ET->EN and EN->ET translations for unchanged ads (re-validated for PII/length/URLs)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    cache: dict[str, dict] = {}
    for job in data.get("jobs") or []:
        if not isinstance(job, dict):
            continue
        url = job.get("url")
        title = job.get("title")
        bullets = job.get("bullet_points")
        if not (isinstance(url, str) and isinstance(title, str) and isinstance(bullets, list)):
            continue
        entry: dict = {"title": title, "bullet_points": bullets}
        for suffix in DIRECTIONS:
            t_new, b_new = job.get(f"title_{suffix}"), job.get(f"bullet_points_{suffix}")
            if is_valid_translation(title, bullets, t_new, b_new):
                entry[f"title_{suffix}"] = t_new.strip()
                entry[f"bullet_points_{suffix}"] = [b.strip() for b in b_new]
        if len(entry) > 2:
            cache[url] = entry
    return cache


def _translate_deepl(lines: list[str], api_key: str, source_lang: str = "ET", target_lang: str = "EN-GB") -> list[str]:
    if len(lines) > DEEPL_MAX_TEXTS:
        return [
            text
            for start in range(0, len(lines), DEEPL_MAX_TEXTS)
            for text in _translate_deepl(lines[start : start + DEEPL_MAX_TEXTS], api_key, source_lang, target_lang)
        ]
    endpoint = "https://api-free.deepl.com/v2/translate" if api_key.endswith(":fx") else "https://api.deepl.com/v2/translate"
    body = json.dumps({"text": lines, "source_lang": source_lang, "target_lang": target_lang}).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "Authorization": f"DeepL-Auth-Key {api_key}",
            "Content-Type": "application/json",
            "User-Agent": job_radar.USER_AGENT,
        },
        method="POST",
    )
    with _TRANSLATION_OPENER.open(req, timeout=25) as resp:
        raw = resp.read(TRANSLATION_MAX_BYTES + 1)
    if len(raw) > TRANSLATION_MAX_BYTES:
        raise ValueError("translation response too large")
    data = json.loads(raw.decode("utf-8"))
    items = data.get("translations")
    if not isinstance(items, list) or len(items) != len(lines):
        raise ValueError("unexpected DeepL translation count")
    out = [str(item.get("text", "")).strip() for item in items]
    if not all(out):
        raise ValueError("blank DeepL translation entry")
    return out


_GEMINI_LANGUAGES = {"ET": "Estonian", "EN": "English", "EN-GB": "English"}


def _gemini_models() -> list[str]:
    """The models to try: the one that already worked, then $GEMINI_MODEL, then GEMINI_MODELS."""
    preferred = (_gemini_working_model, os.environ.get("GEMINI_MODEL", "").strip())
    return list(dict.fromkeys(m for m in (*preferred, *GEMINI_MODELS) if m))


def _retry_delay(exc: urllib.error.HTTPError, attempt: int) -> float:
    """Seconds to wait after a 429: Retry-After when it is a number of seconds, else the backoff step."""
    try:
        delay = float(exc.headers.get("Retry-After", ""))
    except (AttributeError, TypeError, ValueError):
        delay = -1.0
    if not delay >= 0:  # missing, negative or NaN
        delay = GEMINI_RETRY_DELAYS[attempt]
    return min(delay, GEMINI_MAX_RETRY_DELAY)


def _gemini_post(model: str, api_key: str, body: bytes) -> bytes:
    """One generateContent call, retried on HTTP 429."""
    global _gemini_rate_limited
    endpoint = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{urllib.parse.quote(model, safe='')}:generateContent"
    )
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
            "User-Agent": job_radar.USER_AGENT,
        },
        method="POST",
    )
    retries = 0 if _gemini_rate_limited else len(GEMINI_RETRY_DELAYS)
    for attempt in range(retries + 1):
        try:
            with _TRANSLATION_OPENER.open(req, timeout=60) as resp:  # a batch of ads takes a while to generate
                raw = resp.read(TRANSLATION_MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            if exc.code != 429:
                raise
            if attempt == retries:
                _gemini_rate_limited = True
                raise
            _SLEEP(_retry_delay(exc, attempt))
        else:
            _gemini_rate_limited = False
            return raw
    raise AssertionError("unreachable")


def _gemini_generate(api_key: str, body: bytes) -> bytes:
    """Call the first model that exists; any error other than 404 is raised at once."""
    global _gemini_working_model
    *fallbacks, last = _gemini_models()
    for model in fallbacks:
        try:
            raw = _gemini_post(model, api_key, body)
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            print(f"Gemini model {model} not found, trying the next one", file=sys.stderr)
        else:
            _gemini_working_model = model
            return raw
    raw = _gemini_post(last, api_key, body)
    _gemini_working_model = last
    return raw


def _translate_gemini(lines: list[str], api_key: str, source_lang: str = "ET", target_lang: str = "EN-GB") -> list[str]:
    prompt = (
        f"Translate this JSON array of {_GEMINI_LANGUAGES[source_lang]} job ad lines into natural, concise "
        f"{_GEMINI_LANGUAGES[target_lang]}. "
        "Keep all company, product and technical names and acronyms unchanged (AI, MCP, API, SQL, ERP, Python, Java, C#, .NET, "
        "Kubernetes, Docker, AWS, CI/CD, React, Node.js, TypeScript, Linux, Git, PostgreSQL). "
        "Do not add e-mail addresses, phone numbers or links. "
        "Return ONLY a JSON array of strings with the exact same length and order.\n"
        + json.dumps(lines, ensure_ascii=False)
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
    }
    raw = _gemini_generate(api_key, json.dumps(payload).encode("utf-8"))
    if len(raw) > TRANSLATION_MAX_BYTES:
        raise ValueError("translation response too large")
    data = json.loads(raw.decode("utf-8"))
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    out = json.loads(text)
    if not isinstance(out, list) or len(out) != len(lines) or not all(isinstance(x, str) and x.strip() for x in out):
        raise ValueError("unexpected Gemini translation shape")
    return [x.strip() for x in out]


def _default_translator(suffix: str = "en"):
    """A one-argument translator for ET->EN (suffix "en") or EN->ET (suffix "et"), or None without an API key."""
    direction = DIRECTIONS[suffix]
    source, target = direction["source"], direction["target"]
    deepl_key = os.environ.get("DEEPL_API_KEY", "").strip()
    if deepl_key:
        return lambda lines: _translate_deepl(lines, deepl_key, source, target)
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if gemini_key:
        return lambda lines: _translate_gemini(lines, gemini_key, source, target)
    return None


def _ad_lines(entry: dict) -> list[str]:
    return [entry["title"], *entry["bullet_points"]]


def _apply_translation(entry: dict, suffix: str, translated: list) -> None:
    """Attach one ad's translated lines to it, if they pass validation."""
    t_new = translated[0].strip() if isinstance(translated[0], str) else ""
    b_new = [b.strip() if isinstance(b, str) else "" for b in translated[1:]]
    if is_valid_translation(entry["title"], entry["bullet_points"], t_new, b_new):
        entry[f"title_{suffix}"] = t_new
        entry[f"bullet_points_{suffix}"] = b_new


def _translate_batch(batch: list[dict], suffix: str, translate_fn) -> None:
    """Translate several ads in one request; if that fails, translate each of them on its own."""
    lines = [line for entry in batch for line in _ad_lines(entry)]
    try:
        translated = translate_fn(lines)
        if not isinstance(translated, list) or len(translated) != len(lines):
            raise ValueError("unexpected translation count")
        start = 0
        for entry in batch:
            end = start + len(_ad_lines(entry))
            _apply_translation(entry, suffix, translated[start:end])
            start = end
    except Exception as exc:  # fail-safe: never abort snapshot refresh due to optional translation
        if len(batch) == 1:
            print(f"translation skipped for {batch[0]['url']}: {exc}", file=sys.stderr)
            return
        print(f"batch of {len(batch)} ads failed, translating one by one: {exc}", file=sys.stderr)
        for entry in batch:
            _translate_batch([entry], suffix, translate_fn)


def _attach_translations(jobs: list[dict], suffix: str, cache: dict[str, dict] | None, translate_fn) -> list[dict]:
    """Attach title_<suffix> + bullet_points_<suffix> to the ads that need them (validated cache first; fail-safe)."""
    cache = cache or {}
    needed = DIRECTIONS[suffix]["needed"]
    t_key, b_key = f"title_{suffix}", f"bullet_points_{suffix}"
    enriched: list[dict] = []
    pending: list[dict] = []
    for job in jobs:
        entry = dict(job)
        enriched.append(entry)
        if not needed(entry["title"], entry["bullet_points"]):
            continue
        cached = cache.get(entry["url"])
        if (
            cached
            and cached["title"] == entry["title"]
            and cached["bullet_points"] == entry["bullet_points"]
            and is_valid_translation(entry["title"], entry["bullet_points"], cached.get(t_key), cached.get(b_key))
        ):
            entry[t_key] = cached[t_key].strip()
            entry[b_key] = [b.strip() for b in cached[b_key]]
            continue
        pending.append(entry)
    if translate_fn is not None:
        for start in range(0, len(pending), TRANSLATION_BATCH_ADS):
            _translate_batch(pending[start : start + TRANSLATION_BATCH_ADS], suffix, translate_fn)
    return enriched


def attach_english_translations(
    jobs: list[dict],
    cache: dict[str, dict] | None = None,
    translator=None,
) -> list[dict]:
    """Attach title_en + bullet_points_en to Estonian ads (ET -> EN)."""
    translate_fn = translator if translator is not None else _default_translator("en")
    return _attach_translations(jobs, "en", cache, translate_fn)


def attach_estonian_translations(
    jobs: list[dict],
    cache: dict[str, dict] | None = None,
    translator=None,
) -> list[dict]:
    """Attach title_et + bullet_points_et to English ads (EN -> ET)."""
    translate_fn = translator if translator is not None else _default_translator("et")
    return _attach_translations(jobs, "et", cache, translate_fn)


def translation_coverage(jobs: list[dict]) -> dict[str, tuple[int, int]]:
    """{"en": (translated, needed), "et": (translated, needed)}: how many ads that need each direction have it."""
    out: dict[str, tuple[int, int]] = {}
    for suffix, direction in DIRECTIONS.items():
        needed = [j for j in jobs if direction["needed"](j["title"], j["bullet_points"])]
        out[suffix] = (sum(1 for j in needed if j.get(f"title_{suffix}")), len(needed))
    return out


def coverage_summary(jobs: list[dict]) -> str:
    cov = translation_coverage(jobs)
    return f"translated ET->EN: {cov['en'][0]}/{cov['en'][1]}, EN->ET: {cov['et'][0]}/{cov['et'][1]}"


def fully_translated(jobs: list[dict]) -> list[dict]:
    """Only the ET/EN ads that have every translation they need."""
    return [
        job
        for job in jobs
        if not is_foreign_cyrillic(job["title"], job["bullet_points"])
        and all(job.get(f"title_{s}") or not d["needed"](job["title"], job["bullet_points"]) for s, d in DIRECTIONS.items())
    ]


def publish_blocker(collected: list[dict], publishable: list[dict]) -> str | None:
    """Why the snapshot without its untranslated ads must not replace the old one, or None when it may."""
    if len(publishable) < MIN_JOBS:
        return f"only {len(publishable)} fully translated ads, need at least {MIN_JOBS}"
    lost = {job.get("sector") for job in collected} - {job.get("sector") for job in publishable}
    if lost:
        return f"no fully translated ads left in sector(s): {', '.join(sorted(map(str, lost)))}"
    before, after = translation_coverage(collected), translation_coverage(publishable)
    for suffix in DIRECTIONS:
        if before[suffix][1] and not after[suffix][1]:
            return f"no translated ads left that needed the '{suffix}' translation"
    return None


def relevance(slug: str) -> int:
    """How strongly the slug (title + company) looks like an AI, automation, developer or IT role. 0 means not at all."""
    tokens = set(slug.split("-")[:-1])  # the last token is the ad id
    score = 0
    if tokens & AI_TOKENS:
        score += 5
    if tokens & AUTOMATION_TOKENS or any(t.startswith("automatiseerim") for t in tokens):
        score += 4
    if tokens & DEVELOPER_TOKENS or {"full", "stack"} <= tokens or any("arendaja" in t for t in tokens):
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


def find_sector_candidates(categories: tuple[str, ...]) -> list[dict]:
    """All ads of the given categories without an IT filter, interleaved so no category crowds out the others.

    Each ad carries the job_radar.CATEGORIES key it was found under as "category".
    """
    per_category = [
        [{**ad, "category": category} for ad in job_radar.search_jobs(category, None, NON_IT_PAGES)]
        for category in categories
    ]
    merged: list[dict] = []
    for rank in range(max(map(len, per_category), default=0)):
        merged.extend(ads[rank] for ads in per_category if rank < len(ads))
    return merged


def is_active(valid_through: str, today: dt.date) -> bool:
    """An ad without a readable end date cannot be shown to be active, so it counts as expired."""
    try:
        return dt.date.fromisoformat(valid_through) >= today
    except ValueError:
        return False


def snapshot_entry(slug: str, job: job_radar.Job) -> dict:
    bullets = [b for b in job["bullet_points"] if not CONTACT.search(b)]
    return {
        **job,
        "slug": slug,
        "bullet_points": bullets,
        "low_text": len(bullets) < job_radar.LOW_TEXT_BULLETS,
    }


def _normalized(text: str) -> str:
    """Case- and whitespace-insensitive form of a company name or ad title."""
    return " ".join(text.split()).casefold()


def _collect_sector(
    sector: str,
    candidates: list[dict],
    limit: int,
    budget: int,
    today: dt.date,
    seen_urls: set[str],
    seen_ads: set[tuple[str, str]],
) -> list[dict]:
    jobs: list[dict] = []
    per_company: dict[str, int] = {}
    requested = 0
    for ad in candidates:
        if len(jobs) == limit or requested == budget:
            break
        if ad["url"] in seen_urls or not job_radar.LISTING_URL.fullmatch(ad["url"]):
            continue
        requested += 1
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
        if is_foreign_cyrillic(entry["title"], entry["bullet_points"]):
            continue
        company, title = _normalized(job["company"]), _normalized(job["title"])
        if (
            len(entry["bullet_points"]) < MIN_BULLETS
            or (company, title) in seen_ads  # the same ad posted again, e.g. once per region
            or per_company.get(company, 0) >= MAX_PER_COMPANY
        ):
            continue
        per_company[company] = per_company.get(company, 0) + 1
        seen_urls.add(ad["url"])
        seen_ads.add((company, title))
        jobs.append({**entry, "sector": sector, "category": ad.get("category", "it")})
    return jobs


def collect_jobs(today: dt.date) -> list[dict]:
    """Ads of every web-demo sector, tagged with "sector" and "category".

    Deduplicated across sectors by URL and by normalized (company, title).
    """
    jobs: list[dict] = []
    seen_urls: set[str] = set()
    seen_ads: set[tuple[str, str]] = set()
    for sector, (categories, limit) in SECTORS.items():
        if sector == "it":
            candidates = [{**ad, "category": "it"} for ad in find_candidates()]
            budget = MAX_DETAIL_REQUESTS
        else:
            candidates = find_sector_candidates(categories)
            budget = limit * SECTOR_DETAIL_FACTOR + SECTOR_DETAIL_SLACK
        jobs.extend(_collect_sector(sector, candidates, limit, budget, today, seen_urls, seen_ads))
    return jobs


def build_snapshot(now: dt.datetime, cache_path: pathlib.Path | None = None) -> dict:
    today = now.astimezone(ZoneInfo("Europe/Tallinn")).date()  # ad end dates are Estonian calendar dates
    try:
        jobs = collect_jobs(today)
    except (OSError, http.client.HTTPException, job_radar.Blocked) as exc:
        raise RefreshError(f"network error: {exc}") from exc
    if len(jobs) < MIN_JOBS:
        raise RefreshError(f"only {len(jobs)} usable ads, need at least {MIN_JOBS}")
    cache = load_translation_cache(cache_path) if cache_path else {}
    jobs = attach_english_translations(jobs, cache=cache)
    jobs = attach_estonian_translations(jobs, cache=cache)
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


def main(path: pathlib.Path = SNAPSHOT_PATH, strict_translations: bool = False) -> int:
    try:
        snapshot = build_snapshot(dt.datetime.now(dt.timezone.utc), cache_path=path)
    except RefreshError as exc:
        print(f"refresh failed, {path.name} left unchanged: {exc}", file=sys.stderr)
        return 1
    print(coverage_summary(snapshot["jobs"]), file=sys.stderr)
    cov = translation_coverage(snapshot["jobs"])
    if strict_translations and any(done < total for done, total in cov.values()):
        print(f"refresh failed, {path.name} left unchanged: --strict-translations and coverage is incomplete", file=sys.stderr)
        return 1
    collected = snapshot["jobs"]
    publishable = fully_translated(collected)
    if len(publishable) < len(collected):
        hint = "" if _default_translator() else " (no DEEPL_API_KEY or GEMINI_API_KEY is set)"
        # "::warning::" turns the line into a GitHub Actions annotation.
        print(f"::warning::leaving out {len(collected) - len(publishable)} ads without a valid translation{hint}")
        blocker = publish_blocker(collected, publishable)
        if blocker:
            print(f"::warning::{path.name} left unchanged: {blocker}")
            return 0
        snapshot["jobs"] = publishable
    write_snapshot(snapshot, path)
    print(f"wrote {len(snapshot['jobs'])} ads to {path}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--strict-translations",
        action="store_true",
        help="fail (and keep the old snapshot) unless every ad has its ET->EN / EN->ET translation; use with an API key",
    )
    sys.exit(main(strict_translations=parser.parse_args().strict_translations))
