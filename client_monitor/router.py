import asyncio
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException

from client_monitor.models import MonitorResponse, ResetResponse, GraphData
from client_monitor.orchestrator import (
    run_monitor, run_reset, reset_firestore, _build_graph_data, inject_demo_data,
)
from client_monitor.seed.seed_enrichment import run_enrichment
from client_monitor.agents.data_agent import run_data_agent
from client_monitor.seed.seed_scenarios import seed_scenarios
from client_monitor.seed.seed_sync_map import seed_sync_map

logger = logging.getLogger(__name__)

RUN_DATE  = "2026-07-17"
DEMO_DATE = "2026-07-18"

router = APIRouter(prefix="/monitor", tags=["Client Monitor"])


@router.post("/seed")
async def seed():
    """Seed EvaluationScenario rows and DataSourceMap rows into BQ."""
    try:
        scenarios   = await asyncio.to_thread(seed_scenarios)
        datasources = await asyncio.to_thread(seed_sync_map)
        return {"status": "seeded", "scenarios": scenarios, "datasource_maps": datasources}
    except Exception as e:
        logger.error("Seed failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Seed failed")


@router.post("/reset", response_model=ResetResponse)
async def reset():
    """Reset Firestore wm_* collections to baseline and wipe computed BQ tables."""
    return await run_reset()


@router.post("/sync", response_model=ResetResponse)
async def sync():
    """Reload Firestore from JSON files and force-sync to BQ. Does NOT wipe computed tables."""
    await asyncio.to_thread(reset_firestore)
    summary = await asyncio.to_thread(run_data_agent, True)  # force=True
    synced = sum(v for v in summary.values() if v > 0)
    await asyncio.to_thread(run_enrichment)
    return ResetResponse(status="synced", nodes_deleted=0, nodes_synced=synced)


@router.post("/enrich")
async def enrich():
    """Enrich BQ tables with rebalancing + meeting-prep fields from cia_* tables."""
    try:
        summary = await asyncio.to_thread(run_enrichment)
        return {"status": "enriched", **summary}
    except Exception as e:
        logger.error("Enrichment failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Enrichment failed")


