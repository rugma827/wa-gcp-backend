"""Report Export Tool — Generates DOCX and PPTX output files."""

import json
import uuid

from market_research.config import OUTPUT_DIR


def export_docx(report_json: str) -> str:
    """Generate a DOCX research note from the assembled report data.

    Args:
        report_json: JSON string of the full report (sector_overview,
                     competitive_landscape, comps_spread, ideas_shortlist).

    Returns:
        JSON with docx_path or error.
    """
    from docx import Document
    from docx.shared import Pt
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    try:
        report = json.loads(report_json)
        sector = report.get("sector", "research")
        slug = sector.lower().replace(" ", "-").replace("/", "-")
        uid = uuid.uuid4().hex[:8]
        filename = f"primer-{slug}-{uid}.docx"
        filepath = OUTPUT_DIR / filename

        doc = Document()

        # Title
        title = doc.add_heading(f"Market Research: {sector}", level=0)
        title.alignment = WD_ALIGN_PARAGRAPH.CENTER

        # Angle
        angle = report.get("angle", "")
        if angle:
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = p.add_run(f"Angle: {angle}")
            run.italic = True
            run.font.size = Pt(12)

        doc.add_paragraph()

        # Sector Overview
        overview = report.get("sector_overview", {})
        if overview:
            doc.add_heading("Sector Overview", level=1)
            if overview.get("market_size"):
                doc.add_paragraph(f"Market Size: {overview['market_size']}")
            if overview.get("growth_rate"):
                doc.add_paragraph(f"Growth Rate: {overview['growth_rate']}")
            if overview.get("structure"):
                doc.add_paragraph(f"Structure: {overview['structure']}")
            if overview.get("key_drivers"):
                doc.add_heading("Key Drivers", level=2)
                for driver in overview["key_drivers"]:
                    doc.add_paragraph(driver, style="List Bullet")
            if overview.get("why_now"):
                doc.add_heading("Why Now", level=2)
                doc.add_paragraph(overview["why_now"])

        # Competitive Landscape
        landscape = report.get("competitive_landscape", {})
        players = landscape.get("players", [])
        if players:
            doc.add_heading("Competitive Landscape", level=1)
            table = doc.add_table(rows=1, cols=4)
            table.style = "Table Grid"
            hdr = table.rows[0].cells
            hdr[0].text = "Company"
            hdr[1].text = "Market Share"
            hdr[2].text = "Positioning"
            hdr[3].text = "Recent Moves"
            for player in players:
                row = table.add_row().cells
                row[0].text = str(player.get("company") or "")
                row[1].text = str(player.get("market_share") or "-")
                row[2].text = str(player.get("positioning") or "-")
                row[3].text = str(player.get("recent_moves") or "-")

        # Comps Spread
        comps = report.get("comps_spread", {})
        companies = comps.get("companies", [])
        if companies:
            doc.add_heading("Peer Comps Spread", level=1)
            cols = ["Ticker", "Company", "EV/Rev", "EV/EBITDA", "P/E", "Rev Growth %", "EBITDA Margin %"]
            table = doc.add_table(rows=1, cols=len(cols))
            table.style = "Table Grid"
            for i, col in enumerate(cols):
                table.rows[0].cells[i].text = col
            for comp in companies:
                if isinstance(comp, dict) and "error" in comp:
                    continue
                if isinstance(comp, dict):
                    row = table.add_row().cells
                    row[0].text = str(comp.get("ticker") or "")
                    row[1].text = str(comp.get("company") or "")
                    row[2].text = _fmt(comp.get("ev_revenue"))
                    row[3].text = _fmt(comp.get("ev_ebitda"))
                    row[4].text = _fmt(comp.get("pe"))
                    row[5].text = _fmt(comp.get("revenue_growth_pct"))
                    row[6].text = _fmt(comp.get("ebitda_margin_pct"))

            # Statistics row
            stats = comps.get("statistics", {})
            median = stats.get("median", {})
            if median:
                row = table.add_row().cells
                row[0].text = "Median"
                row[1].text = ""
                row[2].text = _fmt(median.get("ev_revenue"))
                row[3].text = _fmt(median.get("ev_ebitda"))
                row[4].text = _fmt(median.get("pe"))
                row[5].text = _fmt(median.get("revenue_growth_pct"))
                row[6].text = _fmt(median.get("ebitda_margin_pct"))

            # Outliers
            outliers = comps.get("outliers", [])
            if outliers:
                doc.add_heading("Outlier Flags", level=2)
                for o in outliers:
                    doc.add_paragraph(o, style="List Bullet")

        # Ideas Shortlist
        ideas = report.get("ideas_shortlist", {})
        idea_list = ideas.get("ideas", [])
        if idea_list:
            doc.add_heading("Ideas Shortlist", level=1)
            for idea in idea_list:
                doc.add_heading(
                    f"{idea.get('ticker', '')} — {idea.get('company', '')}",
                    level=2,
                )
                doc.add_paragraph(f"Thesis: {idea.get('thesis', '')}")
                risks = idea.get("risks", [])
                if risks:
                    doc.add_paragraph("Risks:")
                    for risk in risks:
                        doc.add_paragraph(f"  • {risk}")

        doc.save(str(filepath))
        return json.dumps({"docx_path": filename, "filename": filename})

    except Exception as e:
        return json.dumps({"error": f"DOCX generation failed: {str(e)}"})


