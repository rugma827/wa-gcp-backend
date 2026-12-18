"""wa-backend — GCP-native FastAPI backend for Wealth Advisor.

Modules mounted:
  /registry/*           — Tool registry
  /composer/*           — Agent Composer (plan / approve / run)
  /meeting-prep/*       — Meeting Prep (MCP client → wa-mcp)
  /assist/*             — Assist
  /client-report/*      — Client Report
  /client-monitor/*     — Client Monitor (Priority Queue)
  /market-research/*    — Market Research
  /client-impact/*      — Client Impact Assessment
  /portfolio-rebalance/ — Portfolio Rebalance
  /morning-notes/*      — Morning Notes
"""

import logging
import os
import sys
from contextlib import asynccontextmanager

from dotenv import load_dotenv

load_dotenv(override=True)

logging.basicConfig(level=logging.INFO, stream=sys.stdout)

from fastapi import FastAPI, Request
from fastapi.exceptions import HTTPException
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

_IS_PROD = os.getenv("ENV", "development").lower() == "production"

_ALLOWED_ORIGINS = [
    o.strip()
    for o in os.getenv("ALLOWED_ORIGINS", "http://localhost:5173").split(",")
    if o.strip()
]

# Allow file:// origin (browsers send "null") in non-production for the test HTML client
if not _IS_PROD:
    _ALLOWED_ORIGINS.append("null")

_CORS_METHODS = "GET, POST, PUT, DELETE, OPTIONS, PATCH"
_CORS_HEADERS = "Authorization, Content-Type, X-Requested-With, X-Session-ID"


# ── CORS middleware ───────────────────────────────────────────────────────────

class CORSMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        origin = request.headers.get("origin", "")
        if request.method == "OPTIONS":
            if origin in _ALLOWED_ORIGINS:
                return JSONResponse(
                    status_code=200,
                    content={},
                    headers={
                        "Access-Control-Allow-Origin": origin,
                        "Access-Control-Allow-Methods": _CORS_METHODS,
                        "Access-Control-Allow-Headers": _CORS_HEADERS,
                        "Access-Control-Max-Age": "86400",
                    },
                )
            return JSONResponse(status_code=403, content={"detail": "CORS forbidden"})
        response = await call_next(request)
        if origin in _ALLOWED_ORIGINS:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Methods"] = _CORS_METHODS
            response.headers["Access-Control-Allow-Headers"] = _CORS_HEADERS
        return response


# ── Security headers ──────────────────────────────────────────────────────────

class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Server"] = "WealthAdvisory"
        if _IS_PROD:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response


# ── App ───────────────────────────────────────────────────────────────────────

from morning_notes.router import start_scheduler as mn_start, stop_scheduler as mn_stop

@asynccontextmanager
async def lifespan(app: FastAPI):
    mn_start()
    yield
    mn_stop()


app = FastAPI(
    title="wa-backend — Wealth Advisor GCP Backend",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None if _IS_PROD else "/docs",
    redoc_url=None if _IS_PROD else "/redoc",
    openapi_url=None if _IS_PROD else "/openapi.json",
)

app.add_middleware(CORSMiddleware)
app.add_middleware(SecurityHeadersMiddleware)


# ── Exception handlers ────────────────────────────────────────────────────────

@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    safe = exc.detail if exc.status_code < 500 else "An error occurred"
    return JSONResponse(status_code=exc.status_code, content={"detail": safe})


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    logging.getLogger(__name__).error("Unhandled exception: %s", exc, exc_info=True)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


# ── Routers ───────────────────────────────────────────────────────────────────

from registry.router import router as registry_router
from composer.router import router as composer_router
from meeting_prep.router import router as meeting_prep_router
from assist.router import router as assist_router
from client_report.router import router as client_report_router
from client_monitor.router import router as client_monitor_router
from market_research.router import router as market_research_router
from client_impact.router import router as client_impact_router
from portfolio_rebalance.router import router as portfolio_rebalance_router
from morning_notes.router import router as morning_notes_router

app.include_router(registry_router)
app.include_router(composer_router)
app.include_router(meeting_prep_router)
app.include_router(assist_router)
app.include_router(client_report_router)
app.include_router(client_monitor_router)
app.include_router(market_research_router)
app.include_router(client_impact_router)
app.include_router(portfolio_rebalance_router)
app.include_router(morning_notes_router)


# ── Health ────────────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    return {
        "status": "healthy",
        "service": "wa-backend",
        "modules": ["registry", "composer", "meeting_prep", "assist", "client_report", "client_monitor", "market_research", "client_impact", "portfolio_rebalance", "morning_notes"],
    }


# ── Market Ticker ─────────────────────────────────────────────────────────────

_ticker_cache: dict = {}

@app.get("/market-ticker")
async def market_ticker():
    """Return S&P 500 price/change, total AUM and client count."""
    import asyncio, time
    from datetime import datetime, timezone

    now = time.time()
    # Cache for 15 minutes
    if _ticker_cache.get("ts") and now - _ticker_cache["ts"] < 900:
        return _ticker_cache["data"]

    result: dict = {}

    # S&P 500 via yfinance
    try:
        import yfinance as yf
        spx = await asyncio.to_thread(lambda: yf.Ticker("^GSPC").fast_info)
        result["sp500"] = {
            "value": round(spx.last_price, 2),
            "change_pct": round((spx.last_price / spx.previous_close - 1) * 100, 2),
        }
    except Exception as e:
        logging.getLogger(__name__).warning("S&P ticker fetch failed: %s", e)
        result["sp500"] = None

    # AUM + client count from BQ
    try:
        from google.cloud import bigquery
        bq = bigquery.Client(project=os.getenv("GCP_PROJECT_ID", "agentic-wealthadvisor"))
        dataset = os.getenv("BQ_DATASET", "wealth_advisor")
        rows = list(bq.query(
            f"SELECT COUNT(*) AS cnt, SUM(net_worth) AS total_aum "
            f"FROM `{bq.project}.{dataset}.client`"
        ).result())
        if rows:
            result["aum"] = float(rows[0]["total_aum"] or 0)
            result["clients"] = int(rows[0]["cnt"] or 0)
    except Exception as e:
        logging.getLogger(__name__).warning("BQ AUM fetch failed: %s", e)

    _ticker_cache["ts"] = now
    _ticker_cache["data"] = result
    return result


# ── Entrypoint ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=not _IS_PROD, server_header=False)
