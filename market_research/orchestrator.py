"""Market Researcher Wealth — Orchestrator.

Plain Python orchestrator:
- Checks Firestore cache (query_hash, then sector+angle)
- Extracts sector & angle (ADK LlmAgent)
- Scopes peer universe (ADK LlmAgent + yfinance validation)
- Dispatches sector-reader and comps-spreader in PARALLEL
- Runs idea-generation skill locally (ADK LlmAgent)
- Hands off to note-writer for DOCX/PPTX/JSON + GCS upload
- Stores report to Cloud Firestore
"""

import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed

from market_research.agents.sector_reader import run_sector_reader
from market_research.agents.comps_spreader import run_comps_spreader
from market_research.agents.note_writer import run_note_writer
from market_research.config import (
    MAX_PEER_UNIVERSE,
    MIN_PEER_UNIVERSE,
    SKILLS_DIR,
    create_adk_agent,
    run_adk_agent_sync,
)
from market_research.models import (
    MarketResearchReport,
    ResearchRequest,
)
from market_research.tools.db_tool import (
    find_cached_report,
    find_cached_report_by_query,
    store_report,
)
from market_research.tools.yfinance_tool import validate_tickers

logger = logging.getLogger(__name__)


def _load_skill(filename: str) -> str:
    with open(SKILLS_DIR / filename, "r", encoding="utf-8") as f:
        return json.load(f)["agent_instructions"]


def _extract_sector_and_angle(query: str) -> tuple[str, str]:
    """Use LLM to extract sector and angle from a free-form query."""
    agent = create_adk_agent(
        name="extract_sector_angle",
        instruction=(
            "You are a senior equity research analyst. Given a free-form research query, "
            "extract two fields:\n"
            "1. sector — the industry/sector/theme (broad category, 2-5 words)\n"
            "2. angle — the specific catalyst, thesis, or scenario being explored\n\n"
            "RULES:\n"
            "- PRESERVE all specific numbers, percentages, basis points, timeframes from the query\n"
            "- DO NOT generalize or abstract away quantitative details\n"
            "- The angle must capture the EXACT scenario, not a vague summary\n\n"
            "EXAMPLES:\n"
            'Query: "How will 150 bps US rate cuts impact global technology growth funds?"\n'
            'Output: {"sector": "Global Technology Growth Funds", "angle": "US interest rate cuts by 150 bps"}\n\n'
            'Query: "Which US semiconductor stocks benefit most from the AI capex supercycle?"\n'
            'Output: {"sector": "US Semiconductors", "angle": "AI capex supercycle driving demand"}\n\n'
            'Query: "Best US defense stocks if Pentagon budget grows 10%"\n'
            'Output: {"sector": "US Defense & Aerospace", "angle": "Pentagon budget growth of 10%"}\n\n'
            "Return ONLY valid JSON like: {\"sector\": \"...\", \"angle\": \"...\"}\n"
            "No explanation, no markdown."
        ),
        tools=[],
    )

    response = run_adk_agent_sync(agent, query)

    try:
        text = response.strip()
        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "```" in text:
            text = text.split("```")[1].split("```")[0].strip()
        parsed = json.loads(text)
        return parsed["sector"], parsed["angle"]
    except (json.JSONDecodeError, ValueError, KeyError) as e:
        logger.error("Failed to extract sector/angle from query: %s", e)
        return query, query


def run_research_pipeline(request: ResearchRequest) -> MarketResearchReport:
    """Run the full market research pipeline.

    Flow:
        0. Extract sector & angle from query (LLM)
        1. Scope the ask — identify 8-15 peer universe tickers
        2+3. Sector Reader + Comps Spreader (parallel)
        4. Idea Generation → 3-5 names shortlist (local)
        5. Note Writer → DOCX + PPTX + JSON (GCS)
        6. Store report → Cloud Firestore
    """
    # ── Cache Check (by raw query first — no LLM call needed) ───────────────
    normalized_query = request.query.strip().lower()
    cached = find_cached_report_by_query(normalized_query)
    if cached:
        logger.info("Returning cached report (query match): %s", cached.get("report_id"))
        return MarketResearchReport(**cached)

    # ── Step 0: Extract sector & angle from query ────────────────────────────
    logger.info("Pipeline Step 0: Extracting sector & angle from query: '%s'", request.query)
    sector, angle = _extract_sector_and_angle(request.query)
    logger.info("Extracted — sector: '%s', angle: '%s'", sector, angle)

    # ── Cache Check (by sector/angle after extraction) ─────────────────────
    cached = find_cached_report(sector.lower(), angle.lower())
    if cached:
        logger.info("Returning cached report: %s", cached.get("report_id"))
        return MarketResearchReport(**cached)

    # ── Step 0: Scope the Ask — Discover Peer Universe ───────────────────────
    logger.info("Pipeline Step 0: Scoping peer universe for '%s' / '%s'", sector, angle)
    peer_universe = _discover_peer_universe(sector, angle)
    logger.info("Peer universe (%d tickers): %s", len(peer_universe), peer_universe)

    # ── Step 1+2: Parallel Dispatch — Sector Reader & Comps Spreader ─────────
    logger.info("Pipeline Step 1+2: Parallel dispatch — sector-reader & comps-spreader")

    sector_output = None
    comps_output = None

    with ThreadPoolExecutor(max_workers=2) as executor:
        future_sector = executor.submit(run_sector_reader, sector, angle)
        future_comps = executor.submit(run_comps_spreader, peer_universe)

        for future in as_completed([future_sector, future_comps]):
            if future == future_sector:
                sector_output = future.result()
                logger.info("Sector Reader complete: %d facts", len(sector_output.facts))
            else:
                comps_output = future.result()
                logger.info("Comps Spreader complete: %d companies", len(comps_output.companies))

    # ── Step 3: Idea Generation (local skill) ────────────────────────────────
    logger.info("Pipeline Step 3: Running idea-generation locally")
    ideas_shortlist = _run_idea_generation(sector, angle, sector_output, comps_output)
    logger.info("Ideas generated: %d", len(ideas_shortlist.get("ideas", [])))

    # ── Step 4: Structure intermediate data ──────────────────────────────────
    logger.info("Pipeline Step 3.5: Structuring sector data")
    sector_overview = _structure_overview(sector, angle, sector_output)
    competitive_landscape = _structure_landscape(sector, sector_output, peer_universe)

    # ── Step 5: Note Writer — Final Output ───────────────────────────────────
    logger.info("Pipeline Step 4: Handing off to note-writer")
    report = run_note_writer(
        sector=sector,
        angle=angle,
        peer_universe=peer_universe,
        sector_overview=sector_overview,
        competitive_landscape=competitive_landscape,
        comps_spread=comps_output.model_dump() if comps_output else {},
        ideas_shortlist=ideas_shortlist,
        include_docx=request.include_docx,
        include_pptx=request.include_pptx,
    )

    # ── Step 6: Store Report to Cloud Firestore ──────────────────────────────
    logger.info("Pipeline Step 5: Storing report")
    try:
        store_result = store_report(
            report_json=report.model_dump_json(),
            query_hash=normalized_query,
        )
        logger.info("Report stored: %s", store_result)
    except Exception as e:
        logger.error("Failed to store report: %s", e)

    return report


