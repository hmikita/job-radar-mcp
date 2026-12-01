"""Live smoke test: start job_radar.py as a real stdio MCP server and call its tools like an agent would."""

import asyncio
import pathlib
import sys

from mcp import Client, StdioServerParameters

HERE = pathlib.Path(__file__).resolve().parent
PROFILE = ["AI", "agent", "MCP", "API", "workflow", "integrat", "automat", "arhitekt"]


async def main() -> None:
    params = StdioServerParameters(command=sys.executable, args=[str(HERE / "job_radar.py")])
    async with Client(params) as client:
        tools = await client.list_tools()
        print("tools:", [t.name for t in tools.tools])

        found = await client.call_tool("search_jobs", {"category": "it", "keywords": ["ai", "automat", "arhitekt"], "max_pages": 6})
        jobs = found.structured_content["result"]
        print(f"search_jobs: {len(jobs)} matches")
        for job in jobs[:8]:
            print("  ", job["slug"])

        ranked = []
        for job in jobs[:8]:
            res = await client.call_tool("match_profile", {"url": job["url"], "profile_keywords": PROFILE})
            if res.is_error or res.structured_content is None:
                print("   match_profile error:", job["slug"], [getattr(c, "text", c) for c in res.content][:1])
                continue
            ranked.append(res.structured_content)
        print("match_profile (top 5):")
        for r in sorted(ranked, key=lambda r: -r["score"])[:5]:
            print(f"   {r['score']:>3}%  {r['company']} | {r['title']}  hits={r['hits']}")

        bad = await client.call_tool("job_details", {"url": "https://evil.example.com/x-1234567"})
        print("allowlist guard: is_error =", bad.is_error)


asyncio.run(main())
