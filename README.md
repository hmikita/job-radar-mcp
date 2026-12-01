# job-radar-mcp

A read-only [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server that lets an AI agent search Estonian job ads on `cvkeskus.ee`, score them deterministically against a skill profile, and refuse off-host or malformed URLs before opening a socket.

- **Live demo (daily snapshot from cvkeskus.ee):** [Estonian (ET)](https://hmikita.github.io/job-radar-mcp/?lang=et) · [English (EN)](https://hmikita.github.io/job-radar-mcp/?lang=en)
- **Test with your own data:** paste your skills directly into the live matcher (shareable via `?skills=Python,SQL,AWS`) or test any job description locally in the **Custom Ad Sandbox** tab (100% client-side, nothing sent to a server).

## MCP Tools

| Tool | What it does |
|---|---|
| `search_jobs(category, keywords?, max_pages?)` | Lists ads in a category (`it`, `assisteerimine`, `muuk`, `logistika`), optional URL-slug keyword filter |
| `job_details(url)` | Extracts title, company, dates, salary, remote flag, and cleaned duty/requirement bullets (from schema.org `JobPosting` JSON-LD + visible text) |
| `match_profile(url, profile_keywords)` | Deterministic 0–100 score with `hits` and `misses` (deduplicated case-insensitively) |
| `rank_jobs(category, profile_keywords, keywords?, max_pages?, top_n?)` | Searches, scores every found ad, and returns `{matches, scanned, skipped}` (`top_n` default 5, max 25) |

`rank_jobs` fetches each uncached ad at most once per second. With `max_pages=2` that is up to ~50 ads (~1 minute); `max_pages` is capped at 4. Pass `keywords` to narrow the search early. Unreadable ads are reported in `skipped`.

### Deterministic matching & heuristics
- **Exact technical tokens vs stems:** case-insensitive against title and bullets. Tokens with punctuation (`C#`, `.NET`, `Node.js`, `CI/CD`), short keywords (`<= 2` chars exact like `AI`, `C`; `3`-char keywords allow English plural `s` so `API` matches `APIs`), and collision-prone tech names (`Java`, `React`, `Scala`, `REST`, `Redis`, `Rust`, `Swift`) require word boundaries or Estonian case endings (`Java` never matches `JavaScript`, `C` never matches `C#`/`C++`/`CS`, `.NET` never matches `ASP.NET`). Longer words match as prefixes so Estonian inflections still hit (`automat` -> `automatiseerimine`).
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

Example prompt: *"Use job-radar to rank Estonian IT jobs matching Python, API, Docker and CI/CD, and show the top 5."*

## Daily Demo Snapshot & Development

`refresh_snapshot.py` refreshes `docs/jobs_snapshot.json` daily via `.github/workflows/refresh-demo.yml` using `job_radar.py`'s own allowlist and 1 req/s rate limiter. It strips recruiter emails/phones (including obfuscated `(at)` and spaced/hyphenated local numbers), writes atomically, and leaves the previous snapshot intact if fewer than 3 valid ads are fetched. Existing English translations for unchanged Estonian ads are cached automatically; if `DEEPL_API_KEY` or `GEMINI_API_KEY` is configured as a repository secret, newly fetched Estonian ads are also translated to English (fail-safe if unset or unavailable).

```bash
.venv/bin/pytest -q                  # offline Python + JS/Python parity + CSP tests
.venv/bin/python smoke_client.py     # live stdio MCP round-trip against cvkeskus.ee
.venv/bin/python refresh_snapshot.py # refresh docs/jobs_snapshot.json locally
```

## License and disclaimer

MIT licensed — see [LICENSE](LICENSE). This project is independent and not affiliated with `cvkeskus.ee`. The fixture saved under `tests/fixtures/` is third-party content kept solely for offline parser tests and is not covered by the MIT license. Check the site's terms of use before running automated queries.
