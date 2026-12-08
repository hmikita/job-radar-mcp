"""Offline tests for refresh_snapshot.py: job_radar's real parser and guards run against canned HTTP responses."""

import datetime as dt
import io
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


def _site(monkeypatch, ads, listing_order=None, other=None):
    """Serve one IT listing page with `ads` ({slug: page bytes or HTTP status}). Returns the requested URLs.

    `other` maps a non-IT category key to its own ads; every category not served has an empty listing.
    """
    routes = {}
    for key, category_ads, order in [("it", ads, listing_order), *((k, v, None) for k, v in (other or {}).items())]:
        category = f"{job_radar.BASE}/{job_radar.CATEGORIES[key]}"
        listing = "".join(f'<a href="/{s}">x</a>' for s in (order or category_ads)).encode()
        routes[f"{category}?start=0"] = (200, None, listing)
        for slug, page in category_ads.items():
            routes[f"{job_radar.BASE}/{slug}"] = (page, None, b"") if isinstance(page, int) else (200, None, page)
    for key, slug in job_radar.CATEGORIES.items():
        for start in (0, 25, 50, 75):
            routes.setdefault(f"{job_radar.BASE}/{slug}?start={start}", (200, None, b""))
    return _fake_server(monkeypatch, routes)


def _good_ads(count) -> dict[str, bytes | int]:
    return {f"python-arendaja-firma{i}-100000{i}": _page(f"Firma{i} OÜ") for i in range(1, count + 1)}


def _echo_translator(lines):
    return [f"Line {i}" for i in range(len(lines))]


def _urls(snapshot):
    return [job["url"] for job in snapshot["jobs"]]


def test_snapshot_structure(offline, monkeypatch):
    _site(monkeypatch, _good_ads(3))
    snapshot = refresh_snapshot.build_snapshot(NOW)
    assert snapshot["updated_at"] == "2026-12-01T06:15:00Z"
    assert snapshot["source"] == "cvkeskus.ee"
    job = snapshot["jobs"][0]
    assert job["url"] == f"{job_radar.BASE}/{job['slug']}"
    assert set(job) == set(job_radar.Job.__annotations__) | {"slug", "sector", "category"}
    assert (job["sector"], job["category"]) == ("it", "it")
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
    ads = {f"arendaja-suur-{1000100 + i}": _page("Suur OÜ", f"Arendaja {i}") for i in range(4)}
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
        "Lisainfo töö kohta: joel.sarv[ätt]err.ee",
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
    monkeypatch.setattr(refresh_snapshot, "_default_translator", lambda suffix="en": _echo_translator)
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


# --- v0.5.0: multi-sector snapshot and bidirectional translation -------------------------------------------------

BAR_BULLETS = ["Valmistad kokteile ja teenindad külalisi", "Töötad vahetustega Tallinna kesklinnas", "Hoolitsed baari puhtuse ja varu eest"]


def test_sector_definitions_use_real_categories_and_the_agreed_limits():
    assert list(refresh_snapshot.SECTORS) == ["it", "hospitality", "service_sales", "logistics_industry", "office_finance"]
    assert {c for cats, _ in refresh_snapshot.SECTORS.values() for c in cats} <= set(job_radar.CATEGORIES)
    assert refresh_snapshot.SECTORS["hospitality"] == (("toitlustus", "turism"), 25)
    assert refresh_snapshot.SECTORS["service_sales"] == (("klienditeenindus", "muuk"), 20)
    assert refresh_snapshot.SECTORS["logistics_industry"] == (("logistika", "tootmine", "ehitus"), 20)
    assert refresh_snapshot.SECTORS["office_finance"] == (("assisteerimine", "finants", "turundus"), 15)
    assert sum(limit for _, limit in refresh_snapshot.SECTORS.values()) <= 120


