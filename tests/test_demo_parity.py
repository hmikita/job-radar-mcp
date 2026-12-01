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
        [NODE, "-e", script],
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
    ]
    group_keywords = [k for keywords, _ in job_radar._ALIAS_GROUPS for k in keywords]
    cases_contains += [(text, k.upper() if k == "ai" else k) for text in texts for k in group_keywords]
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

    payload = json.dumps({"contains": cases_contains, "urls": cases_urls, "job": sample_job, "profile": profile})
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
