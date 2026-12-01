"""Offline tests for refresh_snapshot.py: job_radar's real parser and guards run against canned HTTP responses."""

import datetime as dt
import json
import urllib.error
import urllib.request

import pytest

import job_radar
import refresh_snapshot
from test_job_radar import _fake_server, offline  # noqa: F401  (offline is a pytest fixture)

NOW = dt.datetime(2026, 12, 1, 6, 15, tzinfo=dt.timezone.utc)
BULLETS = ["Arendad Pythoni teenuseid iga päev", "Hooldad CI/CD torusid ja teste", "Töötad koos meeskonnaga Tallinnas"]
OLD_SNAPSHOT = '{"updated_at": "2026-11-30T06:15:00Z", "jobs": ["old"]}\n'


def _page(company, title="Arendaja", valid_through="2026-12-31", bullets=BULLETS):
    posting = {
        "@type": "JobPosting",
        "title": title,
        "datePosted": "2026-11-25T10:00:00+02:00",
        "validThrough": f"{valid_through}T23:59:00+02:00" if valid_through else "",
        "description": "<ul>" + "".join(f"<li>{b}</li>" for b in bullets) + "</ul>",
    }
    return (
        f"<title>CV Keskus tööpakkumine {company} {title}, 2026-11-25</title>"
        f'<script type="application/ld+json">{json.dumps(posting)}</script>'
    ).encode()


def _site(monkeypatch, ads, listing_order=None):
    """Serve one IT listing page with `ads` ({slug: page bytes or HTTP status}). Returns the requested URLs."""
    listing = "".join(f'<a href="/{s}">x</a>' for s in (listing_order or ads)).encode()
    category = f"{job_radar.BASE}/{job_radar.CATEGORIES['it']}"
    routes = {f"{category}?start=0": (200, None, listing), f"{category}?start=25": (200, None, b"")}
    for slug, page in ads.items():
        routes[f"{job_radar.BASE}/{slug}"] = (page, None, b"") if isinstance(page, int) else (200, None, page)
    return _fake_server(monkeypatch, routes)


def _good_ads(count) -> dict[str, bytes | int]:
    return {f"python-arendaja-firma{i}-100000{i}": _page(f"Firma{i} OÜ") for i in range(1, count + 1)}


def _urls(snapshot):
    return [job["url"] for job in snapshot["jobs"]]


def test_snapshot_structure(offline, monkeypatch):
    _site(monkeypatch, _good_ads(3))
    snapshot = refresh_snapshot.build_snapshot(NOW)
    assert snapshot["updated_at"] == "2026-12-01T06:15:00Z"
    assert snapshot["source"] == "cvkeskus.ee"
    job = snapshot["jobs"][0]
    assert job["url"] == f"{job_radar.BASE}/{job['slug']}"
    assert set(job) == set(job_radar.Job.__annotations__) | {"slug"}
    assert (job["company"], job["posted"], job["valid_through"]) == ("Firma1 OÜ", "2026-11-25", "2026-12-31")
    assert job["bullet_points"] == BULLETS


def test_duplicate_urls_are_fetched_and_listed_once(offline, monkeypatch):
    ads = _good_ads(3)
    first = next(iter(ads))
    requested = _site(monkeypatch, ads, listing_order=[first, *ads, first])
    snapshot = refresh_snapshot.build_snapshot(NOW)
    assert len(_urls(snapshot)) == len(set(_urls(snapshot))) == 3
    assert requested.count(f"{job_radar.BASE}/{first}") == 1


def test_the_two_queries_are_merged_by_url(monkeypatch):
    def ad(slug):
        return {"url": f"{job_radar.BASE}/{slug}", "slug": slug}

    developer, admin = ad("arendaja-x-1000001"), ad("it-spetsialist-x-1000002")
    monkeypatch.setattr(job_radar, "search_jobs", lambda c, words, p: [developer] if words else [admin, developer])
    assert refresh_snapshot.find_candidates() == [developer, admin]


def test_expired_and_undated_ads_are_filtered_out(offline, monkeypatch):
    ads = _good_ads(3)
    ads["arendaja-eile-1000007"] = _page("Eile OÜ", valid_through="2026-11-30")
    ads["arendaja-kuupaevata-1000008"] = _page("Kuupäevata OÜ", valid_through="")
    ads["arendaja-tana-1000009"] = _page("Täna OÜ", valid_through="2026-12-01")  # still valid on its last day
    _site(monkeypatch, ads)
    companies = {job["company"] for job in refresh_snapshot.build_snapshot(NOW)["jobs"]}
    assert companies == {"Firma1 OÜ", "Firma2 OÜ", "Firma3 OÜ", "Täna OÜ"}


