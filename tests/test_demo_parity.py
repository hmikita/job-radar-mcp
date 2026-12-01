"""Verify the web demo's CSP hygiene, asset links, and 1:1 Python <-> JS logic parity."""

import json
import pathlib
import re
import shutil
import subprocess

import pytest

import job_radar

ROOT = pathlib.Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
NODE = shutil.which("node")


def _run_node(script: str) -> dict:
    assert NODE, "node is required for JS/Python parity checks"
    proc = subprocess.run(
        [NODE, "-"],  # the script goes through stdin: the case matrix is too big for argv
        input=script,
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def test_demo_html_enforces_strict_csp_and_has_no_inline_code():
    html = (DOCS / "index.html").read_text(encoding="utf-8")
    assert "script-src 'self'" in html
    assert "style-src 'self'" in html
    assert "unsafe-inline" not in html
    assert "<style" not in html.lower()
    assert not re.search(r"<script(?![^>]*\bsrc=)", html, flags=re.I)
    assert not re.search(r'\sstyle\s*=\s*["\']', html, flags=re.I)
    for asset in ("theme.js", "styles.css", "app.js", "jobs_snapshot.json"):
        assert (DOCS / asset).is_file(), f"missing docs/{asset}"


@pytest.mark.skipif(not NODE, reason="node not installed")
def test_js_files_pass_syntax_check():
    for name in ("theme.js", "app.js"):
        subprocess.run([NODE, "--check", str(DOCS / name)], check=True)


@pytest.mark.skipif(not NODE, reason="node not installed")
def test_js_and_python_scoring_and_allowlist_parity():
    cases_contains = [
        ("ehitame ai-agente ja mcp servereid", "AI"),
        ("kaitseressursside amet aitab", "AI"),
        ("c# ja .net teenused ning ci/cd torud", "C#"),
        ("c# ja .net teenused ning ci/cd torud", ".NET"),
        ("c# ja .net teenused ning ci/cd torud", "C"),
        ("asp.net core arendaja", ".NET"),
        ("protsesside automatiseerimine", "automat"),
        ("protsesside automatiseerimine", "Automation"),
        ("automated business workflows", "Automation"),
        ("automated business workflows", "automatiseerimine"),
        ("node.js ja typescript", "Node.js"),
        ("node.jsx komponent", "Node.js"),
        ("javascript ja typescript arendaja", "Java"),
        ("arendame javas ja javaga teenuseid", "Java"),
        ("reactive süsteemid", "React"),
        ("system reacts quickly to load", "React"),
        ("service rests on idle nodes", "REST"),
        ("ehitame reacti ja reactis komponente", "React"),
        ("highly scalable architecture", "Scala"),
        ("kogemus machine\nlearning\u00a0mudelitega", "machine learning"),
        ("build apis and production llms", "API"),
        ("build apis and production llms", "LLM"),
        ("computer science (cs) degree", "C"),
    ]
    # Every group keyword against every group's sample words, including near misses.
    texts = [
        "ai-agent", "tehisaru nõunik", "tehisintellekti kasutamine", "haigla aitab maintain",
        "architecture", "tarkvaraarhitekt", "arhitektuur", "architects",
        "workflows", "töövoog", "töövoogude disain", "töövood", "töökoht",
        "developers", "arendajat", "arendus",
        "integrations", "integratsioon", "liidestamise", "liidestus", "kasutajaliides",
        "databases", "andmebaaside", "andmeanalüüs", "automated", "automatiseerimine",
        "bartender", "baarmen", "baarmenina", "baariteenindaja", "bar", "raise the bar", "barrel",
        "cocktails", "coctails", "kokteilid", "kokteile", "kokk", "kokad", "head chef", "peakokk", "cooking",
        "waiter", "waitresses", "kelner", "kelnerid", "ettekandja", "teenindaja", "teenindajat", "server", "servers",
        "hospitality", "toitlustus", "toitlustuses", "hotellindus", "hotellis",
        "sales", "müük", "müügijuht", "müügi", "salesforce", "warehouse", "ladu", "laduja", "laotöö", "laotööline",
        "logistics", "logistika", "driver", "autojuht", "autojuhti", "kuller", "kullerid",
        "customer support", "customer service", "klienditugi", "klienditeenindus", "klienditeenindaja",
        "kitchen", "köök", "köögi", "menu", "menüü", "hygiene", "hügieen", "cashier", "kassa", "kassapidaja",
        "shift", "vahetus", "vahetustes", "consulting", "nõustamine", "forklift", "tõstuk", "tõstukijuht",
        "order picking", "komplekteerimine", "picking",
    ]
    group_keywords = [k for keywords, _ in job_radar._ALIAS_GROUPS for k in keywords]
    cases_contains += [(text, k.upper() if k == "ai" else k) for text in texts for k in group_keywords]
    cases_contains += [  # non-IT sectors, both directions, plus the "bar" near misses
        ("otsime baarmeni kesklinna baari", "bartender"),
        ("bartender wanted for our cocktail bar", "baarmen"),
        ("we raise the bar for the technical bar", "baarmen"),
        ("we raise the bar for the technical bar", "bar"),
        ("kokteilide valmistamine", "cocktails"),
        ("kelnerid ja ettekandjad", "waiter"),
        ("hotellindus ja toitlustus", "hospitality"),
        ("müügijuht otsib müügiesindajat", "sales"),
        ("laotöö, ladu ja logistika", "warehouse"),
        ("professional driver or kuller", "autojuht"),
        ("klienditugi ja klienditeenindus", "customer service"),
        ("ehitame mcp servereid", "server"),
    ]
    cases_urls = [
        "https://www.cvkeskus.ee/ai-arendaja-1066842",
        "https://www.cvkeskus.ee/ai-arendaja-1066842\n",
        "https://www.cvkeskus.ee/ai-arendaja-١٢٣٤٥٦٧",
        "http://www.cvkeskus.ee/ai-arendaja-1066842",
        "https://evil.example.com/x-1234567",
        "https://www.cvkeskus.ee.evil.com/ai-arendaja-1066842",
        "https://www.cvkeskus.ee@evil.com/ai-arendaja-1066842",
        "https://www.cvkeskus.ee:8443/ai-arendaja-1066842",
        "https://www.cvkeskus.ee/../etc/passwd-1066842",
        "https://www.cvkeskus.ee/ai-arendaja-1066842?redirect=https://evil.com",
        "https://www.cvkeskus.ee\\ai-arendaja-1066842",
    ]
    sample_job = {
        "url": "https://www.cvkeskus.ee/test-1066842",
        "title": "AI-AGENTIDE ARENDAJA JA IMPLEMENTEERIJA",
        "company": "Test OÜ",
        "posted": "2026-12-01",
        "valid_through": "2026-12-31",
        "employment_type": "FULL_TIME",
        "salary": None,
        "remote_possible": True,
        "bullet_points": ["Ehitame Pythonis ja C# keeles API-sid ning CI/CD torusid."],
    }
    profile = ["AI", "ai", "Python", "C#", "C", ".NET", "CI/CD", "Java"]

    bar_job = {
        "url": "https://www.cvkeskus.ee/baarmen-tallinnas-baar-ou-1000500",
        "title": "BAARMEN",
        "company": "Baar OÜ",
        "bullet_points": ["Valmistad kokteile ja oled külaliste teenindaja", "Töötad vahetustega, kassa ja ladu on sinu vastutus"],
    }
    sample_et = {
        "title": "Baarmen", "title_en": "Bartender", "bullet_points": ["Valmistad kokteile."],
        "bullet_points_en": ["You make cocktails."],
    }
    sample_en = {
        "title": "Senior ML Engineer", "title_et": "Vanem ML-insener", "bullet_points": ["Build ML services."],
        "bullet_points_et": ["Ehita ML-teenuseid."],
    }
    payload = json.dumps({"contains": cases_contains, "urls": cases_urls, "job": sample_job, "profile": profile, "et": sample_et, "en": sample_en, "bar": bar_job})
    js = _run_node(
        f"""
        const core = require('./docs/app.js');
        const input = {payload};
        const out = {{
          contains: input.contains.map(([h, k]) => core.containsKeyword(h, k)),
          urls: input.urls.map((u) => core.isAllowlistedUrl(u) && core.LISTING_URL.test(u)),
          score: core.scoreJob(input.job, input.profile),
          prettyTitle: core.formatDisplayTitle(input.job.title),
          splitSkills: core.splitSkillsInput('Python, SQL; Docker\\n - AWS\\n * Go\\npython'),
          halfEven: [12.5, 13.5, 50.5, 62.5].map(core.roundHalfEven),
          sandboxWhitespace: core.scoreText('Kogemus machine\\nlearning ja deep\\u00a0learning mudelitega', ['machine learning', 'deep learning']),
          presetAi: core.PRESETS.ai,
          highlights: [
            ['Tehisaru ja AI-agendid aitavad haiglat', 'AI'],
            ['Build AI agents', 'tehisaru'],
            ['Tarkvaraarhitekti roll', 'architect'],
            ['Süsteemi arhitekti roll', 'architect'],
            ['Solution Architects wanted', 'arhitekt'],
            ['Agentide Töövoogude disain', 'workflow'],
            ['Business workflows', 'töövoog'],
          ].map(([text, k]) => text.match(core.buildKeywordRegex(k, 'giu'))),
          sparseScore: core.scoreJob({{ title: 'Nõunik', bullet_points: [] }}, ['AI']),
          highlightAutomationEn: 'Automated business workflows'.match(core.buildKeywordRegex('Automation', 'giu')),
          highlightAutomationEt: 'Protsesside automatiseerimine ja agentide töö'.match(core.buildKeywordRegex('Automation', 'giu')),
          translatedEn: core.displayJob({{
            title: 'AI-arendaja',
            title_en: 'AI Developer',
            bullet_points: ['Ehitad AI-agente.'],
            bullet_points_en: ['Build AI agents.'],
          }}, 'en'),
          etViewOfEn: core.displayJob(input.en, 'et'),
          etViewOfEnOrig: core.displayJob(input.en, 'et', true),
          enViewOfEn: core.displayJob(input.en, 'en'),
          enViewOfEt: core.displayJob(input.et, 'en'),
          enViewOfEtOrig: core.displayJob(input.et, 'en', true),
          etViewOfEt: core.displayJob(input.et, 'et'),
          noTranslation: core.displayJob({{ title: 'X', bullet_points: ['y'] }}, 'et'),
          emptyTranslation: core.displayJob({{ title: 'X', title_et: ' ', bullet_points: ['y'], bullet_points_et: [] }}, 'et'),
          aliasGroups: core.ALIAS_GROUPS,
          presets: {{ et: Object.keys(core.PRESETS).map((k) => core.presetKeywords(k, 'et')), en: Object.keys(core.PRESETS).map((k) => core.presetKeywords(k, 'en')), keys: Object.keys(core.PRESETS) }},
          presetSector: core.PRESET_SECTOR,
          sectors: core.SECTORS,
          categories: core.CATEGORIES,
          inHospitality: core.presetsInSector('hospitality'),
          inAll: core.presetsInSector('all'),
          hintHospitality: core.betterPreset(input.bar, 0, 'hospitality', 'et'),
          hintInIt: core.betterPreset(input.bar, 0, 'it', 'et'),
          hintAll: core.betterPreset(input.bar, 0, 'all', 'en'),
          hintAlreadyGood: core.betterPreset(input.bar, 100, 'all', 'et'),
          hitsInTranslated: core.hitsInText('You make cocktails', ['cocktail', 'baarmen', 'kokteil']),
          translatedBarScore: [core.scoreJob(input.bar, core.presetKeywords('hospitality', 'et')), core.scoreJob(input.bar, core.presetKeywords('hospitality', 'en'))],
          translatedOrig: core.displayJob({{
            title: 'AI-arendaja',
            title_en: 'AI Developer',
            bullet_points: ['Ehitad AI-agente.'],
            bullet_points_en: ['Build AI agents.'],
          }}, 'en', true),
        }};
        console.log(JSON.stringify(out));
        """
    )

    py_contains = [job_radar._contains(h, k) for h, k in cases_contains]
    assert js["contains"] == py_contains

    py_urls = []
    for u in cases_urls:
        try:
            job_radar._assert_allowlisted(u, message="blocked")
            py_urls.append(bool(job_radar.LISTING_URL.fullmatch(u)))
        except job_radar.Blocked:
            py_urls.append(False)
    assert js["urls"] == py_urls

    py_score = job_radar._score(sample_job, profile)
    assert js["score"] == py_score
    assert js["prettyTitle"] == "AI-agentide arendaja ja implementeerija"
    assert js["splitSkills"] == ["Python", "SQL", "Docker", "AWS", "Go"]
    assert js["halfEven"] == [round(12.5), round(13.5), round(50.5), round(62.5)]
    assert js["sandboxWhitespace"]["score"] == 100
    assert js["sandboxWhitespace"]["hits"] == ["machine learning", "deep learning"]
    assert "LLM" in js["presetAi"] and "Automation" in js["presetAi"] and "automat" not in js["presetAi"]
    assert js["highlights"] == [
        ["Tehisaru", "AI"],
        ["AI"],
        None,  # inside a compound: stems match only at the start of a word
        ["arhitekti"],
        ["Architects"],
        ["Töövoogude"],
        ["workflows"],
    ]
    assert js["sparseScore"]["low_text"] is True
    assert js["highlightAutomationEn"] == ["Automated"]
    assert js["highlightAutomationEt"] == ["automatiseerimine"]
    assert js["translatedEn"]["title"] == "AI Developer"
    assert js["translatedEn"]["showingTranslated"] is True
    assert js["translatedOrig"]["title"] == "AI-arendaja"
    assert js["translatedOrig"]["showingTranslated"] is False

    # Every alias group is mirrored 1:1 between job_radar.py and docs/app.js.
    assert [[list(k), list(st)] for k, st in job_radar._ALIAS_GROUPS] == js["aliasGroups"]

    # displayJob: both directions, the original toggle, and no translation when none exists.
    assert (js["etViewOfEn"]["title"], js["etViewOfEn"]["bullet_points"]) == ("Vanem ML-insener", ["Ehita ML-teenuseid."])
    assert (js["etViewOfEn"]["hasTranslation"], js["etViewOfEn"]["showingTranslated"]) == (True, True)
    assert js["etViewOfEnOrig"]["title"] == "Senior ML Engineer"
    assert (js["etViewOfEnOrig"]["hasTranslation"], js["etViewOfEnOrig"]["showingTranslated"]) == (True, False)
    assert js["enViewOfEt"]["title"] == "Bartender" and js["enViewOfEt"]["showingTranslated"] is True
    assert js["enViewOfEtOrig"]["title"] == "Baarmen" and js["enViewOfEtOrig"]["hasTranslation"] is True
    for same_language in ("enViewOfEn", "etViewOfEt", "noTranslation", "emptyTranslation"):
        assert (js[same_language]["hasTranslation"], js[same_language]["showingTranslated"]) == (False, False)
    assert js["enViewOfEn"]["title"] == "Senior ML Engineer" and js["etViewOfEt"]["title"] == "Baarmen"

    # Presets, sectors and category tags.
    assert js["sectors"] == ["all", "it", "hospitality", "service_sales", "logistics_industry", "office_finance"]
    assert js["categories"] == list(job_radar.CATEGORIES)
    assert js["presetSector"] == {
        "ai": "it", "backend": "it", "devops": "it", "fullstack": "it",
        "hospitality": "hospitality", "kitchen": "hospitality", "sales": "service_sales", "logistics": "logistics_industry",
        "office": "office_finance",
    }
    by_key = dict(zip(js["presets"]["keys"], zip(js["presets"]["et"], js["presets"]["en"])))
    assert by_key["hospitality"][0] == ["baarmen", "kokteil", "teenindaja", "kassa", "vahetus"]
    assert by_key["kitchen"][0] == ["kokk", "köök", "menüü", "toitlustus", "hügieen"]
    assert by_key["sales"][0] == ["müük", "klienditeenindus", "CRM", "B2B", "nõustamine"]
    assert by_key["logistics"][0] == ["logistika", "ladu", "tõstuk", "autojuht", "komplekteerimine"]
    assert by_key["ai"][0] == by_key["ai"][1]  # IT presets are language-neutral
    assert js["inHospitality"] == ["hospitality", "kitchen"]
    assert js["inAll"] == js["presets"]["keys"]

    # The Estonian and the English hospitality preset both score the Estonian bar ad through the shared alias groups.
    bar_et = js["translatedBarScore"][0]
    assert bar_et == job_radar._score(bar_job, by_key["hospitality"][0])
    assert js["translatedBarScore"][1] == job_radar._score(bar_job, by_key["hospitality"][1])
    assert js["translatedBarScore"][1]["score"] == 100  # English preset hits the Estonian ad: bartender/cocktail/waiter/cashier/shift

    # betterPreset only recommends presets inside the active sector.
    assert js["hintHospitality"]["key"] == "hospitality"
    assert js["hintInIt"] is None  # nothing in the IT sector fits a bartender ad, so never "AI & Agents" here
    assert js["hintAll"]["key"] == "hospitality"
    assert js["hintAlreadyGood"] is None
    assert js["hitsInTranslated"] == ["cocktail", "kokteil"]  # "baarmen" came from the original-language text only


def test_committed_snapshot_spans_sectors_and_is_translated_both_ways():
    snapshot = json.loads((DOCS / "jobs_snapshot.json").read_text(encoding="utf-8"))
    jobs = snapshot["jobs"]
    sectors = {job["sector"] for job in jobs}
    assert {"it", "hospitality"} <= sectors and len(sectors) >= 4
    assert all(job["category"] in job_radar.CATEGORIES for job in jobs)
    import refresh_snapshot

    cov = refresh_snapshot.translation_coverage(jobs)
    assert cov["en"][0] == cov["en"][1] and cov["et"][0] == cov["et"][1]
    assert all(job.get("title_en") and job.get("bullet_points_en") for job in jobs if refresh_snapshot.needs_english_translation(job["title"], job["bullet_points"]))
    assert all(job.get("title_et") and job.get("bullet_points_et") for job in jobs if refresh_snapshot.needs_estonian_translation(job["title"], job["bullet_points"]))


@pytest.mark.skipif(not NODE, reason="node not installed")
def test_demo_files_reference_every_sector_preset_and_the_final_test_count():
    html = (DOCS / "index.html").read_text(encoding="utf-8")
    js = (DOCS / "app.js").read_text(encoding="utf-8")
    for sector in ("all", "it", "hospitality", "service_sales", "logistics_industry", "office_finance"):
        assert f'data-sector="{sector}"' in html
    for preset in ("ai", "backend", "devops", "fullstack", "hospitality", "kitchen", "sales", "logistics", "office"):
        assert f'data-preset="{preset}"' in html
    assert "IT-tööpakkumised" not in html and "Tech Roles" not in js
    assert "Find Your Best-Fit Estonian Roles in Seconds" in js
    assert "Leia sobivaimad Eesti tööpakkumised sekunditega" in js and "Leia sobivaimad Eesti tööpakkumised sekunditega" in html
    count = int(re.search(r"const TEST_COUNT = (\d+);", js).group(1))
    assert f"{count} / {count}" in html
    assert 'category: "it", profile_keywords' not in js  # the MCP JSON tab uses the selected job's real category


@pytest.mark.skipif(not NODE, reason="node not installed")
def test_every_sector_has_a_preset_and_office_aliases_are_mirrored():
    js = _run_node(
        """
        const core = require('./docs/app.js');
        console.log(JSON.stringify({
          sectors: core.SECTORS,
          bySector: Object.fromEntries(core.SECTORS.map((s) => [s, core.presetsInSector(s)])),
          presetSector: core.PRESET_SECTOR,
          presets: Object.keys(core.PRESETS),
          aliasGroups: core.ALIAS_GROUPS,
        }));
        """
    )
    for sector in js["sectors"]:
        if sector == "all":
            continue
        members = js["bySector"][sector]
        assert members, f"sector {sector} has no preset: its pill would crash to 0 jobs"
        assert all(js["presetSector"][p] == sector for p in members)
    assert set(js["presets"]) == set(js["presetSector"])
    html = (DOCS / "index.html").read_text(encoding="utf-8")
    for key in js["presets"]:
        assert f'data-preset="{key}"' in html, f"missing preset button {key}"

    py = {tuple(k): tuple(s) for k, s in job_radar._ALIAS_GROUPS}
    jsg = {tuple(k): tuple(s) for k, s in js["aliasGroups"]}
    for keywords in (
        ("accounting", "raamatupidamine", "raamatupidaja"),
        ("finance", "finants"),
        ("administration", "administreerimine", "assistent"),
        ("marketing", "turundus"),
    ):
        assert keywords in py and py[keywords] == jsg[keywords]
    assert job_radar._contains("tegeleb raamatupidamisega", "accounting")
    assert job_radar._contains("senior accountant, accounting team", "raamatupidamine")