def test_every_sector_is_collected_tagged_and_deduplicated_by_url(offline, monkeypatch):
    it = _good_ads(3)
    shared = "baarmen-tallinnas-baar-ou-1000500"
    other = {
        "toitlustus": {shared: _page("Baar OÜ", "Baarmen", bullets=BAR_BULLETS), "kokk-pood-1000501": _page("Kokk OÜ", "Kokk", bullets=BAR_BULLETS)},
        "turism": {shared: _page("Baar OÜ", "Baarmen", bullets=BAR_BULLETS), "hotell-vastuvott-1000502": _page("Hotell OÜ", "Vastuvõtt", bullets=BAR_BULLETS)},
        "muuk": {"muugiesindaja-kauplus-1000503": _page("Kauplus OÜ", "Müügiesindaja", bullets=BAR_BULLETS)},
        "logistika": {"laotootaja-ladu-1000504": _page("Ladu OÜ", "Laotööline", bullets=BAR_BULLETS)},
        "finants": {"raamatupidaja-firma-1000505": _page("Firma OÜ", "Raamatupidaja", bullets=BAR_BULLETS)},
    }
    requested = _site(monkeypatch, _good_ads(3) | it, other=other)
    jobs = refresh_snapshot.build_snapshot(NOW)["jobs"]
    tags = {job["slug"]: (job["sector"], job["category"]) for job in jobs}
    assert tags[shared] == ("hospitality", "toitlustus")  # first category wins, listed once
    assert tags["hotell-vastuvott-1000502"] == ("hospitality", "turism")
    assert tags["muugiesindaja-kauplus-1000503"] == ("service_sales", "muuk")
    assert tags["laotootaja-ladu-1000504"] == ("logistics_industry", "logistika")
    assert tags["raamatupidaja-firma-1000505"] == ("office_finance", "finants")
    assert {tags[s] for s in tags if s.startswith("python-arendaja")} == {("it", "it")}
    assert len({job["url"] for job in jobs}) == len(jobs)
    assert requested.count(f"{job_radar.BASE}/{shared}") == 1  # fetched once even though two categories list it
    assert [job["sector"] for job in jobs] == sorted((job["sector"] for job in jobs), key=list(refresh_snapshot.SECTORS).index)


def test_non_it_sectors_skip_the_it_relevance_filter_and_cap_ads_per_company(offline, monkeypatch):
    other = {"toitlustus": {f"kelner-restoran-{1000600 + i}": _page("Sama OÜ", f"Kelner {i}", bullets=BAR_BULLETS) for i in range(5)}}
    _site(monkeypatch, _good_ads(3), other=other)
    hospitality = [job for job in refresh_snapshot.build_snapshot(NOW)["jobs"] if job["sector"] == "hospitality"]
    assert len(hospitality) == refresh_snapshot.MAX_PER_COMPANY  # "kelner" has relevance 0 but is kept; 3 per company


def test_sector_limit_and_category_interleaving(offline, monkeypatch):
    monkeypatch.setitem(refresh_snapshot.SECTORS, "hospitality", (("toitlustus", "turism"), 4))
    other = {
        "toitlustus": {f"kokk-a{i}-{1000700 + i}": _page(f"Toit{i} OÜ", "Kokk", bullets=BAR_BULLETS) for i in range(6)},
        "turism": {f"hotell-b{i}-{1000710 + i}": _page(f"Hotell{i} OÜ", "Hotell", bullets=BAR_BULLETS) for i in range(6)},
    }
    _site(monkeypatch, _good_ads(3), other=other)
    hospitality = [job for job in refresh_snapshot.build_snapshot(NOW)["jobs"] if job["sector"] == "hospitality"]
    assert [job["category"] for job in hospitality] == ["toitlustus", "turism", "toitlustus", "turism"]


def test_site_error_in_a_non_it_category_keeps_the_old_snapshot(offline, monkeypatch, tmp_path):
    ads = _good_ads(3)
    other = {"toitlustus": {"kelner-viga-1000800": 503}}
    _site(monkeypatch, ads, other=other)
    _assert_preserved(*_run_main(tmp_path))


EN_ENTRY = {
    "url": f"{job_radar.BASE}/ml-engineer-bolt-1000001",
    "title": "Senior ML Engineer",
    "bullet_points": ["Design and build scalable ML services.", "Own reliability and cost of the platform."],
}
ET_ENTRY = {
    "url": f"{job_radar.BASE}/ai-arendaja-1000002",
    "title": "AI-arendaja",
    "bullet_points": ["Ehitad Pythonis AI-agente ja API-sid.", "Töötad koos meeskonnaga Tallinnas."],
}


