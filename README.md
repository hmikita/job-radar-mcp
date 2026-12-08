# job-radar-mcp

A read-only [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server that lets an AI agent search Estonian job ads on `cvkeskus.ee`, score them deterministically against a skill profile, and refuse off-host or malformed URLs before opening a socket.

- **Live demo (daily snapshot from cvkeskus.ee):** [Estonian (ET)](https://hmikita.github.io/job-radar-mcp/?lang=et) · [English (EN)](https://hmikita.github.io/job-radar-mcp/?lang=en)
- **Test with your own data:** paste your skills directly into the live matcher (shareable via `?skills=Python,SQL,AWS`) or test any job description locally in the **Custom Ad Sandbox** tab (100% client-side, nothing sent to a server).

## MCP Tools

| Tool | What it does |
|---|---|
| `search_jobs(category, keywords?, max_pages?, exclude_keywords?)` | Lists ads in any of the 23 cvkeskus.ee categories (`it`, `toitlustus`, `turism`, `muuk`, `klienditeenindus`, `logistika`, `tootmine`, `ehitus`, `finants`, `tervishoid`, `haridus`, … see `CATEGORIES` in `job_radar.py`), with optional URL-slug include and exclude filters |
| `job_details(url)` | Extracts title, company, dates, salary, remote flag, and cleaned duty/requirement bullets (from schema.org `JobPosting` JSON-LD + visible text) |
| `match_profile(url, profile_keywords)` | Deterministic 0–100 score with `hits` and `misses` (deduplicated case-insensitively) |
| `rank_jobs(category, profile_keywords, keywords?, max_pages?, top_n?, exclude_keywords?, remote_only?)` | Searches, scores every found ad, and returns `{matches, scanned, skipped}` (`top_n` default 5, max 25) |

`rank_jobs` fetches each uncached ad at most once per second. With `max_pages=2` that is up to ~50 ads (~1 minute); `max_pages` is capped at 6 (~150 ads, a few minutes). Pass `keywords` or `exclude_keywords` to narrow the search: both filter slugs before any ad is fetched. `remote_only` can only be applied after an ad is read, so it saves no requests. `scanned` counts every ad read; unreadable ads are reported in `skipped`.

Slug keywords of up to 3 characters match whole slug words (`ai` matches `ai-agent`, `mlai`, `aisaas`, `tehisaru`, but not `haigla` or `kaitse`); longer ones also match inside a word (`arendaja` matches `taisarendaja`). Slugs have no diacritics.

```text
rank_jobs(category="it", profile_keywords=["AI", "workflow", "architect", "integration"],
          exclude_keywords=["pank", "analyst"], remote_only=true, max_pages=6)
```

### Deterministic matching & heuristics
- **Exact technical tokens vs stems:** case-insensitive against title and bullets. Tokens with punctuation (`C#`, `.NET`, `Node.js`, `CI/CD`), short keywords (`<= 2` chars exact like `AI`, `C`; `3`-char keywords allow English plural `s` so `API` matches `APIs`), and collision-prone tech names (`Java`, `React`, `Scala`, `REST`, `Redis`, `Rust`, `Swift`) require word boundaries or Estonian case endings (`Java` never matches `JavaScript`, `C` never matches `C#`/`C++`/`CS`, `.NET` never matches `ASP.NET`). Longer words match as prefixes so Estonian inflections still hit (`automat` -> `automatiseerimine`).
- **Bilingual ET↔EN groups (fixed list, no LLM):** `AI` / `tehisaru` / `tehisintellekt`, `architect` / `arhitekt`, `automation` / `automatiseerimine`, `workflow` / `töövoog`, `developer` / `arendaja`, `integration` / `liidestus`, `database` / `andmebaas`, `security` / `turve` / `turvalisus` (also `küberturve`, `infoturve`), plus the hospitality, sales, logistics and office words used by the demo presets. Any listed keyword matches the whole group, in Python and in the web demo. Stems match at the start of a word, so `arhitekt` does not match inside the compound `tarkvaraarhitekt`.
- **Sparse ads:** `low_text` is true when fewer than 3 lines were parsed (often an image or PDF ad), so a low score there says little.
- **Remote detection:** `remote_possible` checks visible listing text (after stripping `<script>`, `<style>`, `<nav>`, `<footer>`, and the "other ads" block) for `kaugtöö`, `kodukontor`, or `remote`. It is a text heuristic — verify edge cases like *"kaugtöö ei ole võimalik"* in the original ad.

## Safety by design
- **Strict URL allowlist & SSRF defense:** `_assert_allowlisted()` parses every URL with `urllib.parse.urlsplit()`, requiring `https`, exact host `www.cvkeskus.ee`, no userinfo, no custom port, no control characters or backslashes, and no `..` path traversal. `LISTING_URL` uses `\A...\Z` and ASCII `[0-9]{7}` so trailing newlines or Unicode digits cannot bypass validation.
- **Redirect guard:** `_AllowlistRedirectHandler` caps redirects at 3 and refuses any off-host or `http` downgrade redirect before opening a connection.
- **Read-only contract:** GET only, `read_only_hint=True` on every tool, zero cookies, zero login, zero personal data transmitted.
- **Polite limits:** thread-safe 1 req/s rate limit (failed requests count too), 15-minute bounded cache (200 entries), 2 MB response cap.
- **Strict web demo CSP:** `docs/index.html` enforces `default-src 'self'; script-src 'self'; style-src 'self'; base-uri 'none'; form-action 'none'` with zero inline scripts or inline styles.

## Install

Requires Python 3.12+.

```bash
# Quick install straight from GitHub:
python3 -m venv .venv && .venv/bin/pip install "git+https://github.com/hmikita/job-radar-mcp.git"

# Or clone for development & tests:
git clone https://github.com/hmikita/job-radar-mcp.git
cd job-radar-mcp
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
```

### Claude Code
Opened in the repo root, Claude Code discovers `.mcp.json` automatically. To register globally:
```bash
claude mcp add --scope user job-radar -- "$PWD/.venv/bin/job-radar-mcp"
```

### Claude Desktop / Cursor
Add to `claude_desktop_config.json` (or `.cursor/mcp.json`) with the absolute path to your venv binary:
```json
{
  "mcpServers": {
    "job-radar": {
      "command": "/absolute/path/to/job-radar-mcp/.venv/bin/job-radar-mcp"
    }
  }
}
```
On Windows use `C:\\path\\to\\job-radar-mcp\\.venv\\Scripts\\job-radar-mcp.exe`.

Example prompt: *"Use job-radar to rank Estonian IT jobs (or `toitlustus` bartender jobs, `muuk` sales jobs, …) matching Python, API, Docker and CI/CD, and show the top 5."*

## Daily Demo Snapshot & Development

`refresh_snapshot.py` refreshes `docs/jobs_snapshot.json` daily via `.github/workflows/refresh-demo.yml` using `job_radar.py`'s own allowlist and 1 req/s rate limiter. It collects five sectors (`SECTORS` in `refresh_snapshot.py`), at most 110 ads:

| Sector | cvkeskus.ee categories | Max ads |
|---|---|---|
| `it` | `it` (AI, automation, developer and IT roles only) | 30 |
| `hospitality` | `toitlustus`, `turism` | 25 |
| `service_sales` | `klienditeenindus`, `muuk` | 20 |
| `logistics_industry` | `logistika`, `tootmine`, `ehitus` | 20 |
| `office_finance` | `assisteerimine`, `finants`, `turundus` | 15 |

IT reads the first 6 listing pages (up to 60 ad requests); every other category reads 3 pages, with categories interleaved and up to `2 × sector limit + 10` ad requests per sector. An ad repeated with the same `(company, title)` is shown only once. Each sector keeps at most 3 ads per company and leaves out sparse ads and Cyrillic (Russian) ads, which the ET/EN demo cannot translate. It strips recruiter emails/phones (including obfuscated `(at)` and spaced/hyphenated local numbers), writes atomically, and leaves the previous snapshot intact if fewer than 3 valid ads are fetched. Existing English translations for unchanged Estonian ads are cached automatically; if `DEEPL_API_KEY` or `GEMINI_API_KEY` is configured as a repository secret, newly fetched ads are also translated (ET→EN and EN→ET). Ads still missing a needed translation are left out of the snapshot; if that would empty a sector or a translation direction, the previous snapshot is kept and the run succeeds with a warning.

```bash
.venv/bin/pytest -q                  # 295 offline tests: Python, JS/Python parity, CSP
.venv/bin/python smoke_client.py     # live stdio MCP round-trip against cvkeskus.ee
.venv/bin/python refresh_snapshot.py # refresh docs/jobs_snapshot.json locally
```

## License and disclaimer

MIT licensed — see [LICENSE](LICENSE). This project is independent and not affiliated with `cvkeskus.ee`. The fixture saved under `tests/fixtures/` is third-party content kept solely for offline parser tests and is not covered by the MIT license. Check the site's terms of use before running automated queries.
