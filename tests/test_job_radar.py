"""Offline tests: parser on a saved real page + allowlist guards. Live MCP round-trip in smoke_client.py."""

import asyncio
import email.message
import io
import json
import pathlib
import re
import typing
import sys
import urllib.error
import urllib.request
import urllib.response

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import job_radar  # noqa: E402

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "listing_1066842.html"
URL = "https://www.cvkeskus.ee/ai-agentide-arendaja-ja-implementeerija-tallinnas-kindlustusest-kindlustusmaakler-ou-1066842"


def test_parse_listing_real_page():
    job = job_radar.parse_listing(FIXTURE.read_text(encoding="utf-8"), URL)
    assert job["title"] == "AI-AGENTIDE ARENDAJA JA IMPLEMENTEERIJA"
    assert job["company"] == "KindlustusEst Kindlustusmaakler OÜ"
    assert job["posted"] == "2026-11-26"
    assert job["valid_through"] == "2026-12-14"
    assert job["remote_possible"] is True
    assert any("MCP" in b for b in job["bullet_points"])


@pytest.mark.parametrize(
    "bad",
    [
        "https://evil.example.com/x-1234567",
        "http://www.cvkeskus.ee/ai-arendaja-1066842",
        "https://www.cvkeskus.ee.evil.com/ai-arendaja-1066842",
        "https://www.cvkeskus.ee@evil.com/ai-arendaja-1066842",
        "https://www.cvkeskus.ee:8443/ai-arendaja-1066842",
        "https://www.cvkeskus.ee/../etc/passwd-1066842",
        "https://www.cvkeskus.ee/%2e%2e/etc/passwd-1066842",
        "https://www.cvkeskus.ee/ai-arendaja-1066842?redirect=https://evil.com",
        "https://www.cvkeskus.ee/ai-arendaja-1066842\n",
        "https://www.cvkeskus.ee/ai-arendaja-١٢٣٤٥٦٧",
        "https://www.cvkeskus.ee\\ai-arendaja-1066842",
    ],
)
def test_job_details_rejects_non_allowlisted_urls(bad):
    with pytest.raises(job_radar.Blocked):
        job_radar.job_details(bad)


@pytest.mark.parametrize(
    "bad",
    [
        "https://example.com/",
        "https://www.cvkeskus.ee:8443/foo",
        "https://www.cvkeskus.ee@evil.com/foo",
        "https://www.cvkeskus.ee/foo\r\nX-Injected: 1",
        "https://www.cvkeskus.ee/%2e%2e/secret",
        "https://www.cvkeskus.ee\\foo",
    ],
)
def test_fetch_blocks_other_hosts(bad):
    with pytest.raises(job_radar.Blocked):
        job_radar._fetch(bad)


def test_tools_registered_read_only():
    tools = asyncio.run(job_radar.mcp.list_tools())
    names = {t.name for t in tools}
    assert names == {"search_jobs", "job_details", "match_profile", "rank_jobs"}
    assert all(t.annotations and t.annotations.read_only_hint for t in tools)


def test_short_keywords_need_whole_word():
    text = "kaitseressursside amet otsib inimest, kes aitab ai-agente ehitada"
    assert job_radar._contains(text, "AI")
    assert not job_radar._contains("kaitseressursside amet aitab", "AI")
    assert job_radar._contains("protsesside automatiseerimine", "automat")


def test_parse_listing_br_lines_without_li():
    page = (
        '<title>CV Keskus tööpakkumine Weekend Eesti OÜ AI TEHNILINE JUHT, 2026-11-18</title>'
        '<script type="application/ld+json">{"@type": "JobPosting", "title": "AI TEHNILINE JUHT", '
        '"datePosted": "2026-11-18T10:00:00+02:00", "description": "<p>SINU PEAMISED ÜLESANDED</p>'
        'ERP, e-poe ja andmebaaside omavaheline integreerimine.<br />AI-agentide väljatöötamine ja juurutamine.<br />"}</script>'
    )
    job = job_radar.parse_listing(page, "https://www.cvkeskus.ee/x-1065191")
    assert job["company"] == "Weekend Eesti OÜ"
    assert "AI-agentide väljatöötamine ja juurutamine." in job["bullet_points"]