def test_needs_estonian_translation_is_the_complement_of_estonian_and_skips_cyrillic():
    assert refresh_snapshot.needs_estonian_translation(EN_ENTRY["title"], EN_ENTRY["bullet_points"]) is True
    assert refresh_snapshot.needs_estonian_translation(ET_ENTRY["title"], ET_ENTRY["bullet_points"]) is False
    assert refresh_snapshot.needs_estonian_translation("Продавец-консультант", ["Работа в магазине, полный день."]) is False
    assert refresh_snapshot.needs_english_translation("KLIENDITEENINDAJA", ["Pakume paindlikku töögraafikut ja koolitust."]) is True


def test_english_ads_get_estonian_translations_and_estonian_ads_get_english_ones():
    et_calls, en_calls = [], []

    def to_et(lines):
        et_calls.append(lines)
        return ["Vanem ML-insener", "Projekteeri ja ehita skaleeritavaid ML-teenuseid.", "Vastutad platvormi töökindluse ja kulu eest."]

    def to_en(lines):
        en_calls.append(lines)
        return ["AI Developer", "Build AI agents and APIs in Python.", "Work with the team in Tallinn."]

    jobs = [dict(EN_ENTRY), dict(ET_ENTRY)]
    jobs = refresh_snapshot.attach_english_translations(jobs, translator=to_en)
    jobs = refresh_snapshot.attach_estonian_translations(jobs, translator=to_et)
    assert len(en_calls) == len(et_calls) == 1
    assert en_calls[0][0] == "AI-arendaja" and et_calls[0][0] == "Senior ML Engineer"  # each direction gets only its own ads
    en_ad, et_ad = jobs
    assert "title_en" not in en_ad and en_ad["title_et"] == "Vanem ML-insener" and len(en_ad["bullet_points_et"]) == 2
    assert "title_et" not in et_ad and et_ad["title_en"] == "AI Developer" and len(et_ad["bullet_points_en"]) == 2
    assert refresh_snapshot.coverage_summary(jobs) == "translated ET->EN: 1/1, EN->ET: 1/1"


def test_estonian_translations_reject_pii_urls_length_and_bad_shape():
    for bad in [
        ["Vanem insener", "Saada CV recruiter@example.com", "Vastutad platvormi eest."],
        ["Vanem insener +372 5123 4567", "Projekteeri teenuseid.", "Vastutad platvormi eest."],
        ["A" * 500, "Projekteeri teenuseid.", "Vastutad platvormi eest."],
        ["Vanem insener", "Vaata https://evil.example.com/phish", "Vastutad platvormi eest."],
        ["Vanem insener", "Projekteeri teenuseid."],  # wrong count
        ["Vanem insener", "", "Vastutad platvormi eest."],  # blank line
    ]:
        out = refresh_snapshot.attach_estonian_translations([dict(EN_ENTRY)], translator=lambda _l, b=bad: b)
        assert "title_et" not in out[0] and "bullet_points_et" not in out[0], bad

    def failing(lines):
        raise RuntimeError("api down")

    assert "title_et" not in refresh_snapshot.attach_estonian_translations([dict(EN_ENTRY)], translator=failing)[0]


