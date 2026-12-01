# job-radar-mcp

A small, read-only MCP server that lets an AI agent search Estonian job ads on cvkeskus.ee and score them against a profile.

**Interactive demo (daily snapshot of live ads):** https://hmikita.github.io/job-radar-mcp/

## Tools
| Tool | What it does |
|---|---|
| `search_jobs(category, keywords?, max_pages?)` | Lists ads in a category (`it`, `assisteerimine`, `muuk`, `logistika`), optional keyword filter |
| `job_details(url)` | Title, company, dates, salary, remote option, duty and requirement bullets (from the page's schema.org JobPosting data) |
| `match_profile(url, profile_keywords)` | Score 0–100 with hits and misses |
| `rank_jobs(category, profile_keywords, keywords?, max_pages?, top_n?)` | Searches, scores every found ad and returns the best `top_n` (default 5, max 25) as `{matches, scanned, skipped}` |

`rank_jobs` reads each found ad, at most one request per second. With the default `max_pages=2` that is up to about 50 ads, so around a minute or more; `max_pages` is capped at 4. Use `keywords` to narrow the search. Ads that cannot be read are listed in `skipped`.

**Matching:** case-insensitive, against the ad title and bullet points. Keywords with punctuation (`C#`, `.NET`, `Node.js`, `CI/CD`) and keywords of up to 3 characters must stand alone (so `.NET` does not match inside `ASP.NET`). Longer words and phrases match as a prefix, so `automat` finds `automatiseerimine`.

**Remote detection:** `remote_possible` is a text heuristic. It is true when the ad's visible page text (the "other ads" block is cut off) contains `kaugtöö`, `kodukontor` or `remote`, or the URL contains `kodukontor`. It does not understand context ("remote support", "kaugtöö ei ole võimalik" also count), so check the ad itself.

## Safety by design
- **Host allowlist:** only `https://www.cvkeskus.ee` is fetched, and ad URLs from the agent must match a strict pattern. A redirect off the host (including a downgrade to `http`) is refused before any request is sent to its target.
- **Read-only:** GET only, no cookies, no login, no personal data sent. Tools carry `read_only_hint`.
- **Polite:** max 1 request/second, 15-minute in-memory cache (200 pages), 2 MB response cap.
- Guard failures come back to the agent as clean tool errors, not crashes.

## Install
Requires Python 3.12 or newer.
```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
```

## Claude Code
Opened in this folder, Claude Code finds the server through `.mcp.json` and asks you to approve it. That file uses the Linux/macOS path `.venv/bin/python`.

To use it from any folder, run this in the repository root:
```bash
claude mcp add --scope user job-radar -- "$PWD/.venv/bin/job-radar-mcp"
```
Check it with `claude mcp list`, or `/mcp` inside a session.

## Claude Desktop
Open Settings → Developer → Edit Config, add the server to `claude_desktop_config.json`, then restart Claude Desktop. Use an absolute path:
```json
{
  "mcpServers": {
    "job-radar": {
      "command": "/absolute/path/to/job-radar-mcp/.venv/bin/job-radar-mcp"
    }
  }
}
```
On Windows the command is `C:\\path\\to\\job-radar-mcp\\.venv\\Scripts\\job-radar-mcp.exe`.

Example prompt: *"Rank IT jobs on job-radar for Python, C# and CI/CD, and show the top 5."*

## Web demo data
The demo reads `docs/jobs_snapshot.json`. `refresh_snapshot.py` builds it through `job_radar`, with the same allowlist and rate limit: up to 8 active AI, developer and IT ads from the `it` category, at most 2 per company, with lines containing e-mail addresses or phone numbers removed. On a network error, or with fewer than 3 usable ads, it exits non-zero and keeps the old file.

`.github/workflows/refresh-demo.yml` runs it daily at 06:15 UTC (or by hand), commits a changed snapshot to `main` and requests a GitHub Pages build.
```bash
.venv/bin/python refresh_snapshot.py                 # live: rewrites docs/jobs_snapshot.json
.venv/bin/python -m http.server -d docs 8000         # preview at http://localhost:8000/
```

## Development
```bash
.venv/bin/pytest -q                  # offline tests (saved real page + simulated HTTP)
.venv/bin/python smoke_client.py     # live: starts the server over stdio and calls it like an agent
```
CI runs the offline tests on Python 3.12.

## License and disclaimer
The code is MIT licensed, see [LICENSE](LICENSE). This project is not affiliated with cvkeskus.ee. The page saved under `tests/fixtures/` (kept for parser tests) and the ad text in `docs/` (shown in the web demo) are third-party content and are not covered by the MIT license. Check the site's terms of use before using this tool.
