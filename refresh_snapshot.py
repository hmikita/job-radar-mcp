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
import urllib.request
from zoneinfo import ZoneInfo

import job_radar

SNAPSHOT_PATH = pathlib.Path(__file__).resolve().parent / "docs" / "jobs_snapshot.json"
SOURCE = "cvkeskus.ee"
MIN_JOBS = 3
MAX_JOBS = 30
MAX_PER_COMPANY = 3
MAX_DETAIL_REQUESTS = 60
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
    r"[\w.+-]+(?:\s*@\s*|\s*[\(\[]\s*at\s*[\)\]]\s*|\s+at\s+)[\w-]+(?:\s*(?:\.|[\(\[]\s*dot\s*[\)\]])\s*[\w-]+)+"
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
    r"|haldamine|juurutamine|tarkvara|andmebaaside|süsteemide|keskkonnas|tööaeg|palk)\b",
    flags=re.I,
)
_URL_PATTERN = re.compile(r"(?:https?://|www\.)\S+", flags=re.I)
TRANSLATION_MAX_BYTES = 512_000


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


def load_translation_cache(path: pathlib.Path) -> dict[str, dict]:
    """Reuse existing EN translations for unchanged ads (re-validated for PII/length/URLs)."""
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
        title_en = job.get("title_en")
        bullets_en = job.get("bullet_points_en")
        if (
            isinstance(url, str)
            and isinstance(title, str)
            and isinstance(bullets, list)
            and is_valid_translation(title, bullets, title_en, bullets_en)
        ):
            cache[url] = {
                "title": title,
                "bullet_points": bullets,
                "title_en": title_en.strip(),
                "bullet_points_en": [b.strip() for b in bullets_en],
            }
    return cache


def _translate_deepl(lines: list[str], api_key: str) -> list[str]:
    endpoint = "https://api-free.deepl.com/v2/translate" if api_key.endswith(":fx") else "https://api.deepl.com/v2/translate"
    body = json.dumps({"text": lines, "source_lang": "ET", "target_lang": "EN-GB"}).encode("utf-8")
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


def _translate_gemini(lines: list[str], api_key: str) -> list[str]:
    endpoint = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
    prompt = (
        "Translate this JSON array of Estonian IT job ad lines into natural, concise English. "
        "Keep all technical names and acronyms unchanged (AI, MCP, API, SQL, ERP, Python, Java, C#, .NET, "
        "Kubernetes, Docker, AWS, CI/CD, React, Node.js, TypeScript, Linux, Git, PostgreSQL). "
        "Return ONLY a JSON array of strings with the exact same length and order.\n"
        + json.dumps(lines, ensure_ascii=False)
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "x-goog-api-key": api_key,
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
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    out = json.loads(text)
    if not isinstance(out, list) or len(out) != len(lines) or not all(isinstance(x, str) and x.strip() for x in out):
        raise ValueError("unexpected Gemini translation shape")
    return [x.strip() for x in out]


def _default_translator():
    deepl_key = os.environ.get("DEEPL_API_KEY", "").strip()
    if deepl_key:
        return lambda lines: _translate_deepl(lines, deepl_key)
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if gemini_key:
        return lambda lines: _translate_gemini(lines, gemini_key)
    return None


def attach_english_translations(
    jobs: list[dict],
    cache: dict[str, dict] | None = None,
    translator=None,
) -> list[dict]:
    """Attach title_en + bullet_points_en to Estonian ads (reusing validated cache; fail-safe on errors)."""
    cache = cache or {}
    translate_fn = translator if translator is not None else _default_translator()
    enriched: list[dict] = []
    for job in jobs:
        entry = dict(job)
        if not needs_english_translation(entry["title"], entry["bullet_points"]):
            enriched.append(entry)
            continue
        cached = cache.get(entry["url"])
        if (
            cached
            and cached["title"] == entry["title"]
            and cached["bullet_points"] == entry["bullet_points"]
            and is_valid_translation(entry["title"], entry["bullet_points"], cached.get("title_en"), cached.get("bullet_points_en"))
        ):
            entry["title_en"] = cached["title_en"].strip()
            entry["bullet_points_en"] = [b.strip() for b in cached["bullet_points_en"]]
            enriched.append(entry)
            continue
        if translate_fn is not None:
            try:
                translated = translate_fn([entry["title"], *entry["bullet_points"]])
                if isinstance(translated, list) and len(translated) == len(entry["bullet_points"]) + 1:
                    t_en = translated[0].strip() if isinstance(translated[0], str) else ""
                    b_en = [b.strip() if isinstance(b, str) else "" for b in translated[1:]]
                    if is_valid_translation(entry["title"], entry["bullet_points"], t_en, b_en):
                        entry["title_en"] = t_en
                        entry["bullet_points_en"] = b_en
            except Exception as exc:  # fail-safe: never abort snapshot refresh due to optional translation
                print(f"translation skipped for {entry['url']}: {exc}", file=sys.stderr)
        enriched.append(entry)
    return enriched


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
        snapshot = build_snapshot(dt.datetime.now(dt.timezone.utc), cache_path=path)
    except RefreshError as exc:
        print(f"refresh failed, {path.name} left unchanged: {exc}", file=sys.stderr)
        return 1
    write_snapshot(snapshot, path)
    print(f"wrote {len(snapshot['jobs'])} ads to {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
