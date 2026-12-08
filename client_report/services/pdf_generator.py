"""
PDF Generator Service - HTML to PDF using reportlab (pure Python, no system deps)
"""
import re
import html
import logging
from pathlib import Path
from typing import Dict

logger = logging.getLogger(__name__)


def _strip_html(text: str) -> str:
    if not text:
        return ""
    text = html.unescape(str(text))
    text = re.sub(r'\*\*([^*]+)\*\*', r'\1', text)
    text = re.sub(r'<[^>]+>', '', text)
    return text.strip()


class PDFGenerator:
    """Generate professional PDFs using reportlab — no external binary needed."""

    def generate_pdf(self, report_data: Dict, output_path: str) -> str:
        from reportlab.lib.pagesizes import letter
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import inch
        from reportlab.lib import colors
        from reportlab.platypus import (
            SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, HRFlowable
        )
        from reportlab.lib.enums import TA_CENTER, TA_LEFT

        cover = report_data.get("cover_page", {})
        sections = report_data.get("sections", {})

        doc = SimpleDocTemplate(
            output_path,
            pagesize=letter,
            rightMargin=0.75 * inch,
            leftMargin=0.75 * inch,
            topMargin=0.75 * inch,
            bottomMargin=0.75 * inch,
        )

        styles = getSampleStyleSheet()
        style_h1 = ParagraphStyle("H1", parent=styles["Heading1"], fontSize=20, spaceAfter=6, textColor=colors.HexColor("#1a3a5c"))
        style_h2 = ParagraphStyle("H2", parent=styles["Heading2"], fontSize=14, spaceAfter=4, textColor=colors.HexColor("#1a3a5c"))
        style_h3 = ParagraphStyle("H3", parent=styles["Heading3"], fontSize=11, spaceAfter=3, textColor=colors.HexColor("#2c5f8a"))
        style_body = ParagraphStyle("Body", parent=styles["Normal"], fontSize=9, spaceAfter=4, leading=13)
        style_center = ParagraphStyle("Center", parent=styles["Normal"], fontSize=10, alignment=TA_CENTER)
        style_label = ParagraphStyle("Label", parent=styles["Normal"], fontSize=8, textColor=colors.HexColor("#666666"))

        story = []

        # ── Cover page ────────────────────────────────────────────────────────
        story.append(Spacer(1, 1.5 * inch))
        story.append(Paragraph(cover.get("report_title", "Portfolio Report"), style_h1))
        story.append(Spacer(1, 0.2 * inch))
        story.append(Paragraph(f"Prepared for: {cover.get('client_name', '')}", style_body))
        story.append(Paragraph(f"Period: {cover.get('period', '')}", style_body))
        story.append(Paragraph(f"Firm: {cover.get('firm_name', '')}", style_body))
        story.append(Paragraph(f"Generated: {cover.get('generation_date', '')}", style_label))
        story.append(PageBreak())

        def _table(headers, rows, col_widths=None):
            tbl_data = [headers] + rows
            tbl = Table(tbl_data, colWidths=col_widths)
            tbl.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1a3a5c")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTSIZE", (0, 0), (-1, 0), 8),
                ("FONTSIZE", (0, 1), (-1, -1), 8),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f0f4f8")]),
                ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#cccccc")),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ]))
            return tbl

        # ── Sections ──────────────────────────────────────────────────────────
        section_titles = {
            "performance_summary": "Performance Summary",
            "allocation_overview": "Allocation Overview",
            "holdings_detail": "Holdings Detail",
            "market_commentary": "Market Commentary",
            "activity_summary": "Activity Summary",
            "planning_notes": "Planning Notes",
        }

        for sec_name, title in section_titles.items():
            sec = sections.get(sec_name)
            if not sec:
                continue

            story.append(Paragraph(title, style_h2))
            story.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor("#1a3a5c"), spaceAfter=6))

            # Performance
            if sec_name == "performance_summary":
                pt = sec.get("performance_table", {})
                if pt:
                    periods = pt.get("periods", [])
                    headers = [""] + periods
                    rows = [
                        ["Portfolio"] + [f"{v:.2f}%" if isinstance(v, (int, float)) else str(v) for v in pt.get("portfolio", [])],
                        ["Benchmark"] + [f"{v:.2f}%" if isinstance(v, (int, float)) else str(v) for v in pt.get("benchmark", [])],
                        ["Alpha"] + [f"{v:+.2f}%" if isinstance(v, (int, float)) else str(v) for v in pt.get("difference", [])],
                    ]
                    story.append(_table(headers, rows))
                    story.append(Spacer(1, 0.1 * inch))
                narrative = sec.get("narrative", "")
                if narrative:
                    story.append(Paragraph(_strip_html(narrative), style_body))
                for bullet in sec.get("executive_highlights", []):
                    story.append(Paragraph(f"• {_strip_html(bullet)}", style_body))

            # Allocation
            elif sec_name == "allocation_overview":
                rows_data = sec.get("allocation_table", [])
                if rows_data:
                    headers = ["Asset Class", "Portfolio %", "Target %", "Drift"]
                    rows = [[
                        r.get("asset_class", ""),
                        f"{r.get('portfolio_pct', r.get('percentage', 0)):.1f}%",
                        f"{r.get('target_pct', 0):.1f}%",
                        f"{r.get('drift', 0):+.1f}%",
                    ] for r in rows_data]
                    story.append(_table(headers, rows))

            # Holdings
            elif sec_name == "holdings_detail":
                rows_data = sec.get("holdings_table", [])
                if rows_data:
                    headers = ["Ticker", "Name", "Shares", "Price", "Value", "% Port", "QTD"]
                    rows = [[
                        h.get("security", ""),
                        h.get("name", "")[:30],
                        str(h.get("shares", "")),
                        f"${h.get('price', 0):,.2f}",
                        f"${h.get('value', 0):,.0f}",
                        f"{h.get('percentage', 0):.1f}%",
                        f"{h.get('qtd_return', 0):+.2f}%",
                    ] for h in rows_data]
                    story.append(_table(headers, rows))

            # Commentary
            elif sec_name == "market_commentary":
                for field in ("market_summary", "portfolio_impact", "outlook"):
                    text = sec.get(field, "")
                    if text:
                        story.append(Paragraph(_strip_html(text), style_body))
                        story.append(Spacer(1, 0.05 * inch))

            # Activity
            elif sec_name == "activity_summary":
                txns = sec.get("transaction_table", [])
                if txns:
                    headers = ["Date", "Type", "Description", "Qty", "Amount"]
                    rows = [[
                        t.get("date", ""),
                        t.get("type", ""),
                        t.get("description", "")[:35],
                        str(t.get("quantity", "—")),
                        f"${abs(t.get('amount', 0)):,.0f}",
                    ] for t in txns]
                    story.append(_table(headers, rows))
                summary = sec.get("summary", "")
                if summary:
                    story.append(Spacer(1, 0.05 * inch))
                    story.append(Paragraph(_strip_html(summary), style_body))

            # Planning
            elif sec_name == "planning_notes":
                recs = sec.get("recommendations", "")
                if recs:
                    story.append(Paragraph(_strip_html(recs), style_body))
                for item in sec.get("action_items", []):
                    story.append(Paragraph(f"• {_strip_html(item)}", style_body))
                next_review = sec.get("next_review", "")
                if next_review:
                    story.append(Paragraph(f"Next Review: {_strip_html(next_review)}", style_label))

            story.append(Spacer(1, 0.2 * inch))

        doc.build(story)
        logger.info("[PDF] Generated successfully: %s", output_path)
        return output_path
