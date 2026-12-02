"""Fetch market events via local ImpactEventsPerplexity MCP server.

The MCP server runs at http://localhost:8010 and exposes a
`get_recent_impact_events` tool via streamable-http transport.

Fallback: If the MCP server is unreachable, falls back to direct
Perplexity API call (requires PERPLEXITY_API_KEY in .env).

MCP Server location: D:/TCS_Projects_2026/ImpactEventsPerplexity
Start with: python server.py (runs on port 8010, streamable-http)
"""

import json
import os
import sys
from datetime import datetime, timedelta

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env"))

# MCP server endpoint (local ImpactEventsPerplexity server)
MCP_SERVER_URL = os.getenv("MCP_PERPLEXITY_URL", "http://localhost:8010")

# Direct Perplexity API (fallback only)
PERPLEXITY_API_KEY = os.getenv("PERPLEXITY_API_KEY")
PERPLEXITY_API_URL = "https://api.perplexity.ai/chat/completions"
PERPLEXITY_MODEL = "sonar-pro"

app = FastAPI(title="Impact Events Fetcher", version="1.0.0")


async def _fetch_events_from_perplexity(days: int, region: str, min_severity: int) -> list:
    """Fetch events from local MCP server, fallback to direct Perplexity API.

    Priority:
        1. Local MCP server at localhost:8010 (ImpactEventsPerplexity)
        2. Direct Perplexity API call (if MCP server unreachable)
    """
    # # Try MCP server first (PRIMARY — uncomment to restore)
    # events = await _try_mcp_server(days, region)
    # if events is None:
    #     print("[WARN] MCP server unreachable, falling back to direct Perplexity API", flush=True)
    #     events = await _try_direct_perplexity(days, region)

    # TEMPORARY: Skip MCP, use direct Perplexity API
    events = await _try_direct_perplexity(days, region)

    if not events:
        return []

    # Filter by min_severity
    return [
        e for e in events
        if int(e.get("severity_score", 5)) >= min_severity
    ]


async def _try_mcp_server(days: int, region: str) -> list | None:
    """Call local ImpactEventsPerplexity MCP server via streamable-http transport."""
    try:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        async with streamablehttp_client(f"{MCP_SERVER_URL}/mcp") as (read_stream, write_stream, _):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()

                result = await session.call_tool(
                    "get_recent_impact_events",
                    arguments={"days": days, "region": region},
                )

                # Debug: print raw result
                print(f"[DEBUG] MCP raw result: {result}", flush=True)
                print(f"[DEBUG] MCP result.content: {result.content}", flush=True)

                # Extract text content from MCP result
                if result.content and len(result.content) > 0:
                    text = result.content[0].text
                else:
                    text = "[]"

                print(f"[DEBUG] MCP extracted text: {text[:200]}", flush=True)

                events = json.loads(text)
                if not isinstance(events, list):
                    events = [events]

                print(f"[INFO] MCP server returned {len(events)} events", flush=True)
                return events

    except ImportError:
        print("[WARN] mcp streamable-http client not available", flush=True)
        return None
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        print(f"[WARN] MCP server connection failed: {e}", flush=True)
        return None
    except Exception as e:
        print(f"[WARN] MCP server call failed: {e}", flush=True)
        import traceback
        traceback.print_exc()
        return None


async def _try_direct_perplexity(days: int, region: str) -> list | None:
    """Fallback: call Perplexity API directly (requires PERPLEXITY_API_KEY)."""
    if not PERPLEXITY_API_KEY:
        print("[ERROR] PERPLEXITY_API_KEY not set and MCP server unavailable", flush=True)
        return None

    today = datetime.utcnow().strftime("%Y-%m-%d")
    start = (datetime.utcnow() - timedelta(days=days)).strftime("%Y-%m-%d")

    prompt = f"""List the top market-moving events between {start} and {today} that impacted \
{region} equity and bond markets. Include geopolitical events, central bank decisions, \
earnings surprises, trade policy changes, sector selloffs, or any macro event that caused \
portfolio volatility. Even minor moves count — list at least 3 events.

For each event, provide:
- event_id: format evt_YYYY_short_snake_case_name
- title: concise headline
- date: YYYY-MM-DD
- severity_score: 1-10 (10 = most severe)
- summary: 1-2 sentences on what happened and market impact

Return ONLY a valid JSON array, no markdown, no explanation:
[{{"event_id":"...","title":"...","date":"...","severity_score":N,"summary":"..."}}]"""

    payload = {
        "model": PERPLEXITY_MODEL,
        "messages": [
            {
                "role": "system",
                "content": "You are a financial market analyst. Return only valid JSON, no markdown fences or extra text.",
            },
            {"role": "user", "content": prompt},
        ],
    }

    try:
        async with httpx.AsyncClient(timeout=90) as client:
            resp = await client.post(
                PERPLEXITY_API_URL,
                json=payload,
                headers={
                    "Authorization": f"Bearer {PERPLEXITY_API_KEY}",
                    "Content-Type": "application/json",
                },
            )
            resp.raise_for_status()
            data = resp.json()

        print(f"[DEBUG] Perplexity raw response: {json.dumps(data, indent=2)}", flush=True)

        content = data["choices"][0]["message"]["content"]
        if isinstance(content, list):
            content = "".join(
                block.get("text", "") for block in content if isinstance(block, dict)
            )

        # Strip markdown fences if present
        content = content.strip()
        if content.startswith("```"):
            content = content.split("\n", 1)[1] if "\n" in content else content[3:]
        if content.endswith("```"):
            content = content[:-3]
        content = content.strip()

        events = json.loads(content)
        if not isinstance(events, list):
            events = [events]

        # Ensure schema compliance
        return [
            {
                "event_id": e.get("event_id", ""),
                "title": e.get("title", ""),
                "date": e.get("date", ""),
                "severity_score": int(e.get("severity_score", 5)),
                "summary": e.get("summary", ""),
            }
            for e in events
        ]

    except Exception as e:
        print(f"[ERROR] Direct Perplexity API failed: {e}", flush=True)
        return None


@app.get("/fetch-events")
async def fetch_events(days: int = 2, region: str = "US", min_severity: int = 8):
    """Fetch recent market events that caused portfolio volatility.

    Params:
        days: lookback window (default 2)
        region: market region (default US)
        min_severity: minimum severity threshold 1-10 (default 7)
    """
    events = await _fetch_events_from_perplexity(days, region, min_severity)
    print(json.dumps(events, indent=2), file=sys.stdout, flush=True)
    return events