def test_expiry_uses_the_estonian_date(offline, monkeypatch):
    ads = _good_ads(3)
    ads["arendaja-eile-1000007"] = _page("Eile OÜ", valid_through="2026-12-01")
    _site(monkeypatch, ads)
    late_utc = dt.datetime(2026, 12, 1, 22, 30, tzinfo=dt.timezone.utc)  # already 2 December in Tallinn
    assert len(refresh_snapshot.build_snapshot(late_utc)["jobs"]) == 3


def test_ads_are_ranked_capped_and_limited_per_company(offline, monkeypatch):
    ads = {f"arendaja-suur-{1000100 + i}": _page("Suur OÜ") for i in range(4)}
    ads |= {f"arendaja-muu{i}-{1000200 + i}": _page(f"Muu{i} OÜ") for i in range(refresh_snapshot.MAX_JOBS + 2)}
    ads["ai-arendaja-tipp-1000300"] = _page("Tipp OÜ")
    ads["klienditeenindaja-pood-1000400"] = _page("Pood OÜ")
    requested = _site(monkeypatch, ads)
    jobs = refresh_snapshot.build_snapshot(NOW)["jobs"]
    assert len(jobs) == refresh_snapshot.MAX_JOBS
    assert jobs[0]["company"] == "Tipp OÜ"
    assert sum(job["company"] == "Suur OÜ" for job in jobs) == refresh_snapshot.MAX_PER_COMPANY
    assert not any("klienditeenindaja" in url for url in requested)


@pytest.mark.parametrize(
    "slug",
    [
        "it-juht-x-1000001",
        "devops-insener-x-1000001",
        "taisarendaja-x-1000001",
        "senior-mlai-engineer-x-1000001",
        "aisaas-ja-andmeteenuste-juht-x-1000001",
        "lead-gtm-engineer-x-1000001",
        "full-stack-vanemarendajatehniline-omanik-x-1000001",
        "protsesside-automatiseerimise-juht-x-1000001",
    ],
)
def test_it_slugs_are_relevant(slug):
    assert refresh_snapshot.relevance(slug) > 0


@pytest.mark.parametrize("slug", ["klienditeenindaja-x-1000001", "maintenance-manager-x-1000001", "arendusjuht-x-1000001"])
def test_other_slugs_are_not_relevant(slug):
    assert refresh_snapshot.relevance(slug) == 0


def test_low_text_is_recomputed_after_contact_lines_are_removed():
    page = _page("Firma OÜ", bullets=[*BULLETS[:2], "Saada CV aadressile mari@firma.ee juba täna"])
    job = job_radar.parse_listing(page.decode(), f"{job_radar.BASE}/arendaja-1000001")
    assert job["low_text"] is False
    assert refresh_snapshot.snapshot_entry("arendaja-1000001", job)["low_text"] is True


def test_contact_details_are_not_republished(offline, monkeypatch):
    contacts = [
        "Saada CV aadressile mari.maasikas@firma.ee juba täna",
        "Kirjuta aadressile nimi (at) firma.ee lisainfo saamiseks",
        "Võta ühendust: personal [AT] ettevotte.co.ee",
        "Contact jane.doe [at] firm [dot] ee for details",
        "Write to jane at firm.ee today",
        "Küsi lisa: +372 5123 4567",
        "Rahvusvaheline +372.5123.4567 kontakt",
        "Helista numbril 51234567",
        "Telefon 5123 4567 tööpäeviti",
        "Telefon 5123.4567 kontoris",
        "Kontakttelefon 512 3456 (Mari)",
        "Helista 5123-4567 või tule külla",
        "Kontori number 612-3456 Tallinnas",
        "Mobiil 51 23 45 67 lisaküsimusteks",
    ]
    keep = [
        "Palgavahemik on 3000 - 4500 € kuus",
        "Brutopalk 5000-6000 € sõltuvalt kogemusest",
        "Projekt kestab perioodil 2025-2026 täistööajaga",
        "Kandideerimise tähtaeg on 2026-12-31 kell 17:00",
    ]
    ads = _good_ads(2)
    ads["arendaja-kontakt-1000007"] = _page("Kontakt OÜ", bullets=[*BULLETS, *keep, *contacts])
    _site(monkeypatch, ads)
    job = next(j for j in refresh_snapshot.build_snapshot(NOW)["jobs"] if j["company"] == "Kontakt OÜ")
    assert job["bullet_points"] == [*BULLETS, *keep]