@pytest.fixture
def offline(monkeypatch):
    """Fresh cache, no rate-limit sleep, and a failing socket layer so no test can reach the network."""

    def no_network(*args, **kwargs):
        raise AssertionError("test tried to open a real connection")

    monkeypatch.setattr("socket.create_connection", no_network)
    monkeypatch.setattr(job_radar, "_cache", {})
    monkeypatch.setattr(job_radar, "MIN_INTERVAL", 0.0)


def _fake_server(monkeypatch, routes):
    """Run the real opener and redirect handler against canned responses. Returns the list of requested URLs."""
    requested = []

    class FakeHTTPS(urllib.request.HTTPSHandler):
        def https_open(self, req):
            requested.append(req.full_url)
            code, location, body = routes[req.full_url]
            headers = email.message.Message()
            if location:
                headers["Location"] = location
            resp = urllib.response.addinfourl(io.BytesIO(body), headers, req.full_url, code)
            resp.msg = "fake"
            return resp

    class FakeHTTP(urllib.request.HTTPHandler):
        def http_open(self, req):
            raise AssertionError(f"plain http request sent: {req.full_url}")

    opener = urllib.request.build_opener(job_radar._AllowlistRedirectHandler, FakeHTTPS, FakeHTTP)
    monkeypatch.setattr(job_radar, "_opener", opener)
    return requested


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
@pytest.mark.parametrize(
    "target",
    [
        "https://evil.example.com/steal",
        "http://www.cvkeskus.ee/downgrade",
        "https://www.cvkeskus.ee.evil.com/x",
        "https://www.cvkeskus.ee@evil.com/x",
        "//169.254.169.254/latest/meta-data",
    ],
)
def test_redirect_off_host_is_blocked_before_it_is_followed(offline, monkeypatch, code, target):
    start = job_radar.BASE + "/start"
    requested = _fake_server(monkeypatch, {start: (code, target, b"")})
    with pytest.raises(job_radar.Blocked, match="redirect"):
        job_radar._fetch(start)
    assert requested == [start]
    assert job_radar._cache == {}


def test_redirect_on_host_is_followed(offline, monkeypatch):
    start, end = job_radar.BASE + "/start", job_radar.BASE + "/end"
    requested = _fake_server(monkeypatch, {start: (302, "/end", b""), end: (200, None, b"ok")})
    assert job_radar._fetch(start) == "ok"
    assert requested == [start, end]


def test_production_opener_uses_allowlist_redirect_handler():
    redirectors = [h for h in job_radar._opener.handlers if isinstance(h, urllib.request.HTTPRedirectHandler)]
    assert [type(h) for h in redirectors] == [job_radar._AllowlistRedirectHandler]


def test_failed_request_counts_against_rate_limit(offline, monkeypatch):
    url = job_radar.BASE + "/gone"
    _fake_server(monkeypatch, {url: (404, None, b"")})
    monkeypatch.setattr(job_radar, "_last_request", 0.0)
    with pytest.raises(urllib.error.HTTPError):
        job_radar._fetch(url)
    assert job_radar._last_request > 0


def test_cache_is_bounded(offline, monkeypatch):
    monkeypatch.setattr(job_radar, "CACHE_MAX_ENTRIES", 2)
    urls = [f"{job_radar.BASE}/p{i}" for i in range(3)]
    _fake_server(monkeypatch, {u: (200, None, b"x") for u in urls})
    for u in urls:
        job_radar._fetch(u)
    assert list(job_radar._cache) == urls[1:]


@pytest.mark.parametrize("keyword", ["C#", ".NET", "Node.js", "CI/CD", "C++"])
@pytest.mark.parametrize("template", ["{}", "oskused: {}, sql", "kogemus ({}).", "{} arendaja"])
def test_technical_tokens_match(keyword, template):
    assert job_radar._contains(template.format(keyword).lower(), keyword)


@pytest.mark.parametrize(
    ("text", "keyword"),
    [
        ("abc# arendaja", "C#"),
        ("c#x", "C#"),
        ("veeb .network", ".NET"),
        ("node.jsx", "Node.js"),
        ("mynode.js", "Node.js"),
        ("nodexjs", "Node.js"),
        ("ci/cdn", "CI/CD"),
        ("c# arendaja", "C"),
        ("c++ arendaja", "C"),
        ("mis tahes tekst", "  "),
    ],
)
def test_technical_tokens_do_not_overmatch(text, keyword):
    assert not job_radar._contains(text, keyword)