def _discover_peer_universe(sector: str, angle: str) -> list[str]:
    """Use LLM to identify 8-15 tickers, then validate via yfinance."""
    agent = create_adk_agent(
        name="discover_peer_universe",
        instruction=(
            "You are a senior equity research analyst. Given a sector and angle, "
            "identify the 8-15 most relevant publicly traded companies (US-listed) "
            "that define this space. Return ONLY a JSON array of ticker symbols. "
            "No explanation, no markdown."
        ),
        tools=[],
    )

    prompt = (
        f"Sector: {sector}\n"
        f"Angle: {angle}\n\n"
        f"Identify {MIN_PEER_UNIVERSE}-{MAX_PEER_UNIVERSE} tickers that define this space. "
        "Include direct players, picks-and-shovels beneficiaries, and key adjacents. "
        "Return ONLY a JSON array like: [\"TICK1\", \"TICK2\", ...]"
    )

    response = run_adk_agent_sync(agent, prompt)

    try:
        text = response.strip()
        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "```" in text:
            text = text.split("```")[1].split("```")[0].strip()

        tickers = json.loads(text)
        if not isinstance(tickers, list):
            raise ValueError("Expected a list")
    except (json.JSONDecodeError, ValueError) as e:
        logger.error("Failed to parse peer universe from LLM: %s", e)
        return []

    validation_result = validate_tickers(tickers=json.dumps(tickers))
    validated = json.loads(validation_result)
    valid_tickers = validated.get("valid_tickers", [])
    invalid = validated.get("invalid_tickers", [])

    if invalid:
        logger.warning("Dropped invalid tickers: %s", invalid)

    return valid_tickers


def _run_idea_generation(sector, angle, sector_output, comps_output) -> dict:
    """Run idea-generation skill locally on the orchestrator."""
    agent = create_adk_agent(
        name="idea_generation",
        instruction=_load_skill("idea_generation.json"),
        tools=[],
    )

    facts_summary = ""
    if sector_output and sector_output.facts:
        facts_summary = "\n".join(
            f"- {f.claim} (source: {f.source})" for f in sector_output.facts[:30]
        )

    comps_summary = ""
    if comps_output and comps_output.companies:
        comps_summary = json.dumps(
            [c.model_dump() for c in comps_output.companies], indent=2
        )

    prompt = (
        f"Sector: {sector}\n"
        f"Angle: {angle}\n\n"
        f"--- SECTOR FACTS ---\n{facts_summary}\n\n"
        f"--- COMPS DATA ---\n{comps_summary}\n\n"
        "Based on the above, identify 3-5 names that best express this theme. "
        "Return ONLY valid JSON."
    )

    response = run_adk_agent_sync(agent, prompt)

    try:
        text = response.strip()
        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "```" in text:
            text = text.split("```")[1].split("```")[0].strip()

        return json.loads(text)
    except (json.JSONDecodeError, ValueError) as e:
        logger.error("Idea generation failed to parse: %s", e)
        return {"ideas": []}


def _structure_overview(sector: str, angle: str, sector_output) -> dict:
    """Extract structured overview directly from sector_output facts — no LLM needed."""
    if not sector_output or not sector_output.facts:
        return {}
    facts = sector_output.facts[:40]
    key_drivers = [f.claim for f in facts[:3]]
    return {
        "market_size": None,
        "growth_rate": None,
        "structure": None,
        "key_drivers": key_drivers,
        "why_now": None,
        "raw_facts": [f.claim for f in facts],
    }


def _structure_landscape(sector: str, sector_output, peer_universe: list[str]) -> dict:
    """Build competitive landscape directly from comps data — no LLM needed."""
    if not sector_output or not sector_output.facts:
        return {"players": []}
    players = [
        {"ticker": t, "company": t, "market_share": None, "positioning": None, "recent_moves": None}
        for t in peer_universe[:10]
    ]
    return {"players": players}
