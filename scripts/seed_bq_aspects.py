"""seed_bq_aspects.py — Patch table-contract and firestore-binding aspects onto
the 21 BQ table entries in client-monitoring-cs.

table-contract  → all 21 BQ entries  (layer, pk_column, owned_by, refresh_source, etc.)
firestore-binding → 11 source tables  (fs_collection, fs_pk_filter, merge_key, depends_on)

Idempotent — safe to re-run.
Run from project root:
  python scripts/seed_bq_aspects.py
"""

import logging
import os
from pathlib import Path

os.environ.setdefault(
    'GOOGLE_APPLICATION_CREDENTIALS',
    str(Path(__file__).parent.parent / 'agentic-wealthadvisor-9e4f503e15c0.json')
)

from google.cloud import dataplex_v1
from google.cloud.dataplex_v1 import Aspect, Entry
from google.protobuf import struct_pb2, field_mask_pb2

logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
log = logging.getLogger(__name__)

PROJECT  = 'agentic-wealthadvisor'
LOCATION = 'us-west1'
CS_EG    = 'client-monitoring-cs'
EG_NAME  = f'projects/{PROJECT}/locations/{LOCATION}/entryGroups/{CS_EG}'

AT_CONTRACT = f'projects/{PROJECT}/locations/global/aspectTypes/table-contract'
AT_BINDING  = f'projects/{PROJECT}/locations/global/aspectTypes/firestore-binding'
AK_CONTRACT = f'{PROJECT}.global.table-contract'
AK_BINDING  = f'{PROJECT}.global.firestore-binding'

BQ_ENTRY_PREFIX = f'assets/bigquery/{PROJECT}/wealth_advisor/'

catalog = dataplex_v1.CatalogServiceClient()


def _aspect(aspect_type: str, data: dict) -> Aspect:
    s = struct_pb2.Struct()
    s.update(data)
    return Aspect(aspect_type=aspect_type, data=s)


def patch_aspects(table: str, aspects: dict) -> None:
    entry_name = f'{EG_NAME}/entries/{BQ_ENTRY_PREFIX}{table}'
    try:
        catalog.update_entry(
            request=dataplex_v1.UpdateEntryRequest(
                entry=Entry(name=entry_name, aspects=aspects),
                update_mask=field_mask_pb2.FieldMask(paths=['aspects']),
                aspect_keys=list(aspects.keys()),
            )
        )
        log.info('PATCHED  %s', table)
    except Exception as e:
        log.error('FAILED   %s: %s', table, e)


# ── table-contract data (all 21 tables) ──────────────────────────────────────
# layer:             raw / computed / seed
# refresh_source:    where data comes from
# refresh_frequency: how often it refreshes
# pk_column:         primary key column
# owned_by:          which agent writes this table
# truncated_on_reset: whether /monitor/reset truncates this table