def test_long_words_and_phrases_still_match_inflections():
    assert job_radar._contains("ehitame ai-agente", "AI-agent")
    assert job_radar._contains("masinõppe mudelite arendus", "masinõppe mudel")


@pytest.mark.parametrize("text", ["Kaugtöö võimalus", "KAUGTÖÖD saab teha", "Töö kodukontoris", "Fully Remote role"])
def test_remote_detected_in_visible_text(text):
    assert job_radar.parse_listing(f"<p>{text}</p>", URL)["remote_possible"] is True


@pytest.mark.parametrize(
    "page",
    [
        "<p>Töö kontoris Tallinnas</p>",
        '<script>var remote = true; // kaugtöö</script><p>Kontoritöö</p>',
        "<style>.remote { color: red }</style><p>Kontoritöö</p>",
        '<div class="remote-flag" data-x="kaugtöö">Kontoritöö</div>',
        "<p>nonremote</p>",
    ],
)
def test_remote_not_detected_from_markup_or_code(page):
    assert job_radar.parse_listing(page, "https://www.cvkeskus.ee/arendaja-1000001")["remote_possible"] is False


def _ad_page(title, bullet):
    return (
        f'<script type="application/ld+json">{{"@type": "JobPosting", "title": "{title}", '
        f'"description": "<ul><li>{bullet}</li></ul>"}}</script>'
    ).encode()


def _ranking_site(monkeypatch):
    slugs = ["noor-arendaja-1000001", "csharp-arendaja-1000002", "taisarendaja-1000003", "kadunud-arendaja-1000004"]
    listing = "".join(f'<a href="/{s}">x</a>' for s in slugs).encode()
    category = f"{job_radar.BASE}/{job_radar.CATEGORIES['it']}"
    urls = [f"{job_radar.BASE}/{s}" for s in slugs]
    routes = {
        f"{category}?start=0": (200, None, listing),
        f"{category}?start=25": (200, None, b""),
        urls[0]: (200, None, _ad_page("NOOR ARENDAJA", "Kirjutad dokumentatsiooni iga päev")),
        urls[1]: (200, None, _ad_page("ARENDAJA", "Arendad teenuseid keeles C# iga päev")),
        urls[2]: (200, None, _ad_page("ARENDAJA", "C# ja .NET teenused ning CI/CD torud")),
        urls[3]: (404, None, b""),
    }
    return urls, _fake_server(monkeypatch, routes)


def test_rank_jobs_sorts_limits_skips_and_uses_cache(offline, monkeypatch):
    urls, requested = _ranking_site(monkeypatch)
    result = job_radar.rank_jobs("it", ["C#", ".NET", "CI/CD"], top_n=2)
    assert [(m["url"], m["score"]) for m in result["matches"]] == [(urls[2], 100), (urls[1], 33)]
    assert result["scanned"] == 3
    assert result["skipped"] == [urls[3]]
    first_run = len(requested)
    assert job_radar.rank_jobs("it", ["C#", ".NET", "CI/CD"], top_n=2) == result
    assert requested[first_run:] == [urls[3]]  # only the failed ad is fetched again


def test_rank_jobs_keyword_prefilter(offline, monkeypatch):
    urls, requested = _ranking_site(monkeypatch)
    result = job_radar.rank_jobs("it", ["C#"], keywords=["csharp"])
    assert [m["url"] for m in result["matches"]] == [urls[1]]
    assert [u for u in requested if u in urls] == [urls[1]]


def test_rank_jobs_caps_pages(monkeypatch):
    seen = []
    monkeypatch.setattr(job_radar, "search_jobs", lambda c, k, p, e=None: seen.append(p) or [])
    job_radar.rank_jobs("it", ["x"], max_pages=99)
    assert seen == [6]


@pytest.mark.parametrize("profile", [[], ["  "]])
def test_rank_jobs_needs_profile_keywords(offline, profile):
    with pytest.raises(job_radar.ToolError):
        job_radar.rank_jobs("it", profile)


def test_rank_jobs_through_mcp(offline, monkeypatch):
    from mcp import Client

    _ranking_site(monkeypatch)

    async def call():
        async with Client(job_radar.mcp) as client:
            return await client.call_tool("rank_jobs", {"category": "it", "profile_keywords": ["C#"], "top_n": 1})

    res = asyncio.run(call())
    assert not res.is_error
    assert res.structured_content["matches"][0]["score"] == 100