def test_removed_and_nearly_empty_ads_are_skipped(offline, monkeypatch):
    ads = _good_ads(3)
    ads["arendaja-kadunud-1000007"] = 404
    ads["arendaja-maha-1000008"] = 410
    ads["arendaja-pilt-1000009"] = _page("Pilt OÜ", bullets=BULLETS[:2])
    _site(monkeypatch, ads)
    assert len(refresh_snapshot.build_snapshot(NOW)["jobs"]) == 3


def _run_main(tmp_path):
    path = tmp_path / "jobs_snapshot.json"
    path.write_text(OLD_SNAPSHOT, encoding="utf-8")
    return refresh_snapshot.main(path), path


def _assert_preserved(code, path):
    assert code != 0
    assert path.read_text(encoding="utf-8") == OLD_SNAPSHOT
    assert list(path.parent.iterdir()) == [path]  # no temporary file left behind


@pytest.fixture
def frozen_clock(monkeypatch):
    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(refresh_snapshot.dt, "datetime", Clock)


def test_too_few_ads_keeps_the_old_snapshot(offline, frozen_clock, monkeypatch, tmp_path, capsys):
    _site(monkeypatch, _good_ads(2))
    _assert_preserved(*_run_main(tmp_path))
    assert "only 2 usable ads" in capsys.readouterr().err


def test_empty_listing_keeps_the_old_snapshot(offline, frozen_clock, monkeypatch, tmp_path):
    _site(monkeypatch, {})
    _assert_preserved(*_run_main(tmp_path))


@pytest.mark.parametrize("error", [urllib.error.URLError("no route to host"), TimeoutError("timed out")])
def test_search_network_error_keeps_the_old_snapshot(offline, monkeypatch, tmp_path, error):
    def fail(url):
        raise error

    monkeypatch.setattr(job_radar, "_fetch", fail)
    _assert_preserved(*_run_main(tmp_path))


@pytest.mark.parametrize("status", [403, 429, 503])
def test_site_error_on_one_ad_keeps_the_old_snapshot(offline, frozen_clock, monkeypatch, tmp_path, status):
    ads = _good_ads(5)
    ads["arendaja-viga-1000009"] = status
    _site(monkeypatch, ads)
    _assert_preserved(*_run_main(tmp_path))


def test_off_host_redirect_on_search_keeps_the_old_snapshot(offline, monkeypatch, tmp_path):
    category = f"{job_radar.BASE}/{job_radar.CATEGORIES['it']}?start=0"
    _fake_server(monkeypatch, {category: (302, "https://evil.example.com/", b"")})
    _assert_preserved(*_run_main(tmp_path))


def test_successful_run_replaces_the_snapshot(offline, frozen_clock, monkeypatch, tmp_path):
    _site(monkeypatch, _good_ads(3))
    code, path = _run_main(tmp_path)
    assert code == 0
    assert len(json.loads(path.read_text(encoding="utf-8"))["jobs"]) == 3
    assert path.stat().st_mode & 0o777 == 0o644
    assert list(tmp_path.iterdir()) == [path]


def test_committed_snapshot_has_only_real_ad_links():
    snapshot = json.loads(refresh_snapshot.SNAPSHOT_PATH.read_text(encoding="utf-8"))
    assert snapshot["source"] == "cvkeskus.ee"
    assert len(snapshot["jobs"]) >= refresh_snapshot.MIN_JOBS
    urls = [job["url"] for job in snapshot["jobs"]]
    assert len(set(urls)) == len(urls)
    for job in snapshot["jobs"]:
        assert job_radar.LISTING_URL.fullmatch(job["url"])
        assert job["url"] == f"{job_radar.BASE}/{job['slug']}"
        assert not any(refresh_snapshot.CONTACT.search(b) for b in job["bullet_points"])
        assert job["low_text"] is (len(job["bullet_points"]) < job_radar.LOW_TEXT_BULLETS)
        if "title_en" in job or "bullet_points_en" in job:
            assert refresh_snapshot.is_valid_translation(
                job["title"], job["bullet_points"], job.get("title_en"), job.get("bullet_points_en")
            )