def test_translation_cache_preserves_both_directions_and_skips_the_api(tmp_path):
    snapshot = {
        "jobs": [
            {**ET_ENTRY, "title_en": "AI Developer", "bullet_points_en": ["Build AI agents and APIs in Python.", "Work with the team in Tallinn."]},
            {**EN_ENTRY, "title_et": "Vanem ML-insener", "bullet_points_et": ["Projekteeri ML-teenuseid.", "Vastutad platvormi eest."]},
            {**EN_ENTRY, "url": f"{job_radar.BASE}/poisoned-1000003", "title_et": "Insener +372 5123 4567", "bullet_points_et": ["a", "b"]},
        ]
    }
    path = tmp_path / "jobs_snapshot.json"
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    cache = refresh_snapshot.load_translation_cache(path)
    assert set(cache) == {ET_ENTRY["url"], EN_ENTRY["url"]}  # poisoned entry never enters the cache
    assert "title_en" in cache[ET_ENTRY["url"]] and "title_et" not in cache[ET_ENTRY["url"]]
    assert "title_et" in cache[EN_ENTRY["url"]]

    def must_not_run(_lines):
        raise AssertionError("cached ads must not be translated again")

    jobs = [dict(ET_ENTRY), dict(EN_ENTRY)]
    jobs = refresh_snapshot.attach_english_translations(jobs, cache=cache, translator=must_not_run)
    jobs = refresh_snapshot.attach_estonian_translations(jobs, cache=cache, translator=must_not_run)
    assert jobs[0]["title_en"] == "AI Developer" and jobs[1]["title_et"] == "Vanem ML-insener"
    # A changed ad text invalidates the cached translation.
    changed = dict(EN_ENTRY, bullet_points=["Something new entirely.", "Own reliability and cost of the platform."])
    out = refresh_snapshot.attach_estonian_translations([changed], cache=cache, translator=lambda _l: None)
    assert "title_et" not in out[0]


def test_default_translators_use_the_right_language_pair(monkeypatch):
    sent = []

    def fake_deepl(lines, key, source, target):
        sent.append((source, target))
        return lines

    monkeypatch.setattr(refresh_snapshot, "_translate_deepl", fake_deepl)
    monkeypatch.setenv("DEEPL_API_KEY", "k:fx")
    refresh_snapshot._default_translator("en")(["x"])
    refresh_snapshot._default_translator("et")(["x"])
    assert sent == [("ET", "EN-GB"), ("EN", "ET")]
    monkeypatch.delenv("DEEPL_API_KEY")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert refresh_snapshot._default_translator("et") is None


def test_deepl_and_gemini_requests_name_source_and_target(monkeypatch):
    bodies = []

    class Resp:
        def __init__(self, payload):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, _n):
            return json.dumps(self.payload).encode()

    def fake_open(req, timeout):
        bodies.append((req.full_url, json.loads(req.data)))
        if "deepl" in req.full_url:
            return Resp({"translations": [{"text": "Tere"}]})
        return Resp({"candidates": [{"content": {"parts": [{"text": json.dumps(["Tere"])}]}}]})

    monkeypatch.setattr(refresh_snapshot._TRANSLATION_OPENER, "open", fake_open)
    monkeypatch.setattr(refresh_snapshot, "_gemini_working_model", None)  # restored after the test
    refresh_snapshot._translate_deepl(["Hello"], "k:fx", "EN", "ET")
    refresh_snapshot._translate_gemini(["Hello"], "k", "EN", "ET")
    assert (bodies[0][1]["source_lang"], bodies[0][1]["target_lang"]) == ("EN", "ET")
    assert "English job ad lines into natural, concise Estonian" in bodies[1][1]["contents"][0]["parts"][0]["text"]