def export_pptx(report_json: str) -> str:
    """Generate a PPTX slide deck from the assembled report data.

    Args:
        report_json: JSON string of the full report.

    Returns:
        JSON with pptx_path or error.
    """
    from pptx import Presentation
    from pptx.util import Inches, Pt

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    try:
        report = json.loads(report_json)
        sector = report.get("sector", "research")
        slug = sector.lower().replace(" ", "-").replace("/", "-")
        uid = uuid.uuid4().hex[:8]
        filename = f"primer-{slug}-{uid}.pptx"
        filepath = OUTPUT_DIR / filename

        prs = Presentation()

        # Slide 1: Title
        slide = prs.slides.add_slide(prs.slide_layouts[0])
        slide.shapes.title.text = f"Market Research: {sector}"
        slide.placeholders[1].text = report.get("angle", "")
        for para in slide.placeholders[1].text_frame.paragraphs:
            for run in para.runs:
                run.font.size = Pt(14)

        # Slide 2: Sector Overview
        overview = report.get("sector_overview", {})
        if overview:
            slide = prs.slides.add_slide(prs.slide_layouts[1])
            slide.shapes.title.text = "Sector Overview"
            body = slide.placeholders[1].text_frame
            body.clear()
            if overview.get("market_size"):
                body.text = f"Market Size: {overview['market_size']}"
            if overview.get("growth_rate"):
                body.add_paragraph().text = f"Growth: {overview['growth_rate']}"
            if overview.get("why_now"):
                body.add_paragraph().text = f"Why Now: {overview['why_now']}"
            for driver in overview.get("key_drivers", []):
                p = body.add_paragraph()
                p.text = f"• {driver}"
                p.level = 1
            for para in body.paragraphs:
                for run in para.runs:
                    run.font.size = Pt(11)

        # Slide 3: Competitive Landscape
        landscape = report.get("competitive_landscape", {})
        players = landscape.get("players", [])
        if players:
            slide = prs.slides.add_slide(prs.slide_layouts[5])
            slide.shapes.title.text = "Competitive Landscape"
            rows = len(players) + 1
            cols = 3
            table_shape = slide.shapes.add_table(rows, cols, Inches(0.5), Inches(1.5), Inches(9), Inches(5))
            table = table_shape.table
            table.cell(0, 0).text = "Company"
            table.cell(0, 1).text = "Positioning"
            table.cell(0, 2).text = "Recent Moves"
            for i, player in enumerate(players, 1):
                table.cell(i, 0).text = str(player.get("company") or "")
                table.cell(i, 1).text = str(player.get("positioning") or "-")
                table.cell(i, 2).text = str(player.get("recent_moves") or "-")
            for row in table.rows:
                for cell in row.cells:
                    for para in cell.text_frame.paragraphs:
                        for run in para.runs:
                            run.font.size = Pt(9)

        # Slide 4: Comps Spread
        comps = report.get("comps_spread", {})
        companies = comps.get("companies", [])
        valid_companies = [c for c in companies if isinstance(c, dict) and "error" not in c]
        if valid_companies:
            slide = prs.slides.add_slide(prs.slide_layouts[5])
            slide.shapes.title.text = "Peer Comps Spread"
            display_companies = valid_companies[:15]
            rows = len(display_companies) + 1
            cols = 5
            table_shape = slide.shapes.add_table(rows, cols, Inches(0.3), Inches(1.5), Inches(9.4), Inches(5))
            table = table_shape.table
            headers = ["Ticker", "EV/Rev", "EV/EBITDA", "P/E", "Rev Growth %"]
            for i, h in enumerate(headers):
                table.cell(0, i).text = h
            for i, comp in enumerate(display_companies, 1):
                table.cell(i, 0).text = str(comp.get("ticker") or "")
                table.cell(i, 1).text = _fmt(comp.get("ev_revenue"))
                table.cell(i, 2).text = _fmt(comp.get("ev_ebitda"))
                table.cell(i, 3).text = _fmt(comp.get("pe"))
                table.cell(i, 4).text = _fmt(comp.get("revenue_growth_pct"))
            for row in table.rows:
                for cell in row.cells:
                    for para in cell.text_frame.paragraphs:
                        for run in para.runs:
                            run.font.size = Pt(9)

        # Slide 5: Ideas Shortlist
        ideas = report.get("ideas_shortlist", {})
        idea_list = ideas.get("ideas", [])
        if idea_list:
            slide = prs.slides.add_slide(prs.slide_layouts[1])
            slide.shapes.title.text = "Ideas Shortlist"
            body = slide.placeholders[1].text_frame
            body.clear()
            body.text = ""
            for idx, idea in enumerate(idea_list):
                if idx == 0:
                    body.text = f"{idea.get('ticker', '')} — {idea.get('thesis', '')}"
                else:
                    p = body.add_paragraph()
                    p.text = f"{idea.get('ticker', '')} — {idea.get('thesis', '')}"
            for para in body.paragraphs:
                for run in para.runs:
                    run.font.size = Pt(10)

        prs.save(str(filepath))
        return json.dumps({"pptx_path": filename, "filename": filename})

    except Exception as e:
        return json.dumps({"error": f"PPTX generation failed: {str(e)}"})


def _fmt(value) -> str:
    """Format a numeric value for display, or '-' if None."""
    if value is None:
        return "-"
    return str(value)