def test_related_ads_block_does_not_leak_remote_or_salary():
    page = (
        "<p>Kontoritöö Tallinnas</p><h3>Teistele pakkusid huvi veel ka need tööpakkumised:</h3>"
        "<div>Tallinn / Kaugtöö, Kodukontor, 2000 - 3000 €</div>"
    )
    job = job_radar.parse_listing(page, "https://www.cvkeskus.ee/arendaja-1000001")
    assert job["remote_possible"] is False
    assert job["salary"] is None


def test_clean_fixes_inline_tag_punctuation_without_breaking_dotnet():
    raw = "Oskad <strong>.NET</strong> , C# ja <em>Pythonit</em> ."
    assert job_radar._clean(raw) == "Oskad .NET, C# ja Pythonit."


def test_nav_and_footer_do_not_trigger_remote_false_positive():
    page = "<nav><a>Kaugtöö</a></nav><main><p>Kontoritöö Tallinnas</p></main><footer>Remote jobs</footer>"
    assert job_radar.parse_listing(page, "https://www.cvkeskus.ee/arendaja-1000001")["remote_possible"] is False


def test_parse_listing_strips_boilerplate_headings_and_reads_jsonld_company_and_salary():
    page = (
        '<script type="application/ld+json">{"@type": "JobPosting", "title": "Backend Developer", '
        '"hiringOrganization": {"@type": "Organization", "name": "Acme OÜ"}, '
        '"baseSalary": {"currency": "EUR", "value": {"minValue": 4000, "maxValue": 5500}}, '
        '"description": "<p>Töö kirjeldus</p><p>SINU PEAMISED ÜLESANDED</p>'
        '<p>Ehitad Pythoni ja SQL teenuseid tootmiskeskkonnas.</p>"}</script>'
    )
    job = job_radar.parse_listing(page, "https://www.cvkeskus.ee/backend-1000001")
    assert job["company"] == "Acme OÜ"
    assert job["salary"] == "4000 - 5500 €"
    assert job["bullet_points"] == ["Ehitad Pythoni ja SQL teenuseid tootmiskeskkonnas."]


def test_score_deduplicates_keywords_and_match_profile_rejects_empty(offline):
    job = job_radar.parse_listing(FIXTURE.read_text(encoding="utf-8"), URL)
    m = job_radar._score(job, ["AI", "ai", "  ", "MCP"])
    assert m["hits"] == ["AI", "MCP"]
    assert m["score"] == 100
    with pytest.raises(job_radar.ToolError):
        job_radar.match_profile(URL, [" ", ""])


def test_parse_listing_handles_null_jsonld_fields():
    page = (
        '<script type="application/ld+json">'
        '{"@type": "JobPosting", "title": null, "description": null, '
        '"datePosted": null, "validThrough": null, "employmentType": null}'
        "</script>"
    )
    job = job_radar.parse_listing(page, "https://www.cvkeskus.ee/null-1000001")
    assert job["title"] == ""
    assert job["posted"] == ""
    assert job["valid_through"] == ""
    assert job["employment_type"] == ""
    assert job["bullet_points"] == []


@pytest.mark.parametrize(
    ("text", "keyword", "expected"),
    [
        ("arendame javascript ja typescript rakendusi", "Java", False),
        ("arendame javas ja kotlini teenuseid", "Java", True),
        ("kogemus javaga tootmises", "Java", True),
        ("reactive programming ja rxjs", "React", False),
        ("system reacts quickly to load spikes", "React", False),
        ("kogemus reacti ja typescriptiga", "React", True),
        ("reactis ehitatud kasutajaliides", "React", True),
        ("highly scalable cloud architecture", "Scala", False),
        ("ehitame scalas andmetorusid", "Scala", True),
        ("restore backups and restructure pipelines", "REST", False),
        ("service rests during off-peak hours", "REST", False),
        ("ehitame rest api teenuseid", "REST", True),
        ("redistribute load across nodes", "Redis", False),
        ("vahemälu redises", "Redis", True),
        ("kogemus machine\nlearning ja\u00a0deep\u00a0learning mudelitega", "machine learning", True),
    ],
)
def test_exact_tech_and_whitespace_matching(text, keyword, expected):
    assert job_radar._contains(text, keyword) is expected