def test_strict_translations_flag_keeps_the_old_snapshot_when_coverage_is_incomplete(offline, frozen_clock, monkeypatch, tmp_path, capsys):
    _site(monkeypatch, _good_ads(3))
    monkeypatch.delenv("DEEPL_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    path = tmp_path / "jobs_snapshot.json"
    path.write_text(OLD_SNAPSHOT, encoding="utf-8")
    assert refresh_snapshot.main(path, strict_translations=True) != 0
    captured = capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == OLD_SNAPSHOT
    assert "translated ET->EN: 0/3, EN->ET: 0/0" in captured
    assert "--strict-translations" in captured
    # Without the flag the same run succeeds and still logs the summary, but publishes nothing untranslated.
    _site(monkeypatch, _good_ads(3))
    assert refresh_snapshot.main(path) == 0
    assert "translated ET->EN: 0/3, EN->ET: 0/0" in capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == OLD_SNAPSHOT


def test_committed_snapshot_is_multi_sector_and_fully_translated():
    snapshot = json.loads(refresh_snapshot.SNAPSHOT_PATH.read_text(encoding="utf-8"))
    jobs = snapshot["jobs"]
    assert {job["sector"] for job in jobs} == set(refresh_snapshot.SECTORS)
    for job in jobs:
        assert job["sector"] in refresh_snapshot.SECTORS
        assert job["category"] in refresh_snapshot.SECTORS[job["sector"]][0]
    cov = refresh_snapshot.translation_coverage(jobs)
    assert cov["en"][0] == cov["en"][1] > 0, f"ET ads without an English translation: {cov['en']}"
    assert cov["et"][0] == cov["et"][1] > 0, f"EN ads without an Estonian translation: {cov['et']}"
    for job in jobs:
        for suffix in ("en", "et"):
            if f"title_{suffix}" in job or f"bullet_points_{suffix}" in job:
                assert refresh_snapshot.is_valid_translation(
                    job["title"], job["bullet_points"], job.get(f"title_{suffix}"), job.get(f"bullet_points_{suffix}")
                )


# --- untranslated ads never reach the published snapshot, and do not fail the scheduled run ------------------------


@pytest.fixture
def no_keys(monkeypatch):
    monkeypatch.delenv("DEEPL_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)


@pytest.mark.parametrize("failure", ["rejected", "raises"])
def test_an_ad_that_fails_translation_is_left_out(offline, frozen_clock, no_keys, monkeypatch, tmp_path, capsys, failure):
    ads = _good_ads(3)
    ads["arendaja-katki-1000009"] = _page("Katki OÜ", "Katkine arendaja")
    _site(monkeypatch, ads)

    def translator(lines):
        if "Katkine arendaja" not in lines:
            return _echo_translator(lines)
        if failure == "raises":
            raise urllib.error.URLError("429 rate limited")
        out = _echo_translator(lines)
        out[lines.index("Katkine arendaja")] = "Developer https://evil.example.com"
        return out

    monkeypatch.setattr(refresh_snapshot, "_default_translator", lambda suffix="en": translator)
    code, path = _run_main(tmp_path)
    assert code == 0
    jobs = json.loads(path.read_text(encoding="utf-8"))["jobs"]
    assert {job["company"] for job in jobs} == {"Firma1 OÜ", "Firma2 OÜ", "Firma3 OÜ"}
    assert refresh_snapshot.translation_coverage(jobs)["en"] == (3, 3)
    assert "::warning::leaving out 1 ads" in capsys.readouterr().out


def test_without_a_key_new_ads_are_left_out_and_cached_translations_are_published(offline, frozen_clock, no_keys, monkeypatch, tmp_path, capsys):
    _site(monkeypatch, _good_ads(4))
    seed = refresh_snapshot.build_snapshot(NOW)
    seed["jobs"] = refresh_snapshot.attach_english_translations(seed["jobs"][:3], translator=_echo_translator)  # the 4th ad is new
    path = tmp_path / "jobs_snapshot.json"
    refresh_snapshot.write_snapshot(seed, path)

    assert refresh_snapshot.main(path) == 0
    jobs = json.loads(path.read_text(encoding="utf-8"))["jobs"]
    assert {job["company"] for job in jobs} == {"Firma1 OÜ", "Firma2 OÜ", "Firma3 OÜ"}
    assert all(job["title_en"] for job in jobs)
    assert "no DEEPL_API_KEY or GEMINI_API_KEY is set" in capsys.readouterr().out


def test_without_a_key_or_cache_the_old_snapshot_is_kept_and_the_run_succeeds(offline, frozen_clock, no_keys, monkeypatch, tmp_path, capsys):
    _site(monkeypatch, _good_ads(3))
    code, path = _run_main(tmp_path)
    assert code == 0
    assert path.read_text(encoding="utf-8") == OLD_SNAPSHOT
    assert list(tmp_path.iterdir()) == [path]
    assert "left unchanged: only 0 fully translated ads" in capsys.readouterr().out


def test_dropping_untranslated_ads_must_not_empty_a_sector_or_a_direction():
    def done(entry, suffix, sector):
        return {**entry, "sector": sector, f"title_{suffix}": "x"}

    et = [done(ET_ENTRY, "en", "it") for _ in range(3)]
    english = done(EN_ENTRY, "et", "it")
    untranslated = {**ET_ENTRY, "sector": "hospitality"}
    for collected, reason in [([*et, untranslated], "sector(s): hospitality"), ([*et, {**EN_ENTRY, "sector": "it"}], "'et' translation")]:
        publishable = refresh_snapshot.fully_translated(collected)
        assert publishable == collected[:-1]
        assert reason in refresh_snapshot.publish_blocker(collected, publishable)
    complete = [*et, english]
    assert refresh_snapshot.publish_blocker(complete, refresh_snapshot.fully_translated(complete)) is None


# --- Cyrillic ads cannot be shown in the ET/EN demo ----------------------------------------------------------------

RU_TITLE = "Водитель для международных перевозок"
RU_BULLETS = ["Готовность работать в экипаже", "Опыт работы водителем от 1 года", "Действующий код 95"]


@pytest.mark.parametrize(
    ("title", "bullets", "expected"),
    [
        (RU_TITLE, RU_BULLETS, True),
        (RU_TITLE, [*RU_BULLETS, "Töö ja palk"], True),  # a few Estonian words do not make it an Estonian ad
        ("Driver", ["Drive trucks across Europe.", "Требуется водитель."], True),
        ("Baarmen", [*BAR_BULLETS, "Kasuks tuleb: добрый день"], False),
        ("Baarmen", BAR_BULLETS, False),
        ("Senior ML Engineer", ["Design and build scalable ML services."], False),
    ],
)
def test_foreign_cyrillic_detection(title, bullets, expected):
    assert refresh_snapshot.is_foreign_cyrillic(title, bullets) is expected


def test_russian_ads_are_not_collected(offline, monkeypatch):
    other = {
        "logistika": {
            "voditel-express-1000900": _page("Express OÜ", RU_TITLE, bullets=RU_BULLETS),
            "autojuht-vedu-1000901": _page("Vedu OÜ", "Autojuht", bullets=BAR_BULLETS),
        }
    }
    _site(monkeypatch, _good_ads(3), other=other)
    jobs = refresh_snapshot.build_snapshot(NOW)["jobs"]
    assert [job["company"] for job in jobs if job["sector"] == "logistics_industry"] == ["Vedu OÜ"]


def test_fully_translated_drops_russian_ads():
    russian = {"title": RU_TITLE, "bullet_points": RU_BULLETS}
    english = {**EN_ENTRY, "title_et": "Vanem ML-insener"}
    assert refresh_snapshot.fully_translated([russian, english]) == [english]


# --- detail-request budget and repeated ads ------------------------------------------------------------------------


def test_dropped_russian_ads_leave_enough_budget_to_fill_a_sector(offline, monkeypatch):
    limit = 10
    monkeypatch.setitem(refresh_snapshot.SECTORS, "hospitality", (("toitlustus",), limit))
    budget = limit * refresh_snapshot.SECTOR_DETAIL_FACTOR + refresh_snapshot.SECTOR_DETAIL_SLACK
    russian = {f"povar-{1001000 + i}": _page(f"Ru{i} OÜ", RU_TITLE, bullets=RU_BULLETS) for i in range(18)}
    estonian = {f"kokk-{1001100 + i}": _page(f"Et{i} OÜ", "Kokk", bullets=BAR_BULLETS) for i in range(limit + 5)}

    def run(ads):
        job_radar._cache.clear()  # otherwise the second run reads the first run's listing page
        requested = _site(monkeypatch, _good_ads(3), other={"toitlustus": ads})
        jobs = refresh_snapshot.build_snapshot(NOW)["jobs"]
        fetched = [url for url in requested if url.removeprefix(f"{job_radar.BASE}/") in ads]
        return [job for job in jobs if job["sector"] == "hospitality"], len(fetched)

    jobs, fetched = run(russian | estonian)
    assert len(jobs) == limit and fetched == len(russian) + limit

    too_many = {f"povar-{1001200 + i}": _page(f"Ru{i} OÜ", RU_TITLE, bullets=RU_BULLETS) for i in range(budget)}
    jobs, fetched = run(too_many | estonian)
    assert jobs == [] and fetched == budget  # the budget is still a hard upper bound


def test_repeated_company_and_title_is_listed_once_and_costs_no_company_quota(offline, monkeypatch):
    def ad(title, company="Laania Estonia OÜ"):
        return _page(company, title, bullets=BAR_BULLETS)

    other = {
        "klienditeenindus": {
            "ostujuht-raplamaal-1001300": ad("OSTUJUHT (PÕHJA- EESTI)"),
            "ostujuht-harjumaal-1001301": ad("  Ostujuht   (põhja- eesti) ", "LAANIA  Estonia OÜ"),
            "metsameister-1001302": ad("Metsameister"),
            "autojuht-1001303": ad("Autojuht"),
        },
        "logistika": {
            "ostujuht-parnumaal-1001304": ad("Ostujuht (Põhja- Eesti)"),
            "ostujuht-teine-firma-1001305": ad("Ostujuht (Põhja- Eesti)", "Teine OÜ"),
        },
    }
    _site(monkeypatch, _good_ads(3), other=other)
    slugs = [job["slug"] for job in refresh_snapshot.build_snapshot(NOW)["jobs"] if job["sector"] != "it"]
    assert slugs == ["ostujuht-raplamaal-1001300", "metsameister-1001302", "autojuht-1001303", "ostujuht-teine-firma-1001305"]


# --- Gemini model fallback, rate limits and batched translation -----------------------------------------------------


class _GeminiApi:
    """Queue HTTP errors per model in `errors`; every other call succeeds."""

    def __init__(self):
        self.errors: dict[str, list[tuple[int, dict]]] = {}
        self.models: list[str] = []
        self.sleeps: list[float] = []

    def open(self, req, timeout):
        model = req.full_url.rsplit("/", 1)[1].removesuffix(":generateContent")
        self.models.append(model)
        if self.errors.get(model):
            code, headers = self.errors[model].pop(0)
            raise urllib.error.HTTPError(req.full_url, code, "error", headers, None)
        body = {"candidates": [{"content": {"parts": [{"text": json.dumps(["Tere"])}]}}]}
        return io.BytesIO(json.dumps(body).encode())


@pytest.fixture
def gemini(monkeypatch):
    api = _GeminiApi()
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.setattr(refresh_snapshot._TRANSLATION_OPENER, "open", api.open)
    monkeypatch.setattr(refresh_snapshot, "_SLEEP", api.sleeps.append)
    monkeypatch.setattr(refresh_snapshot, "_gemini_working_model", None)
    monkeypatch.setattr(refresh_snapshot, "_gemini_rate_limited", False)
    return api


def _gemini_call():
    return refresh_snapshot._translate_gemini(["Hello"], "k", "EN", "ET")


def test_gemini_404_falls_back_to_the_next_model_and_remembers_it(gemini):
    first, second = refresh_snapshot.GEMINI_MODELS[:2]
    gemini.errors[first] = [(404, {})]
    assert _gemini_call() == ["Tere"]
    assert _gemini_call() == ["Tere"]
    assert gemini.models == [first, second, second]


def test_gemini_model_variable_is_tried_first(gemini, monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "my-model")
    gemini.errors["my-model"] = [(404, {})]
    assert _gemini_call() == ["Tere"]
    assert gemini.models == ["my-model", refresh_snapshot.GEMINI_MODELS[0]]


def test_gemini_raises_when_no_model_exists_and_does_not_hide_other_errors(gemini):
    gemini.errors = {model: [(404, {})] for model in refresh_snapshot.GEMINI_MODELS}
    with pytest.raises(urllib.error.HTTPError):
        _gemini_call()
    assert gemini.models == list(refresh_snapshot.GEMINI_MODELS)
    gemini.models.clear()
    gemini.errors = {refresh_snapshot.GEMINI_MODELS[0]: [(403, {})]}
    with pytest.raises(urllib.error.HTTPError):
        _gemini_call()
    assert len(gemini.models) == 1 and gemini.sleeps == []


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ([{}, {}], [2.0, 5.0]),
        ([{"Retry-After": "7"}, {"Retry-After": "900"}], [7.0, 15.0]),
        ([{"Retry-After": "Wed, 09 Dec 2026 07:00:00 GMT"}, {"Retry-After": "nan"}], [2.0, 5.0]),
    ],
)
def test_gemini_429_is_retried_after_a_pause(gemini, headers, expected):
    gemini.errors[refresh_snapshot.GEMINI_MODELS[0]] = [(429, h) for h in headers]
    assert _gemini_call() == ["Tere"]
    assert gemini.sleeps == expected
    assert gemini.models == [refresh_snapshot.GEMINI_MODELS[0]] * 3


