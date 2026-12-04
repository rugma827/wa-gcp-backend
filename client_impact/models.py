"""CIA — Pydantic Models.

Single source of truth for all data shapes flowing through the CIA pipeline.
Every agent, tool, and skill produces/consumes these models.
"""

from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


# ── Enums ────────────────────────────────────────────────────────────────────


class Severity(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class ImpactDirection(str, Enum):
    POSITIVE = "positive"
    NEGATIVE = "negative"


class RiskProfile(str, Enum):
    CONSERVATIVE = "Conservative"
    LOW_RISK = "Low Risk"
    MODERATE = "Moderate"
    MODERATE_GROWTH = "Moderate Growth"
    AGGRESSIVE_GROWTH = "Aggressive Growth"


class AssetClass(str, Enum):
    EQUITY = "Equity"
    BOND = "Bond"
    COMMODITY = "Commodity"
    CASH = "Cash"
    ALTERNATIVE = "Alternative"


class InvestmentGoal(str, Enum):
    GROWTH = "Growth"
    INCOME = "Income"
    PRESERVATION = "Preservation"
    BALANCED = "Balanced"


# ── Event Models ─────────────────────────────────────────────────────────────


class DomainImpact(BaseModel):
    domain: str
    impact: ImpactDirection
    severity: Severity
    confidence: float = Field(ge=0.0, le=1.0)


class CIAEvent(BaseModel):
    event_id: str
    title: str
    date: str
    severity_score: int = Field(ge=1, le=10)
    summary: str
    affected_domains: list[DomainImpact] = []


# ── Client & Portfolio Models ────────────────────────────────────────────────


class ClientHolding(BaseModel):
    ticker: str
    asset_name: str
    domain: str
    asset_class: AssetClass
    market_value: float
    weight_pct: float
    cost_basis: float
    quantity: float


class FundSectorBreakdown(BaseModel):
    sector: str
    allocation_pct: float


class FundHolding(BaseModel):
    ticker: str
    asset_name: str
    asset_class: AssetClass = AssetClass.EQUITY
    market_value: float
    weight_pct: float
    cost_basis: float
    quantity: float
    sector_breakdown: list[FundSectorBreakdown] = []


class ClientProfile(BaseModel):
    client_id: str
    client_name: str
    total_portfolio_value: float
    risk_profile: RiskProfile
    age: Optional[int] = None
    investment_goal: InvestmentGoal = InvestmentGoal.BALANCED
    benchmark: str = "S&P 500"


class ClientPortfolio(BaseModel):
    profile: ClientProfile
    holdings: list[ClientHolding] = []
    fund_holdings: list[FundHolding] = []


# ── Screener Output ──────────────────────────────────────────────────────────


class SectorWeight(BaseModel):
    domain: str
    weight: float


class ScreenedClient(BaseModel):
    client_id: str
    client_name: str
    total_portfolio_value: float
    risk_profile: RiskProfile
    age: Optional[int] = None
    major_sectors: list[SectorWeight] = []
    exposure_pct: float
    overlapping_domains: list[str] = []


# ── Market Data ──────────────────────────────────────────────────────────────


class ScenarioPriceMoves(BaseModel):
    """Price moves per domain for a single scenario."""
    mild: dict[str, float] = {}
    moderate: dict[str, float] = {}
    severe: dict[str, float] = {}


# ── Impact Card (per-client output of Impact Evaluator) ──────────────────────


class ScenarioResult(BaseModel):
    etf_base_move_pct: float = 0.0
    scenario_multiplier: float = 0.0
    direct_impact_usd: float = 0.0
    indirect_impact_usd: float = 0.0
    hedge_offset_usd: float = 0.0
    currency_impact_usd: float = 0.0  # P4: FX drag/boost on international holdings
    net_impact_usd: float = 0.0
    net_impact_pct: float = 0.0
    vix_level: Optional[float] = None  # P2: current VIX at time of assessment
    vix_factor: Optional[float] = None  # P2: multiplier applied to contagion


class ExposureBlock(BaseModel):
    exposed_value: float = 0.0
    exposure_pct: float = 0.0
    exposed_domains: list[str] = []


class SeverityBlock(BaseModel):
    label: Severity = Severity.LOW
    severity_ratio: float = 0.0
    threshold_used: float = 0.0
    based_on_scenario: str = "moderate"
    override_reason: Optional[str] = None


class AllocationDrift(BaseModel):
    drift: dict[str, float] = {}
    max_drift_pct: float = 0.0
    rebalancing_needed: bool = False


class HiddenConcentration(BaseModel):
    """P1: Stock-level overlap detected across multiple funds."""
    stock: str
    effective_weight_pct: float  # combined weight across all funds
    funds_holding: list[str] = []


class ConcentrationBlock(BaseModel):
    flags: list[str] = []
    concentration_risk: bool = False
    hidden_concentration: list[HiddenConcentration] = []  # P1


class DeepLossPosition(BaseModel):
    asset_name: str
    post_event_value: float
    unrealised_gl_pct: float


class SectorBenchmarkComparison(BaseModel):
    """P5: Client sector weight vs S&P 500 benchmark weight."""
    sector: str
    client_weight_pct: float
    benchmark_weight_pct: float
    over_under_pct: float  # positive = overweight


class TopHoldingImpact(BaseModel):
    """P6: Per-stock impact from top holdings within funds."""
    stock: str
    effective_weight_pct: float
    stock_move_pct: float
    impact_usd: float


class ImpactCard(BaseModel):
    client_id: str
    client_name: str
    age: Optional[int] = None
    risk_profile: RiskProfile
    total_portfolio_value: float
    portfolio_ytd_return: Optional[float] = None
    exposure: ExposureBlock = ExposureBlock()
    scenarios: dict[str, ScenarioResult] = {
        "mild": ScenarioResult(),
        "moderate": ScenarioResult(),
        "severe": ScenarioResult(),
    }
    severity: SeverityBlock = SeverityBlock()
    allocation: AllocationDrift = AllocationDrift()
    concentration: ConcentrationBlock = ConcentrationBlock()
    deep_loss_positions: list[DeepLossPosition] = []
    hedge_ratio: float = 0.0
    benchmark_return_pct: Optional[float] = None  # P3: SPY/benchmark return over event period
    relative_performance_pct: Optional[float] = None  # P3: alpha = client - benchmark
    sector_vs_benchmark: list[SectorBenchmarkComparison] = []  # P5
    top_holdings_impact: list[TopHoldingImpact] = []  # P6
    impact_narrative: Optional[str] = None
    recommended_action: Optional[str] = None


# ── CIA Report (final output) ────────────────────────────────────────────────


class PortfolioImpactSummary(BaseModel):
    clients_affected: int = 0
    critical: int = 0
    high: int = 0
    medium: int = 0
    low: int = 0
    total_estimated_loss: float = 0.0
    total_exposure_aum: float = 0.0
    avg_loss_pct: float = 0.0


class CIAReport(BaseModel):
    event_id: str
    event_title: str
    event_date: str
    event_severity: Severity = Severity.MEDIUM
    affected_domains: list[DomainImpact] = []
    summary: str = ""  # raw event summary
    portfolio_impact_narrative: str = ""  # LLM-generated paragraph on portfolio-wide impact
    portfolio_impact: PortfolioImpactSummary = PortfolioImpactSummary()
    clients: list[ImpactCard] = []
    emails: list["EmailContent"] = []  # populated by Mail Dispatcher if severity warrants
    generated_at: Optional[str] = None


# ── Email Output ─────────────────────────────────────────────────────────────


class EmailContent(BaseModel):
    client_id: str
    client_name: str
    subject: str
    body: str
    severity: Severity = Severity.MEDIUM
