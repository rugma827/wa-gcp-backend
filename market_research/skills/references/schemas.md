# Schemas Reference

Additional table formats not shown in main skill files.

## M&A Transaction Table

| Acquirer | Target | Date | Deal Value | Multiple | Rationale |
|----------|--------|------|------------|----------|-----------|
| Company A | Company B | MMM YYYY | $X.XB | X.Xx EV/Rev | [Strategic logic] |

State multiple methodology: "X.Xx EV/Revenue" or "X.Xx EV/EBITDA"

## Scenario Analysis Table

| Scenario | Probability | Valuation | Key Assumptions |
|----------|-------------|-----------|-----------------|
| Bull | XX% | $XXB | [Specific, quantified] |
| Base | XX% | $XXB | [Specific, quantified] |
| Bear | XX% | $XXB | [Specific, quantified] |

## Comps Spread Table

| Ticker | Company | EV/Rev | EV/EBITDA | P/E | Rev Growth % | EBITDA Margin % |
|--------|---------|--------|-----------|-----|--------------|-----------------|
| TICK | Name | X.Xx | X.Xx | X.Xx | X.X% | X.X% |
| **Median** | | X.Xx | X.Xx | X.Xx | X.X% | X.X% |
| **75th %** | | X.Xx | X.Xx | X.Xx | X.X% | X.X% |
| **25th %** | | X.Xx | X.Xx | X.Xx | X.X% | X.X% |

## Ideas Shortlist Format

**[TICKER] — [Company Name]**
- Thesis: [One-line, specific, actionable]
- Key metrics: [2-3 numbers from comps]
- Risks: [1-2 specific reasons this could be wrong]

## Slide Structure

```
┌─────────────────────────────────────────────────────────────┐
│ [Insight headline, not topic]                               │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│                     [Main Content]                          │
│                                                             │
├─────────────────────────────────────────────────────────────┤
│ Source: [Citation] ([Date])                                 │
└─────────────────────────────────────────────────────────────┘
```

Slide titles state insights, not topics:
- ✅ "Supply gap widens as AI capex accelerates 3x"
- ❌ "Sector Overview"
- ✅ "Equinix trades at 50% premium on interconnection moat"
- ❌ "Valuation Comparison"
