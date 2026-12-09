"""
Holdings Agent - Step 4: Holdings detail table
Uses PriceCache for QTD returns (same data already fetched by performance agent).
MCP used only for company profiles, fetched concurrently.
"""
import asyncio
from typing import Dict
from datetime import date
from client_report.tools.mcp_tools import MCPTools
from client_report.functions.performance import PriceCache, get_quarter_dates


class HoldingsAgent:
    """Step 4: Holdings Detail"""

    async def execute(self, state_data: Dict) -> Dict:
        try:
            holdings = state_data.get("holdings", [])
            period = state_data.get("period", {})

            if isinstance(period, dict):
                start_date = period.get("start_date", "2025-10-01")
                end_date = period.get("end_date", "2025-12-31")
            else:
                import re
                m = re.match(r'Q(\d)[\-_]?(\d{4})', str(period))
                if m:
                    start_date, end_date = get_quarter_dates(year=int(m.group(2)), quarter=int(m.group(1)))
                else:
                    start_date, end_date = "2025-10-01", "2025-12-31"

            tickers = list(set(h["ticker"] for h in holdings))

            # Reuse PriceCache from PerformanceAgent when available
            cache = state_data.get("_price_cache")
            if cache is None:
                cache = PriceCache()
                cache.fetch(tickers, start_date, end_date)
                print(f"[HOLDINGS] Built new PriceCache for {len(tickers)} tickers")
            else:
                print(f"[HOLDINGS] Reusing PriceCache from PerformanceAgent")

            # Fetch company profiles concurrently (profiles need .info — can't come from price cache)
            profiles = {}
            try:
                async with MCPTools() as mcp:
                    profile_tasks = {t: mcp.get_company_profile(t) for t in tickers}
                    results = await asyncio.gather(*profile_tasks.values(), return_exceptions=True)
                    for ticker, res in zip(profile_tasks.keys(), results):
                        profiles[ticker] = res if isinstance(res, dict) else {}
            except Exception as e:
                print(f"[HOLDINGS] MCP unavailable for profiles: {e}")

            holdings_table = []
            total_value = 0

            for holding in holdings:
                ticker = holding["ticker"]
                shares = holding["shares"]

                # Price from cache end-of-period (no extra network call)
                price = cache.get_price_at(ticker, end_date) or 0
                value = shares * price
                total_value += value

                # QTD return from cache
                sp = cache.get_price_at(ticker, start_date)
                ep = cache.get_price_at(ticker, end_date)
                qtd_return = round((ep - sp) / sp * 100, 2) if sp and ep and sp > 0 else 0

                profile = profiles.get(ticker, {})
                holdings_table.append({
                    "security": ticker,
                    "name": profile.get("name", ticker),
                    "asset_class": profile.get("sector", "Unknown"),
                    "shares": shares,
                    "price": price,
                    "value": value,
                    "qtd_return": qtd_return,
                })

            for h in holdings_table:
                h["percentage"] = (h["value"] / total_value * 100) if total_value > 0 else 0

            holdings_table.sort(key=lambda x: x["value"], reverse=True)

            return {
                "status": "complete",
                "section": "holdings_detail",
                "holdings_table": holdings_table,
                "total_value": total_value,
                "total_positions": len(holdings_table),
            }

        except Exception as e:
            import traceback
            return {
                "status": "error",
                "error": f"{str(e)}\n{traceback.format_exc()}",
            }
