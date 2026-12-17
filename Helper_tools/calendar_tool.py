"""
Helper tool: get_calendar_events

Fetches Google Calendar events for a given date range.
Reuses the same OAuth token pattern already established in meeting_prep/router.py
(tokens stored in GCP Secret Manager under calendar-token-{uid}).

Entry point for executor:  Helper_tools.calendar_tool.get_calendar_events
"""

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

logger = logging.getLogger(__name__)

_PROJECT = os.getenv("GCP_PROJECT_ID", "agentic-wealthadvisor")


def _sm_client():
    from google.cloud import secretmanager
    return secretmanager.SecretManagerServiceClient()


def _get_secret(name: str) -> str:
    path = f"projects/{_PROJECT}/secrets/{name}/versions/latest"
    return _sm_client().access_secret_version(request={"name": path}).payload.data.decode()


def _load_calendar_token(uid: str) -> Optional[dict]:
    try:
        return json.loads(_get_secret(f"calendar-token-{uid}"))
    except Exception:
        return None


def _build_calendar_service(uid: str):
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    token_data = _load_calendar_token(uid)
    if not token_data:
        return None

    creds_raw = _get_secret("google-oauth-credentials")
    web = json.loads(creds_raw).get("web", json.loads(creds_raw))

    creds = Credentials(
        token=token_data.get("access_token"),
        refresh_token=token_data.get("refresh_token"),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=web["client_id"],
        client_secret=web["client_secret"],
        scopes=["https://www.googleapis.com/auth/calendar.readonly"],
    )
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())

    return build("calendar", "v3", credentials=creds)


async def get_calendar_events(
    uid: str,
    day_offset: int = 0,
    num_days: int = 1,
    max_results: int = 50,
) -> dict:
    """
    Fetch Google Calendar events for a user.

    Args:
        uid:         Firebase user ID — used to load the stored OAuth token.
        day_offset:  Days from today to start (0 = today, 1 = tomorrow).
        num_days:    Number of days to fetch.
        max_results: Max events to return.

    Returns:
        { "events": [ ...Google Calendar event objects... ] }
    """
    import asyncio

    def _fetch():
        service = _build_calendar_service(uid)
        if service is None:
            return {"events": [], "error": "no_token", "message": "Calendar not connected for this user"}

        now = datetime.now(timezone.utc)
        time_min = (now + timedelta(days=day_offset)).replace(hour=0, minute=0, second=0, microsecond=0)
        time_max = time_min + timedelta(days=num_days)

        result = (
            service.events()
            .list(
                calendarId="primary",
                timeMin=time_min.isoformat(),
                timeMax=time_max.isoformat(),
                singleEvents=True,
                orderBy="startTime",
                maxResults=max_results,
            )
            .execute()
        )
        return {"events": result.get("items", [])}

    try:
        return await asyncio.to_thread(_fetch)
    except Exception as e:
        logger.error("get_calendar_events failed for uid=%s: %s", uid, e)
        return {"events": [], "error": "fetch_failed", "message": str(e)}