def test_gemini_stops_waiting_once_the_rate_limit_persists(gemini):
    model = refresh_snapshot.GEMINI_MODELS[0]
    gemini.errors[model] = [(429, {})] * 4
    for _ in range(2):
        with pytest.raises(urllib.error.HTTPError):
            _gemini_call()
    assert len(gemini.models) == 4 and gemini.sleeps == [2.0, 5.0]  # the second call made one attempt
    assert _gemini_call() == ["Tere"]
    gemini.errors[model] = [(429, {})]
    assert _gemini_call() == ["Tere"]
    assert gemini.sleeps == [2.0, 5.0, 2.0]  # a success restores the retries


def _estonian_jobs(count):
    return [
        {"url": f"{job_radar.BASE}/arendaja-{1002000 + i}", "title": f"Arendaja {i}", "bullet_points": BULLETS[: 1 + i % 3]}
        for i in range(count)
    ]


def _tagging_translator(lines):
    return [f"EN {line}" for line in lines]


def test_new_ads_are_translated_in_batches_and_sliced_back_to_their_ads():
    calls = []

    def translator(lines):
        calls.append(lines)
        return _tagging_translator(lines)

    jobs = _estonian_jobs(12)
    out = refresh_snapshot.attach_english_translations(jobs, translator=translator)
    assert [sum(line.startswith("Arendaja ") for line in call) for call in calls] == [10, 2]
    for job, translated in zip(jobs, out, strict=True):
        assert translated["title_en"] == f"EN {job['title']}"
        assert translated["bullet_points_en"] == _tagging_translator(job["bullet_points"])