TABLE_CONTRACTS: list[tuple[str, dict]] = [
    # ── Raw source tables (13) ────────────────────────────────────────────────
    ('client', {
        'layer':              'raw',
        'refresh_source':     'firestore/wm_crm + firestore/wm_kyc',
        'refresh_frequency':  '6h',
        'pk_column':          'client_id',
        'owned_by':           'data_agent',
        'truncated_on_reset': False,
    }),
    ('account', {
        'layer':              'raw',
        'refresh_source':     'firestore/wm_crm',
        'refresh_frequency':  '6h',
        'pk_column':          'account_id',
        'owned_by':           'data_agent',
        'truncated_on_reset': False,
    }),
    ('holding', {
        'layer':              'raw',
        'refresh_source':     'firestore/wm_custodian',
        'refresh_frequency':  '6h',
        'pk_column':          'holding_id',
        'owned_by':           'data_agent',
        'truncated_on_reset': False,
    }),
    ('instrument', {
        'layer':              'raw',
        'refresh_source':     'firestore/wm_custodian',
        'refresh_frequency':  'on-demand',
        'pk_column':          'instrument_id',
        'owned_by':           'data_agent',
        'truncated_on_reset': False,
    }),
    ('interaction', {
        'layer':              'raw',
        'refresh_source':     'firestore/wm_crm',
        'refresh_frequency':  '6h',
        'pk_column':          'interaction_id',
        'owned_by':           'data_agent',
        'truncated_on_reset': False,
    }),
    ('decision', {
        'layer':              'raw',
        'refresh_source':     'firestore/wm_crm',
        'refresh_frequency':  '6h',
        'pk_column':          'decision_id',
        'owned_by':           'data_agent',
        'truncated_on_reset': False,
    }),
    ('investment_objective', {
        'layer':              'raw',
        'refresh_source':     'firestore/wm_planning',
        'refresh_frequency':  '6h',
        'pk_column':          'goal_id',
        'owned_by':           'data_agent',
        'truncated_on_reset': False,
    }),
    ('investment_policy_statement', {
        'layer':              'raw',
        'refresh_source':     'firestore/wm_planning',
        'refresh_frequency':  '6h',
        'pk_column':          'ips_id',
        'owned_by':           'data_agent',
        'truncated_on_reset': False,
    }),
    ('life_event', {
        'layer':              'raw',
        'refresh_source':     'firestore/wm_planning',
        'refresh_frequency':  '6h',
        'pk_column':          'event_id',
        'owned_by':           'data_agent',
        'truncated_on_reset': False,
    }),
    ('life_context', {
        'layer':              'raw',
        'refresh_source':     'firestore/wm_planning',
        'refresh_frequency':  '6h',
        'pk_column':          'context_id',
        'owned_by':           'data_agent',
        'truncated_on_reset': False,
    }),
    ('household', {
        'layer':              'raw',
        'refresh_source':     'firestore/wm_crm',
        'refresh_frequency':  '6h',
        'pk_column':          'household_id',
        'owned_by':           'data_agent',
        'truncated_on_reset': False,
    }),
    ('datasource_map', {
        'layer':              'seed',
        'refresh_source':     'seed_scenarios',
        'refresh_frequency':  'on-demand',
        'pk_column':          'node_label',
        'owned_by':           'seed_scenarios',
        'truncated_on_reset': False,
    }),
    ('evaluation_scenario', {
        'layer':              'seed',
        'refresh_source':     'seed_scenarios',
        'refresh_frequency':  'on-demand',
        'pk_column':          'scenario_id',
        'owned_by':           'seed_scenarios',
        'truncated_on_reset': False,
    }),
    # ── Computed tables (8) ───────────────────────────────────────────────────
    ('risk', {
        'layer':              'computed',
        'refresh_source':     'agent/action_agent',
        'refresh_frequency':  'per-run',
        'pk_column':          'risk_id',
        'owned_by':           'action_agent',
        'truncated_on_reset': True,
    }),
    ('action_execution', {
        'layer':              'computed',
        'refresh_source':     'agent/action_agent',
        'refresh_frequency':  'per-run',
        'pk_column':          'exec_id',
        'owned_by':           'action_agent',
        'truncated_on_reset': True,
    }),
    ('client_state', {
        'layer':              'computed',
        'refresh_source':     'agent/action_agent',
        'refresh_frequency':  'per-run',
        'pk_column':          'state_id',
        'owned_by':           'action_agent',
        'truncated_on_reset': True,
    }),
    ('behavioural_profile', {
        'layer':              'computed',
        'refresh_source':     'agent/action_agent',
        'refresh_frequency':  'per-run',
        'pk_column':          'profile_id',
        'owned_by':           'action_agent',
        'truncated_on_reset': True,
    }),
    ('market_event', {
        'layer':              'computed',
        'refresh_source':     'agent/market_event_agent',
        'refresh_frequency':  'per-run',
        'pk_column':          'event_id',
        'owned_by':           'market_event_agent',
        'truncated_on_reset': True,
    }),
    ('market_impact', {
        'layer':              'computed',
        'refresh_source':     'agent/market_event_agent',
        'refresh_frequency':  'per-run',
        'pk_column':          'impact_id',
        'owned_by':           'market_event_agent',
        'truncated_on_reset': True,
    }),
    ('simulation_result', {
        'layer':              'computed',
        'refresh_source':     'agent/market_event_agent',
        'refresh_frequency':  'per-run',
        'pk_column':          'simulation_id',
        'owned_by':           'market_event_agent',
        'truncated_on_reset': True,
    }),
    ('goal_impact_assessment', {
        'layer':              'computed',
        'refresh_source':     'agent/market_event_agent',
        'refresh_frequency':  'per-run',
        'pk_column':          'assessment_id',
        'owned_by':           'market_event_agent',
        'truncated_on_reset': True,
    }),
]