def _listing_site(monkeypatch, pages):
    """Serve one IT listing page with the given {slug: ad page bytes}. Returns the requested URLs."""
    category = f"{job_radar.BASE}/{job_radar.CATEGORIES['it']}"
    listing = "".join(f'<a href="/{s}">x</a>' for s in pages).encode()
    routes = {f"{category}?start=0": (200, None, listing), f"{category}?start=25": (200, None, b"")}
    routes |= {f"{job_radar.BASE}/{s}": (200, None, body) for s, body in pages.items()}
    return _fake_server(monkeypatch, routes)


AI_SLUGS = [
    "ai-agent-arendaja-firma-1000001",
    "senior-mlai-engineer-firma-1000002",
    "tehisaru-nounik-amet-1000003",
    "aisaas-juht-telia-1000004",
    "tehisintellekti-spetsialist-firma-1000005",
    "focus-on-ai-manager-firma-1000006",
]
NOT_AI_SLUGS = [
    "analuutik-kaitseressursside-amet-1000011",
    "digijuht-tallinna-haigla-1000012",
    "juhendaja-vaike-paike-huvikool-1000013",
    "ulema-asetaitja-amet-1000014",
    "retail-email-spetsialist-firma-1000015",
]


def test_search_jobs_short_keyword_matches_whole_slug_words_only(offline, monkeypatch):
    _listing_site(monkeypatch, dict.fromkeys([*NOT_AI_SLUGS, *AI_SLUGS], b""))
    assert [a["slug"] for a in job_radar.search_jobs("it", ["AI"])] == AI_SLUGS


@pytest.mark.parametrize(
    ("slug", "keyword", "expected"),
    [
        ("taisarendaja-firma-1000001", "arendaja", True),
        ("full-stack-vanemarendajatehniline-omanik-1000001", "full-stack", True),
        ("full-stack-developer-1000001", "full stack", True),
        ("stack-of-full-developer-1000001", "full-stack", False),
        ("ai-agentide-arendaja-1000001", "ai-agent", True),
        ("haigla-agent-1000001", "ai-agent", False),
        ("apinukk-firma-1000001", "api", False),
        ("arendaja-firma-1000001", "1000001", False),
        ("arendaja-firma-1000001", "-", False),
    ],
)
def test_slug_matching_tokens_and_phrases(slug, keyword, expected):
    assert job_radar._slug_matches(slug, keyword) is expected


def test_exclude_keywords_filter_slugs_before_any_ad_is_fetched(offline, monkeypatch):
    keep, bank, haigla = "python-arendaja-firma-1000001", "python-arendaja-coop-pank-1000002", "arendaja-haigla-1000003"
    requested = _listing_site(monkeypatch, {s: _ad_page("ARENDAJA", "Arendad Pythoni teenuseid") for s in (keep, bank, haigla)})
    assert [a["slug"] for a in job_radar.search_jobs("it", exclude_keywords=["pank", "haigla", " "])] == [keep]
    # "ai" is a whole-word rule for exclusion too, so it must not drop "haigla".
    assert len(job_radar.search_jobs("it", exclude_keywords=["ai"])) == 3
    result = job_radar.rank_jobs("it", ["Python"], exclude_keywords=["pank", "haigla"])
    assert [m["url"] for m in result["matches"]] == [f"{job_radar.BASE}/{keep}"]
    assert result["scanned"] == 1
    assert f"{job_radar.BASE}/{bank}" not in requested
    assert f"{job_radar.BASE}/{haigla}" not in requested


def test_rank_jobs_remote_only(offline, monkeypatch):
    _listing_site(
        monkeypatch,
        {
            "arendaja-kontor-1000001": _ad_page("ARENDAJA", "Arendad Pythoni teenuseid kontoris"),
            "arendaja-kaug-1000002": _ad_page("ARENDAJA", "Arendad Pythoni teenuseid") + "<p>Kaugtöö võimalus</p>".encode(),
        },
    )
    assert len(job_radar.rank_jobs("it", ["Python"])["matches"]) == 2
    result = job_radar.rank_jobs("it", ["Python"], remote_only=True)
    assert [m["url"] for m in result["matches"]] == [f"{job_radar.BASE}/arendaja-kaug-1000002"]
    assert result["scanned"] == 2
    assert result["skipped"] == []