@pytest.mark.parametrize(
    ("title", "bullets", "expected"),
    [
        ("AI-AGENTIDE ARENDAJA", ["Ehitad Pythonis AI-agente ja API-sid."], True),
        ("DevOps-insener", ["Kubernetes-keskkondade haldamine ja arendamine."], True),
        ("Senior ML/AI Platform Engineer", ["Design, build and optimise Core AI Platform services."], False),
        ("Staff Software Engineer, Fintech", ["Own the architecture of the fintech platform end to end."], False),
    ],
)
def test_needs_english_translation_detects_estonian_vs_english(title, bullets, expected):
    assert refresh_snapshot.needs_english_translation(title, bullets) is expected


def test_translation_cache_reuses_unchanged_ads_and_translates_new_ones(tmp_path):
    url1 = f"{job_radar.BASE}/ai-arendaja-1000001"
    url2 = f"{job_radar.BASE}/devops-insener-1000002"
    existing = {
        "updated_at": "2026-12-01T00:00:00Z",
        "source": "cvkeskus.ee",
        "jobs": [
            {
                "url": url1,
                "title": "AI-arendaja",
                "bullet_points": ["Ehitad Pythonis AI-agente ja API-sid."],
                "title_en": "AI Developer",
                "bullet_points_en": ["Build AI agents and APIs in Python."],
            }
        ],
    }
    path = tmp_path / "jobs_snapshot.json"
    path.write_text(json.dumps(existing), encoding="utf-8")
    cache = refresh_snapshot.load_translation_cache(path)

    calls = []

    def fake_translator(lines):
        calls.append(lines)
        return ["DevOps Engineer", "Manage Kubernetes clusters and CI/CD pipelines."]

    jobs = [
        {"url": url1, "title": "AI-arendaja", "bullet_points": ["Ehitad Pythonis AI-agente ja API-sid."]},
        {"url": url2, "title": "DevOps-insener", "bullet_points": ["Haldad Kubernetes klastreid ja CI/CD torusid."]},
    ]
    out = refresh_snapshot.attach_english_translations(jobs, cache=cache, translator=fake_translator)
    assert len(calls) == 1
    assert out[0]["title_en"] == "AI Developer"
    assert out[1]["title_en"] == "DevOps Engineer"
    assert out[1]["bullet_points_en"] == ["Manage Kubernetes clusters and CI/CD pipelines."]


def test_translation_errors_and_pii_leaks_are_failsafe():
    job = {"url": f"{job_radar.BASE}/ai-arendaja-1000001", "title": "AI-arendaja", "bullet_points": ["Ehitad Pythonis AI-agente ja API-sid."]}

    def failing_translator(lines):
        raise RuntimeError("api down")

    assert "title_en" not in refresh_snapshot.attach_english_translations([job], translator=failing_translator)[0]

    for bad in [
        ["AI Developer", "Send CV to recruiter@example.com today"],
        ["AI Developer (recruiter@example.com)", "Build AI agents in Python."],
        ["A" * 500, "Build AI agents in Python."],
        ["AI Developer https://evil.example.com/phish", "Build AI agents in Python."],
        ["AI Developer", "Visit https://evil.example.com for details."],
    ]:
        out = refresh_snapshot.attach_english_translations([job], translator=lambda _lines, b=bad: b)
        assert "title_en" not in out[0]

    # Cached entries with PII or injected URLs are rejected on load and attach
    poisoned_cache = {
        job["url"]: {
            "title": job["title"],
            "bullet_points": job["bullet_points"],
            "title_en": "AI Developer +372 5123 4567",
            "bullet_points_en": ["Build AI agents in Python."],
        }
    }
    assert "title_en" not in refresh_snapshot.attach_english_translations([job], cache=poisoned_cache, translator=lambda _: None)[0]


def test_translation_opener_disables_redirects():
    handlers = [h for h in refresh_snapshot._TRANSLATION_OPENER.handlers if isinstance(h, urllib.request.HTTPRedirectHandler)]
    assert [type(h) for h in handlers] == [refresh_snapshot._NoRedirectHandler]