@router.post("/data-sync", response_model=ResetResponse)
async def data_sync():
    """Trigger DataAgent to sync stale Firestore nodes → BQ on demand."""
    try:
        summary = await asyncio.to_thread(run_data_agent)
        synced = sum(v for v in summary.values() if v > 0)
        return ResetResponse(status="synced", nodes_deleted=0, nodes_synced=synced)
    except Exception as e:
        logger.error("DataAgent sync failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="DataAgent sync failed")


@router.post("/run", response_model=MonitorResponse)
async def run():
    """Run monitor — DataAgent syncs stale nodes, ActionAgent detects risks."""
    return await run_monitor(RUN_DATE, is_demo=False)


@router.post("/run-demo", response_model=MonitorResponse)
async def run_demo():
    """Inject Marcus demo data, force-sync Firestore → BQ, run monitor (no market scenarios)."""
    from client_monitor.tools.bq_tool import bq_write
    from client_monitor.tools.cs_tool import _cs_table, execute_bq_query

    await asyncio.to_thread(inject_demo_data)
    from client_monitor.config import SKIP_DATA_SYNC
    if not SKIP_DATA_SYNC():
        await asyncio.to_thread(run_data_agent, True)  # force=True

    # Clear any market layer left from a prior CIA sync run
    me_tbl = _cs_table("market_event")
    has_market = await asyncio.to_thread(
        execute_bq_query, f"SELECT COUNT(*) AS c FROM {me_tbl}"
    )
    if has_market and has_market[0].get("c", 0) > 0:
        from client_monitor.tools.bq_tool import get_bq_client
        from client_monitor.config import GCP_PROJECT_ID, BQ_DATASET
        bq = get_bq_client()
        for tbl_name in ["simulation_result", "market_impact", "goal_impact_assessment", "market_event"]:
            full_tbl = f"{GCP_PROJECT_ID}.{BQ_DATASET}.{tbl_name}"
            await asyncio.to_thread(lambda t=full_tbl: bq.query(f"TRUNCATE TABLE `{t}`").result())
        risk_tbl = _cs_table("risk")
        await asyncio.to_thread(
            bq_write,
            f"UPDATE {risk_tbl} SET status = 'MITIGATED' "
            f"WHERE type IN ('market_exposure_risk', 'goal_at_risk', 'concentration_risk')"
        )

    # Pre-mitigate all OPEN risks so stale nodes from prior same-date runs don't persist
    risk_tbl = _cs_table("risk")
    await asyncio.to_thread(bq_write, f"UPDATE {risk_tbl} SET status = 'MITIGATED' WHERE status = 'OPEN'")

    return await run_monitor(DEMO_DATE, is_demo=True, skip_market=True, skip_data_sync=True)


@router.get("/graph/{client_id}", response_model=GraphData)
async def get_graph(client_id: str):
    """Returns current graph snapshot for a client (before state)."""
    try:
        return _build_graph_data(client_id=client_id, is_demo=False)
    except Exception as e:
        logger.error("_build_graph_data failed for %s: %s", client_id, e, exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/graph/{client_id}/demo", response_model=GraphData)
async def get_graph_demo(client_id: str):
    """Returns graph snapshot with is_demo=True for a client (after state)."""
    try:
        return _build_graph_data(client_id=client_id, is_demo=True)
    except Exception as e:
        logger.error("_build_graph_data failed (demo) for %s: %s", client_id, e, exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/has-market-events")
async def has_market_events():
    """Check Firestore cia_graph_events for today's market event.

    available is true only when CIA wrote a record today (run_date == today).
    """
    from client_monitor.config import SKIP_MARKET_EVENTS
    if SKIP_MARKET_EVENTS():
        return {"available": False, "event_count": 0, "cia_event_date": None,
                "graph_event_date": None, "synced_to_graph": False}
    try:
        from client_monitor.tools.bq_tool import get_firestore
        from client_monitor.config import FS_CIA_GRAPH_EVENTS
        from client_monitor.tools.cs_tool import _cs_table, execute_bq_query

        fs = get_firestore()
        docs = list(
            fs.collection(FS_CIA_GRAPH_EVENTS).where("pk", "==", "MARKET_EVENT").stream()
        )
        items = [d.to_dict() for d in docs]

        cia_event_date = None
        run_date = None
        if items:
            dates     = [str(i.get("event_date", "")) for i in items if i.get("event_date")]
            run_dates = [str(i.get("run_date", ""))   for i in items if i.get("run_date")]
            cia_event_date = max(dates)     if dates     else None
            run_date       = max(run_dates) if run_dates else None

        today_real     = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        available_today = bool(run_date and run_date == today_real)

        me_tbl = _cs_table("market_event")
        me_rows = await asyncio.to_thread(
            execute_bq_query,
            f"SELECT event_date FROM {me_tbl} WHERE state = 'ACTIVE' ORDER BY event_date DESC LIMIT 1"
        )
        graph_event_date = str(me_rows[0]["event_date"]) if me_rows and "error" not in me_rows[0] else None
        synced_to_graph  = bool(available_today and graph_event_date and cia_event_date == graph_event_date)

        return {
            "available":        available_today,
            "event_count":      len(items) if available_today else 0,
            "cia_event_date":   cia_event_date if available_today else None,
            "graph_event_date": graph_event_date,
            "synced_to_graph":  synced_to_graph,
        }
    except Exception as e:
        logger.warning("has-market-events check failed: %s", e)
        return {"available": False, "event_count": 0, "cia_event_date": None,
                "graph_event_date": None, "synced_to_graph": False}


@router.post("/clear-market-events")
async def clear_market_events():
    """Remove all market event rows from BQ and mitigate their Risk rows."""
    try:
        from client_monitor.tools.bq_tool import bq_write
        from client_monitor.tools.cs_tool import _cs_table, execute_bq_query
        from client_monitor.agents.action_agent import _write_client_state

        from client_monitor.tools.bq_tool import get_bq_client
        from client_monitor.config import GCP_PROJECT_ID, BQ_DATASET

        risk_tbl = _cs_table("risk")
        await asyncio.to_thread(
            bq_write,
            f"UPDATE {risk_tbl} SET status = 'MITIGATED' "
            f"WHERE type IN ('market_exposure_risk', 'goal_at_risk', 'concentration_risk')"
        )
        # Streaming buffer blocks DELETE — use truncate via BQ client instead
        bq = get_bq_client()
        for tbl_name in ["simulation_result", "market_impact", "goal_impact_assessment", "market_event"]:
            full_tbl = f"{GCP_PROJECT_ID}.{BQ_DATASET}.{tbl_name}"
            await asyncio.to_thread(
                lambda t=full_tbl: bq.query(f"TRUNCATE TABLE `{t}`").result()
            )

        c_tbl = _cs_table("client")
        clients = await asyncio.to_thread(execute_bq_query, f"SELECT client_id FROM {c_tbl}")
        for row in clients:
            if "error" not in row:
                await asyncio.to_thread(_write_client_state, row["client_id"], DEMO_DATE)

        return {"status": "cleared", "clients_updated": len(clients)}
    except Exception as e:
        logger.error("clear-market-events failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Clear market events failed")


@router.post("/sync-market-events", response_model=MonitorResponse)
async def sync_market_events():
    """Sync CIA market events from Firestore to BQ, run market scenarios, return updated board."""
    from client_monitor.config import SKIP_MARKET_EVENTS
    if SKIP_MARKET_EVENTS():
        logger.info("sync-market-events: skipped (SKIP_MARKET_EVENTS=true)")
        return await run_monitor(DEMO_DATE, is_demo=True, skip_data_sync=True)
    try:
        from client_monitor.agents.market_event_agent import sync_market_events as _sync
        today   = DEMO_DATE
        summary = await asyncio.to_thread(_sync, today)
        logger.info("sync-market-events: %s", summary)
        return await run_monitor(today, is_demo=True, skip_data_sync=True)
    except Exception as e:
        logger.error("sync-market-events failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Market event sync failed")