@pytest.mark.parametrize(("count", "low"), [(0, True), (2, True), (3, False)])
def test_low_text_flags_sparse_ads(count, low):
    items = "".join(f"<li>Arendad Pythoni teenuseid {i}</li>" for i in range(count))
    description = f'<img src="kuulutus.png">{"<ul>" + items + "</ul>" if items else ""}'
    posting = json.dumps({"@type": "JobPosting", "title": "Nõunik", "description": description})
    job = job_radar.parse_listing(f'<script type="application/ld+json">{posting}</script>', URL)
    assert job["low_text"] is low
    assert job_radar._score(job, ["Python"])["low_text"] is low


@pytest.mark.parametrize(
    ("text", "keyword", "expected"),
    [
        ("tehisaru nõunik", "AI", True),
        ("tehisintellekti rakendamine", "AI", True),
        ("build ai agents", "tehisaru", True),
        ("build ai agents", "tehisintellekt", True),
        ("haigla aitab maintain email", "AI", False),
        ("haigla aitab", "tehisaru", False),
        ("kogenud tarkvaraarhitekt ja arhitektuur", "arhitekt", True),
        ("senior solution architect", "arhitekt", True),
        ("lahenduste arhitekti roll", "Architect", True),
        ("agentide töövoogude loomine", "workflow", True),
        ("uued töövood", "Workflow", True),
        ("business workflows", "töövoog", True),
        ("business workflows", "töövood", True),
        ("töökoht tallinnas", "workflow", False),
        ("otsime arendajat", "developer", True),
        ("backend developer", "arendaja", True),
        ("arendusjuht", "developer", False),
        ("süsteemide liidestamine", "integration", True),
        ("liidestuste haldus", "integrat", True),
        ("api integrations", "liidestus", True),
        ("mugav kasutajaliides", "integration", False),
        ("andmebaaside haldus", "database", True),
        ("database tuning", "andmebaas", True),
        ("andmeanalüüs", "database", False),
        ("protsesside automatiseerimine", "Automated", True),
    ],
)
def test_bilingual_skill_groups(text, keyword, expected):
    assert job_radar._contains(text, keyword) is expected


# --- v0.5.0: all 23 cvkeskus.ee categories and non-IT bilingual aliases ---------------------------------------

EXPECTED_CATEGORIES = {
    "it": "infotehnoloogia", "assisteerimine": "assisteerimise-administreerimise", "muuk": "muugi",
    "logistika": "transpordi-logistika", "toitlustus": "toitlustuse", "turism": "turismi-hotellinduse",
    "klienditeenindus": "klienditeeninduse", "ehitus": "ehituse-kinnisvara", "tootmine": "toostuse-tootmise",
    "mehaanika": "mehaanika-tehnika", "elektroonika": "elektroonika-telekommunikatsiooni",
    "energeetika": "energeetika-loodusvarade", "finants": "finants-raamatupidamise", "pangandus": "panganduse",
    "turundus": "turunduse-reklaami-avalike-suhete", "meedia": "meedia-loomemajanduse-tolkimise",
    "personal": "koolituse-personalitoo", "haridus": "hariduse-teaduse", "tervishoid": "tervishoiu-sotsiaaltoo",
    "oigus": "oigusala", "turva": "korrakaitse-turva", "kultuur": "kultuuri-meelelahutuse",
    "pollumajandus": "pollumajanduse-metsanduse",
}


def test_all_23_categories_have_valid_slugs():
    assert len(job_radar.CATEGORIES) == 23
    assert job_radar.CATEGORIES == {k: f"toopakkumised-{v}-valdkonnas" for k, v in EXPECTED_CATEGORIES.items()}
    assert set(typing.get_args(job_radar.Category)) == set(job_radar.CATEGORIES)
    for slug in job_radar.CATEGORIES.values():
        job_radar._assert_allowlisted(f"{job_radar.BASE}/{slug}?start=0", message="blocked")
        assert re.fullmatch(r"toopakkumised-[a-z-]+-valdkonnas", slug)


def test_tools_accept_every_category_and_reject_unknown_ones():
    for tool in (job_radar.search_jobs, job_radar.rank_jobs):
        hints = typing.get_type_hints(tool)
        assert hints["category"] is job_radar.Category
    with pytest.raises(KeyError):
        job_radar.search_jobs("bogus")


