"""Market Researcher Wealth — Pydantic Models.

Single source of truth for all data shapes flowing through the pipeline.
Every agent, tool, and skill produces/consumes these models.
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


# ── Request ──────────────────────────────────────────────────────────────────


class ResearchRequest(BaseModel):
    """Input from user/frontend."""

    query: str = Field(..., description="Free-form research query, e.g. 'US data-center power supply gap driving capex acceleration'")
    include_docx: bool = Field(default=True, description="Generate DOCX research note")
    include_pptx: bool = Field(default=True, description="Generate PPTX slide deck")


# ── Sector Reader Output ─────────────────────────────────────────────────────


class SectorFact(BaseModel):
    claim: str = Field(..., max_length=256)
    source: str = Field(..., max_length=128)


class SectorReaderOutput(BaseModel):
    sector: str = Field(..., max_length=64)
    facts: list[SectorFact] = Field(default=[], max_length=100)


# ── Comps Spreader Output ────────────────────────────────────────────────────


class CompanyComps(BaseModel):
    ticker: str
    company: str
    market_cap: Optional[float] = None
    enterprise_value: Optional[float] = None
    ev_revenue: Optional[float] = None
    ev_ebitda: Optional[float] = None
    pe: Optional[float] = None
    revenue_growth_pct: Optional[float] = None
    ebitda_margin_pct: Optional[float] = None
    gross_margin_pct: Optional[float] = None
    fcf_yield_pct: Optional[float] = None


class CompsStatistics(BaseModel):
    median: dict[str, Optional[float]] = {}
    percentile_75: dict[str, Optional[float]] = {}
    percentile_25: dict[str, Optional[float]] = {}
    maximum: dict[str, Optional[float]] = {}
    minimum: dict[str, Optional[float]] = {}


class CompsSpreadOutput(BaseModel):
    metrics: list[str] = []
    companies: list[CompanyComps] = []
    statistics: CompsStatistics = CompsStatistics()
    outliers: list[str] = []


# ── Idea Generation Output ───────────────────────────────────────────────────


class IdeaEntry(BaseModel):
    ticker: str
    company: str
    thesis: str = Field(..., description="One-line thesis hook")
    key_metrics: dict[str, Optional[float]] = {}
    risks: list[str] = []


class IdeasShortlist(BaseModel):
    ideas: list[IdeaEntry] = Field(default=[], min_length=0, max_length=5)


# ── Competitive Landscape (structured from sector-reader facts) ──────────────


class PlayerProfile(BaseModel):
    company: str
    ticker: Optional[str] = None
    market_share: Optional[str] = None
    positioning: Optional[str] = None
    recent_moves: Optional[str] = None


class CompetitiveLandscape(BaseModel):
    players: list[PlayerProfile] = []


# ── Sector Overview (structured from sector-reader facts) ────────────────────


class SectorOverview(BaseModel):
    market_size: Optional[str] = None
    growth_rate: Optional[str] = None
    structure: Optional[str] = None
    key_drivers: list[str] = []
    why_now: Optional[str] = None


# ── Final Report ─────────────────────────────────────────────────────────────


class ReportFiles(BaseModel):
    docx_path: Optional[str] = None
    pptx_path: Optional[str] = None


class MarketResearchReport(BaseModel):
    report_id: str
    sector: str
    angle: str
    peer_universe: list[str] = []
    sector_overview: SectorOverview = SectorOverview()
    competitive_landscape: CompetitiveLandscape = CompetitiveLandscape()
    comps_spread: CompsSpreadOutput = CompsSpreadOutput()
    ideas_shortlist: IdeasShortlist = IdeasShortlist()
    files: ReportFiles = ReportFiles()
    generated_at: Optional[str] = None
