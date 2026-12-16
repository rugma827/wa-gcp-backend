"""seed_aspect_types.py — Create all 5 custom aspect types for wealth-advisor catalog.

Aspect types created:
  1. scenario-rule       → applied to 15 documents/rules/* entries
  2. business-concept    → applied to 7  documents/domain/* entries
  3. table-contract      → applied to 21 BQ table entries
  4. firestore-binding   → applied to 11 BQ source table entries (Firestore-synced)
  5. lineage-step        → applied to 4  documents/lineage/* entries

Idempotent — skips creation if aspect type already exists.
Run from project root:
  python scripts/seed_aspect_types.py
"""

import logging
import os
import time
from pathlib import Path

os.environ.setdefault(
    'GOOGLE_APPLICATION_CREDENTIALS',
    str(Path(__file__).parent.parent / 'agentic-wealthadvisor-9e4f503e15c0.json')
)

import requests
import google.auth
import google.auth.transport.requests

logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
log = logging.getLogger(__name__)

PROJECT  = 'agentic-wealthadvisor'
LOCATION = 'global'
BASE_URL = f'https://dataplex.googleapis.com/v1/projects/{PROJECT}/locations/{LOCATION}'


def _token() -> str:
    creds, _ = google.auth.default(scopes=['https://www.googleapis.com/auth/cloud-platform'])
    creds.refresh(google.auth.transport.requests.Request())
    return creds.token


def _headers() -> dict:
    return {'Authorization': f'Bearer {_token()}', 'Content-Type': 'application/json'}


def _field(name: str, index: int, ftype: str) -> dict:
    return {'name': name, 'index': index, 'type': ftype}


def _wait_operation(op_name: str) -> bool:
    """Poll a long-running operation until done. Returns True on success."""
    for _ in range(10):
        time.sleep(2)
        r = requests.get(f'https://dataplex.googleapis.com/v1/{op_name}', headers=_headers())
        data = r.json()
        if data.get('done'):
            if 'error' in data:
                log.error('Operation failed: %s', data['error'])
                return False
            return True
    log.error('Operation timed out: %s', op_name)
    return False


def create_aspect_type(aspect_type_id: str, description: str, fields: list[dict]) -> None:
    """Create an aspect type. Skips if already exists."""
    # Check if exists
    r = requests.get(
        f'{BASE_URL}/aspectTypes/{aspect_type_id}',
        headers=_headers()
    )
    if r.status_code == 200:
        log.info('SKIP     %s (already exists)', aspect_type_id)
        return

    body = {
        'description': description,
        'metadataTemplate': {
            'name': f'{aspect_type_id}-schema',
            'type': 'record',
            'recordFields': fields,
        }
    }
    r = requests.post(
        f'{BASE_URL}/aspectTypes?aspectTypeId={aspect_type_id}',
        headers=_headers(),
        json=body
    )
    if r.status_code not in (200, 201):
        log.error('FAILED   %s: %s', aspect_type_id, r.text[:300])
        return

    op_name = r.json().get('name', '')
    if op_name and _wait_operation(op_name):
        log.info('CREATED  %s', aspect_type_id)
    else:
        log.error('FAILED   %s: operation did not complete', aspect_type_id)


# ── Aspect type definitions ───────────────────────────────────────────────────

ASPECT_TYPES = [
    (
        'scenario-rule',
        'Risk scenario rule metadata — weights, thresholds, actions for each evaluation scenario.',
        [
            _field('scenario_id',             1, 'string'),
            _field('weight',                  2, 'double'),
            _field('threshold_value',         3, 'double'),
            _field('threshold_direction',     4, 'string'),  # above / below / equals
            _field('action_id',               5, 'string'),
            _field('signal_unit',             6, 'string'),  # %, days, z-score, score, count, bool
            _field('detection_logic_summary', 7, 'string'),
            _field('tier_contribution',       8, 'string'),  # CRITICAL / HIGH / MEDIUM / LOW
            _field('pre_compute_type',        9, 'string'),  # sql / market_simulation / none
            _field('requires_min_events',    10, 'double'),  # double because no int type
        ]
    ),
    (
        'business-concept',
        'Business domain concept — policies, formulas, thresholds, models used by agents.',
        [
            _field('concept_type', 1, 'string'),  # policy / formula / threshold / model
            _field('applies_to',   2, 'string'),  # comma-separated table names
            _field('version',      3, 'string'),
            _field('owner_team',   4, 'string'),
            _field('content',      5, 'string'),  # the actual definition
        ]
    ),
    (
        'table-contract',
        'BQ table contract — layer, ownership, refresh cadence, primary key for each table.',
        [
            _field('layer',              1, 'string'),  # raw / computed / seed
            _field('refresh_source',     2, 'string'),  # e.g. firestore/wm_crm, agent/action_agent
            _field('refresh_frequency',  3, 'string'),  # e.g. 6h, per-run, on-demand
            _field('pk_column',          4, 'string'),  # e.g. client_id, holding_id
            _field('owned_by',           5, 'string'),  # data_agent / action_agent / seed_scenarios
            _field('truncated_on_reset', 6, 'bool'),
        ]
    ),
    (
        'firestore-binding',
        'Firestore-to-BQ sync binding — collection, filter, merge key, dependencies.',
        [
            _field('fs_collection', 1, 'string'),   # wm_crm / wm_custodian / wm_kyc / wm_planning
            _field('fs_pk_filter',  2, 'string'),   # CLIENT / HOLDING / INTERACTION etc.
            _field('merge_key',     3, 'string'),   # BQ primary key column
            _field('depends_on',    4, 'string'),   # comma-separated node_labels
        ]
    ),
    (
        'lineage-step',
        'Data lineage step — source tables, target tables, transform agent, trigger.',
        [
            _field('source_entries',       1, 'string'),  # comma-separated entry names
            _field('target_entries',       2, 'string'),  # comma-separated entry names
            _field('transform_agent',      3, 'string'),
            _field('trigger',              4, 'string'),  # scheduled / on-demand / per-run
            _field('freshness_sla_hours',  5, 'double'),
        ]
    ),
]


def main() -> None:
    log.info('Creating %d aspect types in project %s', len(ASPECT_TYPES), PROJECT)
    for aspect_type_id, description, fields in ASPECT_TYPES:
        create_aspect_type(aspect_type_id, description, fields)
    log.info('Done.')


if __name__ == '__main__':
    main()