# ── firestore-binding data (11 source tables synced from Firestore) ───────────
# fs_collection: Firestore collection name
# fs_pk_filter:  document type filter used in data_agent
# merge_key:     BQ primary key column used for MERGE
# depends_on:    comma-separated node_labels that must sync first

FIRESTORE_BINDINGS: list[tuple[str, dict]] = [
    ('client', {
        'fs_collection': 'wm_crm, wm_kyc',
        'fs_pk_filter':  'CLIENT, KYC',
        'merge_key':     'client_id',
        'depends_on':    '',
    }),
    ('account', {
        'fs_collection': 'wm_crm',
        'fs_pk_filter':  'ACCOUNT',
        'merge_key':     'account_id',
        'depends_on':    'client',
    }),
    ('holding', {
        'fs_collection': 'wm_custodian',
        'fs_pk_filter':  'HOLDING',
        'merge_key':     'holding_id',
        'depends_on':    'account, instrument',
    }),
    ('instrument', {
        'fs_collection': 'wm_custodian',
        'fs_pk_filter':  'INSTRUMENT',
        'merge_key':     'instrument_id',
        'depends_on':    '',
    }),
    ('interaction', {
        'fs_collection': 'wm_crm',
        'fs_pk_filter':  'INTERACTION',
        'merge_key':     'interaction_id',
        'depends_on':    'client',
    }),
    ('decision', {
        'fs_collection': 'wm_crm',
        'fs_pk_filter':  'DECISION',
        'merge_key':     'decision_id',
        'depends_on':    'interaction, client',
    }),
    ('investment_objective', {
        'fs_collection': 'wm_planning',
        'fs_pk_filter':  'GOAL',
        'merge_key':     'goal_id',
        'depends_on':    'client',
    }),
    ('investment_policy_statement', {
        'fs_collection': 'wm_planning',
        'fs_pk_filter':  'IPS',
        'merge_key':     'ips_id',
        'depends_on':    'client',
    }),
    ('life_event', {
        'fs_collection': 'wm_planning',
        'fs_pk_filter':  'LIFE_EVENT',
        'merge_key':     'event_id',
        'depends_on':    'client',
    }),
    ('life_context', {
        'fs_collection': 'wm_planning',
        'fs_pk_filter':  'LIFE_CONTEXT',
        'merge_key':     'context_id',
        'depends_on':    'client',
    }),
    ('household', {
        'fs_collection': 'wm_crm',
        'fs_pk_filter':  'HOUSEHOLD',
        'merge_key':     'household_id',
        'depends_on':    '',
    }),
]


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    # Build firestore-binding lookup for quick access
    binding_map = {t: d for t, d in FIRESTORE_BINDINGS}

    log.info('=== Patching table-contract aspects onto 21 BQ entries ===')
    for table, contract_data in TABLE_CONTRACTS:
        aspects = {AK_CONTRACT: _aspect(AT_CONTRACT, contract_data)}
        # Add firestore-binding if this table has one
        if table in binding_map:
            aspects[AK_BINDING] = _aspect(AT_BINDING, binding_map[table])
        patch_aspects(table, aspects)

    log.info('Done. 21 BQ entries patched.')
    log.info('  table-contract:    21 entries')
    log.info('  firestore-binding: 11 entries')


if __name__ == '__main__':
    main()