@pytest.mark.parametrize("failure", ["raises", "wrong_length", "not_a_list"])
def test_a_failed_batch_is_translated_one_ad_at_a_time(failure):
    calls = []

    def translator(lines):
        titles = [line for line in lines if line.startswith("Arendaja ")]
        calls.append(len(titles))
        if len(titles) > 1:
            if failure == "raises":
                raise RuntimeError("api down")
            return _tagging_translator(lines[:-1]) if failure == "wrong_length" else None
        if titles == ["Arendaja 3"]:
            raise RuntimeError("this ad always fails")
        if titles == ["Arendaja 4"]:
            return ["EN https://evil.example.com", *_tagging_translator(lines[1:])]
        return _tagging_translator(lines)

    out = refresh_snapshot.attach_english_translations(_estonian_jobs(12), translator=translator)
    assert calls == [10, *[1] * 10, 2, 1, 1]
    assert [job["title"] for job in out if "title_en" not in job] == ["Arendaja 3", "Arendaja 4"]


def test_one_invalid_ad_does_not_spoil_its_batch():
    def translator(lines):
        return ["EN https://evil.example.com" if line == "Arendaja 1" else f"EN {line}" for line in lines]

    out = refresh_snapshot.attach_english_translations(_estonian_jobs(3), translator=translator)
    assert ["title_en" in job for job in out] == [True, False, True]


def test_deepl_requests_are_split_at_its_text_limit(monkeypatch):
    sizes = []

    def fake_open(req, timeout):
        texts = json.loads(req.data)["text"]
        sizes.append(len(texts))
        return io.BytesIO(json.dumps({"translations": [{"text": f"EN {t}"} for t in texts]}).encode())

    monkeypatch.setattr(refresh_snapshot._TRANSLATION_OPENER, "open", fake_open)
    lines = [f"rida {i}" for i in range(120)]
    assert refresh_snapshot._translate_deepl(lines, "k:fx") == [f"EN {line}" for line in lines]
    assert sizes == [50, 50, 20]
