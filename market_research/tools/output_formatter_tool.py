"""Output Formatter Tool — Structures final JSON for frontend consumption."""

import json
import uuid
from datetime import datetime, timezone


def format_output(
    sector: str,
    angle: str,
    peer_universe: str,
    sector_overview: str,
    competitive_landscape: str,
    comps_spread: str,
    ideas_shortlist: str,
    docx_path: str = "",
    pptx_path: str = "",
) -> str:
    """Assemble all pipeline outputs into the final JSON structure for frontend.

    Args:
        sector: Sector/theme name.
        angle: Research angle.
        peer_universe: JSON list of ticker strings.
        sector_overview: JSON of SectorOverview data.
        competitive_landscape: JSON of CompetitiveLandscape data.
        comps_spread: JSON of CompsSpreadOutput data.
        ideas_shortlist: JSON of IdeasShortlist data.
        docx_path: Path to generated DOCX file (empty if not generated).
        pptx_path: Path to generated PPTX file (empty if not generated).

    Returns:
        JSON string of the complete MarketResearchReport.
    """
    report = {
        "report_id": str(uuid.uuid4()),
        "sector": sector.lower(),
        "angle": angle.lower(),
        "peer_universe": json.loads(peer_universe) if peer_universe else [],
        "sector_overview": json.loads(sector_overview) if sector_overview else {},
        "competitive_landscape": json.loads(competitive_landscape) if competitive_landscape else {},
        "comps_spread": json.loads(comps_spread) if comps_spread else {},
        "ideas_shortlist": json.loads(ideas_shortlist) if ideas_shortlist else {},
        "files": {
            "docx_path": docx_path or None,
            "pptx_path": pptx_path or None,
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }

    return json.dumps(report)
