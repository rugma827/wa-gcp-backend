"""Note Writer Agent — Produces final output files (DOCX, PPTX, JSON).

Skills: report_assembler.json
Tools: report_export_tool (export_docx, export_pptx), output_formatter_tool (format_output)
Security: Tier 3 — no untrusted docs, ONLY agent with Write access.
"""

import json
import logging

from market_research.models import MarketResearchReport, ReportFiles
from market_research.tools.report_export_tool import export_docx, export_pptx
from market_research.tools.output_formatter_tool import format_output
from market_research.tools.gcs_tool import upload_report_file

logger = logging.getLogger(__name__)


def run_note_writer(
    sector: str,
    angle: str,
    peer_universe: list[str],
    sector_overview: dict,
    competitive_landscape: dict,
    comps_spread: dict,
    ideas_shortlist: dict,
    include_docx: bool = False,
    include_pptx: bool = False,
) -> MarketResearchReport:
    """Assemble all pipeline outputs into final deliverables.

    File generation is done directly (deterministic) — no LLM involved
    in serializing JSON to tools.
    """
    report_data = {
        "sector": sector,
        "angle": angle,
        "peer_universe": peer_universe,
        "sector_overview": sector_overview,
        "competitive_landscape": competitive_landscape,
        "comps_spread": comps_spread,
        "ideas_shortlist": ideas_shortlist,
    }
    report_json_str = json.dumps(report_data, ensure_ascii=False)

    docx_path = None
    pptx_path = None

    # ── Generate DOCX (if requested) ────────────────────────────────────────
    if include_docx:
        logger.info("Note Writer: Generating DOCX")
        try:
            docx_result = export_docx(report_json=report_json_str)
            docx_data = json.loads(docx_result)
            if "error" in docx_data:
                logger.error("DOCX generation failed: %s", docx_data["error"])
            else:
                filename = docx_data.get("filename")
                docx_path = upload_report_file(filename) or filename
                logger.info("DOCX ready: %s", docx_path)
        except Exception as e:
            logger.error("DOCX generation exception: %s", e)

    # ── Generate PPTX (if requested) ────────────────────────────────────────
    if include_pptx:
        logger.info("Note Writer: Generating PPTX")
        try:
            pptx_result = export_pptx(report_json=report_json_str)
            pptx_data = json.loads(pptx_result)
            if "error" in pptx_data:
                logger.error("PPTX generation failed: %s", pptx_data["error"])
            else:
                filename = pptx_data.get("filename")
                pptx_path = upload_report_file(filename) or filename
                logger.info("PPTX ready: %s", pptx_path)
        except Exception as e:
            logger.error("PPTX generation exception: %s", e)

    # ── Format final JSON ────────────────────────────────────────────────────
    try:
        formatted = format_output(
            sector=sector,
            angle=angle,
            peer_universe=json.dumps(peer_universe),
            sector_overview=json.dumps(sector_overview),
            competitive_landscape=json.dumps(competitive_landscape),
            comps_spread=json.dumps(comps_spread),
            ideas_shortlist=json.dumps(ideas_shortlist),
            docx_path=docx_path or "",
            pptx_path=pptx_path or "",
        )
        report_dict = json.loads(formatted)
        return MarketResearchReport(**report_dict)

    except Exception as e:
        logger.error("Note Writer failed to build final report: %s", e)
        return MarketResearchReport(
            report_id="error",
            sector=sector,
            angle=angle,
            peer_universe=peer_universe,
            files=ReportFiles(docx_path=docx_path, pptx_path=pptx_path),
        )