def test_search_jobs_reads_a_non_it_category(offline, monkeypatch):
    base = f"{job_radar.BASE}/{job_radar.CATEGORIES['toitlustus']}"
    listing = b'<a href="/baarmen-tallinnas-baar-ou-1000001">x</a><a href="/kokk-pood-1000002">x</a>'
    requested = _fake_server(monkeypatch, {f"{base}?start=0": (200, None, listing), f"{base}?start=25": (200, None, b"")})
    found = job_radar.search_jobs("toitlustus", ["baarmen"])
    assert [ad["slug"] for ad in found] == ["baarmen-tallinnas-baar-ou-1000001"]
    assert requested[0] == f"{base}?start=0"


@pytest.mark.parametrize(
    ("text", "keyword"),
    [
        ("otsime kogemusega baarmeni", "bartender"),
        ("bartender with cocktail skills", "barman"),
        ("baaridaam või baariteenindaja", "baarmen"),
        ("Experienced bartender wanted", "baariteenindaja"),
        ("valmistad kokteile ja kokteilid on sinu kirg", "coctails"),
        ("classic cocktails and mixology", "kokteil"),
        ("kokteil valmistamine", "cocktails"),
        ("head chef needed", "kokk"),
        ("peakokk otsib abilist", "chef"),
        ("line cook", "peakokk"),
        ("waiter or waitress", "kelner"),
        ("kelner ja ettekandja", "waiter"),
        ("teenindaja restoranis", "waitress"),
        ("hotellindus ja toitlustus", "hospitality"),
        ("hospitality and catering", "toitlustus"),
        ("müügijuht otsitakse", "sales"),
        ("sales manager", "müük"),
        ("laotöö ja ladu", "warehouse"),
        ("warehouse operator", "laotöö"),
        ("logistika koordinaator", "logistics"),
        ("autojuht kategooria C", "driver"),
        ("professional driver", "autojuht"),
        ("kuller Tallinnas", "driver"),
        ("klienditeenindus ja klienditugi", "customer support"),
        ("customer support agent", "klienditeenindus"),
        ("customer service agent", "klienditeenindus"),
        ("kassa ja vahetus", "cashier"),
        ("evening shift cashier", "kassa"),
        ("köögi hügieen ja menüü", "kitchen"),
        ("order picking and forklift", "komplekteerimine"),
        ("tõstukijuht", "forklift"),
    ],
)
def test_non_it_bilingual_aliases_match_across_languages(text, keyword):
    assert job_radar._contains(text.lower(), keyword)


@pytest.mark.parametrize(
    ("text", "keyword"),
    [
        ("we raise the bar for the whole technical bar", "baarmen"),
        ("raise the bar", "bartender"),
        ("raise the bar", "barman"),
        ("raise the technical bar", "baariteenindaja"),
        ("barrel", "bar"),
        ("barmen", "bar"),
    ],
)
def test_bar_is_not_aliased_to_bartender(text, keyword):
    assert not job_radar._contains(text, keyword)
    assert "bar" not in job_radar._STEM_ALIASES  # "bar" stays a standalone 3-char word


def test_every_alias_keyword_matches_itself():
    """A keyword must always find its own text, whatever stems its group lists (catches a keyword missing from its stems)."""
    for keywords, stems in job_radar._ALIAS_GROUPS:
        for keyword in keywords:
            assert job_radar._contains(f"x {keyword} y", keyword), keyword
        for stem in stems:
            assert job_radar._contains(f"x {stem} y", keywords[0]), (stem, keywords[0])


def test_server_keyword_keeps_matching_it_text_after_alias_groups_grew():
    assert job_radar._contains("ehitame mcp servereid", "server")
    assert not job_radar._contains("kelner", "server")


def test_bar_keyword_is_still_a_plain_three_letter_word():
    assert job_radar._contains("a cocktail bar in tallinn", "bar")
    assert job_radar._contains("raise the bar", "bar")  # category scoping, not aliasing, separates IT from hospitality


def test_version_is_0_5_0():
    assert job_radar.__version__ == "0.5.0"
    assert 'version = "0.5.0"' in (pathlib.Path(job_radar.__file__).parent / "pyproject.toml").read_text(encoding="utf-8")
