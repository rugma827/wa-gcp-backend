"""migrate_entry_groups.py — Move 26 entries from wealth-advisor-cs-v1 into 3 dedicated entry groups.

Creates:
  wealth-advisor-rules    ← 15 rule entries
  wealth-advisor-domain   ← 7  domain concept entries
  wealth-advisor-lineage  ← 4  lineage entries

Then deletes the old documents/rules/*, documents/domain/*, documents/lineage/*
entries from wealth-advisor-cs-v1, leaving only BQ table entries there.

Idempotent — safe to re-run.
Run from project root:
  python scripts/migrate_entry_groups.py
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
from google.cloud import dataplex_v1
from google.cloud.dataplex_v1 import Aspect, Entry
from google.protobuf import struct_pb2

logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
log = logging.getLogger(__name__)

PROJECT        = 'agentic-wealthadvisor'
PROJECT_NUMBER = '655216118709'
LOCATION       = 'us-west1'
OLD_EG         = 'wealth-advisor-cs-v1'

NEW_EGS = {
    'wealth-advisor-rules':   'Risk scenario rule entries — weights, thresholds, actions for each evaluation scenario.',
    'wealth-advisor-domain':  'Business domain concept entries — policies, formulas, thresholds, models.',
    'wealth-advisor-lineage': 'Data lineage step entries — source/target tables, transform agents, triggers.',
}

ENTRY_TYPE  = f'projects/{PROJECT_NUMBER}/locations/global/entryTypes/document'
AT_DOCUMENT = f'projects/{PROJECT_NUMBER}/locations/global/aspectTypes/document'
AT_OVERVIEW = f'projects/{PROJECT_NUMBER}/locations/global/aspectTypes/overview'
AK_DOCUMENT = f'{PROJECT_NUMBER}.global.document'
AK_OVERVIEW = f'{PROJECT_NUMBER}.global.overview'

catalog = dataplex_v1.CatalogServiceClient()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _token() -> str:
    creds, _ = google.auth.default(scopes=['https://www.googleapis.com/auth/cloud-platform'])
    creds.refresh(google.auth.transport.requests.Request())
    return creds.token


def _headers() -> dict:
    return {'Authorization': f'Bearer {_token()}', 'Content-Type': 'application/json'}


def _wait_operation(op_name: str) -> bool:
    for _ in range(15):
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


def _aspect(aspect_type: str, data: dict) -> Aspect:
    s = struct_pb2.Struct()
    s.update(data)
    return Aspect(aspect_type=aspect_type, data=s)


def _make_entry(doc_type: str, overview_md: str) -> Entry:
    return Entry(
        entry_type=ENTRY_TYPE,
        aspects={
            AK_DOCUMENT: _aspect(AT_DOCUMENT, {'type': doc_type}),
            AK_OVERVIEW: _aspect(AT_OVERVIEW, {'content': overview_md, 'contentType': 'MARKDOWN'}),
        },
    )


# ── Step 1 — Create 3 entry groups ───────────────────────────────────────────

def create_entry_groups() -> None:
    log.info('=== Step 1: Creating 3 entry groups ===')
    base = f'https://dataplex.googleapis.com/v1/projects/{PROJECT}/locations/{LOCATION}/entryGroups'
    for eg_id, description in NEW_EGS.items():
        # Check if already exists
        r = requests.get(f'{base}/{eg_id}', headers=_headers())
        if r.status_code == 200:
            log.info('SKIP     %s (already exists)', eg_id)
            continue
        r = requests.post(
            f'{base}?entryGroupId={eg_id}',
            headers=_headers(),
            json={'description': description}
        )
        if r.status_code not in (200, 201):
            log.error('FAILED   %s: %s', eg_id, r.text[:200])
            continue
        op_name = r.json().get('name', '')
        if _wait_operation(op_name):
            log.info('CREATED  %s', eg_id)
        else:
            log.error('FAILED   %s: operation did not complete', eg_id)


# ── Step 2 — Seed entries into new entry groups ───────────────────────────────

def upsert(eg_name: str, entry_id: str, entry: Entry) -> None:
    full_name = f'{eg_name}/entries/{entry_id}'
    try:
        catalog.create_entry(parent=eg_name, entry_id=entry_id, entry=entry)
        log.info('CREATED  %s / %s', eg_name.split('/')[-1], entry_id)
    except Exception as e:
        if 'already exists' in str(e).lower() or 'ALREADY_EXISTS' in str(e):
            try:
                entry.name = full_name
                catalog.update_entry(entry=entry)
                log.info('UPDATED  %s / %s', eg_name.split('/')[-1], entry_id)
            except Exception as e2:
                log.error('UPDATE FAILED %s / %s: %s', eg_name.split('/')[-1], entry_id, e2)
        else:
            log.error('CREATE FAILED %s / %s: %s', eg_name.split('/')[-1], entry_id, e)


def seed_entries() -> None:
    log.info('=== Step 2: Seeding 26 entries into new entry groups ===')

    rules_eg   = f'projects/{PROJECT}/locations/{LOCATION}/entryGroups/wealth-advisor-rules'
    domain_eg  = f'projects/{PROJECT}/locations/{LOCATION}/entryGroups/wealth-advisor-domain'
    lineage_eg = f'projects/{PROJECT}/locations/{LOCATION}/entryGroups/wealth-advisor-lineage'

    log.info('--- Rules (%d) ---', len(RULES))
    for name, overview in RULES:
        upsert(rules_eg, name, _make_entry('rule', overview))

    log.info('--- Domain (%d) ---', len(DOMAIN))
    for name, overview in DOMAIN:
        upsert(domain_eg, name, _make_entry('domain-concept', overview))

    log.info('--- Lineage (%d) ---', len(LINEAGE))
    for name, overview in LINEAGE:
        upsert(lineage_eg, name, _make_entry('lineage-step', overview))


# ── Step 3 — Delete old entries from wealth-advisor-cs-v1 ────────────────────

def delete_old_entries() -> None:
    log.info('=== Step 3: Deleting old entries from %s ===', OLD_EG)
    old_eg_name = f'projects/{PROJECT}/locations/{LOCATION}/entryGroups/{OLD_EG}'

    # List all entries in old entry group
    entries = list(catalog.list_entries(
        request=dataplex_v1.ListEntriesRequest(parent=old_eg_name, page_size=200)
    ))

    deleted = 0
    for entry in entries:
        eid = entry.name.split('/entries/')[-1]
        # Only delete document entries — leave BQ table entries untouched
        if not eid.startswith('documents/'):
            continue
        try:
            catalog.delete_entry(name=entry.name)
            log.info('DELETED  %s / %s', OLD_EG, eid)
            deleted += 1
        except Exception as e:
            log.error('DELETE FAILED %s: %s', eid, e)

    log.info('Deleted %d old entries from %s', deleted, OLD_EG)


# ── Entry data ────────────────────────────────────────────────────────────────

RULES: list[tuple[str, str]] = [
    ('cash_drag_severe', """# Rule: cash_drag_severe

**scenario_id**: cash_drag_severe
**weight**: 20
**threshold**: cash / net_worth > 30%
**action**: ACT_DEPLOY_CASH
**tier_contribution**: HIGH
**signal_unit**: %
**threshold_direction**: above
**pre_compute_type**: none

## Detection Summary
Fires when a client's cash balance exceeds 30% of net worth — severe idle capital drag.
Reads cash_balance and net_worth from the client table.
"""),
    ('cash_drag_moderate', """# Rule: cash_drag_moderate

**scenario_id**: cash_drag_moderate
**weight**: 12
**threshold**: cash / net_worth between 15% and 30%
**action**: ACT_DEPLOY_CASH
**tier_contribution**: MEDIUM
**signal_unit**: %
**threshold_direction**: above
**pre_compute_type**: none

## Detection Summary
Fires when a client's cash balance is between 15–30% of net worth — moderate idle capital drag.
Reads cash_balance and net_worth from the client table.
"""),
    ('kyc_expired', """# Rule: kyc_expired

**scenario_id**: kyc_expired
**weight**: 10
**threshold**: last_verified_date > 365 days ago
**action**: ACT_KYC_REVERIFY
**tier_contribution**: MEDIUM
**signal_unit**: days
**threshold_direction**: above
**pre_compute_type**: none

## Detection Summary
Fires when a client's KYC verification has lapsed beyond 365 days.
Reads kyc_status and last_verified_date from the client table.
Only applies to clients with kyc_status = Verified.
"""),
    ('interaction_silence', """# Rule: interaction_silence

**scenario_id**: interaction_silence
**weight**: 5
**threshold**: no interaction recorded in last 90 days
**action**: ACT_SCHEDULE_CHECKIN
**tier_contribution**: LOW
**signal_unit**: days
**threshold_direction**: above
**pre_compute_type**: none

## Detection Summary
Fires when no client interaction has been recorded in the last 90 days.
Reads interaction date from the interaction table.
"""),
    ('sentiment_trend_negative', """# Rule: sentiment_trend_negative

**scenario_id**: sentiment_trend_negative
**weight**: 18
**threshold**: last 2 consecutive interactions both have negative sentiment
**action**: ACT_REASSURANCE_CALL
**tier_contribution**: HIGH
**signal_unit**: count
**threshold_direction**: equals
**pre_compute_type**: none

## Detection Summary
Fires when the two most recent client interactions both carry negative sentiment.
Reads sentiment from the interaction table ordered by date DESC.
"""),
    ('critical_credit_score', """# Rule: critical_credit_score

**scenario_id**: critical_credit_score
**weight**: 25
**threshold**: credit_score < 500
**action**: ACT_CREDIT_REVIEW
**tier_contribution**: CRITICAL
**signal_unit**: score
**threshold_direction**: below
**pre_compute_type**: none

## Detection Summary
Fires when a client's credit score falls below the critical threshold of 500.
Reads credit_score from the client table.
"""),
    ('low_credit_score', """# Rule: low_credit_score

**scenario_id**: low_credit_score
**weight**: 15
**threshold**: credit_score between 500 and 599
**action**: ACT_CREDIT_REVIEW
**tier_contribution**: HIGH
**signal_unit**: score
**threshold_direction**: below
**pre_compute_type**: none

## Detection Summary
Fires when a client's credit score is in the low band of 500–599.
Reads credit_score from the client table.
"""),
    ('goal_proximity_near_term', """# Rule: goal_proximity_near_term

**scenario_id**: goal_proximity_near_term
**weight**: 20
**threshold**: target_date within 12 months
**action**: ACT_GOAL_REPLAN
**tier_contribution**: HIGH
**signal_unit**: days
**threshold_direction**: below
**pre_compute_type**: none

## Detection Summary
Fires when a client's investment goal target date is within 12 months.
Reads target_date from the investment_objective table.
"""),
    ('goal_proximity_target_gap', """# Rule: goal_proximity_target_gap

**scenario_id**: goal_proximity_target_gap
**weight**: 12
**threshold**: funding gap > 20% of target_amount
**action**: ACT_GOAL_REPLAN
**tier_contribution**: MEDIUM
**signal_unit**: %
**threshold_direction**: above
**pre_compute_type**: none

## Detection Summary
Fires when the current portfolio value is more than 20% short of the goal target amount.
Reads target_amount from investment_objective and net_worth from client.
"""),
    ('ips_breach', """# Rule: ips_breach

**scenario_id**: ips_breach
**weight**: 30
**threshold**: equity_pct > IPS maximum for client risk tolerance band
**action**: ACT_REBALANCE
**tier_contribution**: HIGH
**signal_unit**: %
**threshold_direction**: above
**pre_compute_type**: none

## Detection Summary
Fires when a client's actual equity allocation exceeds the maximum allowed by their IPS risk tolerance band.
- Conservative / Low Risk: max 30% equity
- Moderate: max 75% equity
- Aggressive Growth: max 100% equity

Reads weight_pct from holding, asset_class from instrument, stated_risk_tolerance from investment_policy_statement.
"""),
    ('behavioural_anomaly', """# Rule: behavioural_anomaly

**scenario_id**: behavioural_anomaly
**weight**: 40
**threshold**: z-score >= 3.0 vs baseline (minimum 10 baseline events required)
**action**: null
**tier_contribution**: CRITICAL
**signal_unit**: z-score
**threshold_direction**: above
**pre_compute_type**: sql
**requires_min_events**: 10

## Detection Summary
Fires when a client's recent interaction heat score (last 60 days) deviates 3 or more standard
deviations above their historical baseline (60–365 days ago).
Requires at least 10 baseline events to be statistically valid.

Pre-compute step writes behavioural_profile rows (baseline + recent periods) before detection runs.
z-score = (recent.mean_heat - baseline.mean_heat) / max(baseline.std_heat, 0.10)
"""),
    ('behaviour_ips_combined', """# Rule: behaviour_ips_combined

**scenario_id**: behaviour_ips_combined
**weight**: 0
**threshold**: behavioural_anomaly AND ips_breach both OPEN simultaneously
**action**: ACT_CALL_TODAY
**tier_contribution**: CRITICAL
**signal_unit**: count
**threshold_direction**: equals
**pre_compute_type**: none

## Detection Summary
Fires when both behavioural_anomaly and ips_breach risks are simultaneously OPEN for the same client.
Weight is 0 — does not add to priority score but triggers the highest-urgency action ACT_CALL_TODAY.
Reads from the risk table where status = OPEN.
"""),
    ('market_exposure_risk', """# Rule: market_exposure_risk

**scenario_id**: market_exposure_risk
**weight**: 15
**threshold**: p50_impact_pct < -3%
**action**: ACT_MARKET_REVIEW
**tier_contribution**: HIGH
**signal_unit**: %
**threshold_direction**: below
**pre_compute_type**: market_simulation

## Detection Summary
Fires when the Monte Carlo p50 scenario shows a portfolio loss exceeding 3%.
Pre-compute step runs full market simulation writing to simulation_result table.
Reads p50_impact_pct from simulation_result joined to active market_event rows.
"""),
    ('goal_at_risk', """# Rule: goal_at_risk

**scenario_id**: goal_at_risk
**weight**: 10
**threshold**: at_risk = TRUE in goal_impact_assessment
**action**: ACT_GOAL_REPLAN
**tier_contribution**: MEDIUM
**signal_unit**: bool
**threshold_direction**: equals
**pre_compute_type**: market_simulation

## Detection Summary
Fires when market simulation shows a client's goal funding gap increased by 5%+ AND gap > 20%.
at_risk flag is written to goal_impact_assessment during market simulation pre-compute.
Reads at_risk from goal_impact_assessment.
"""),
    ('concentration_risk', """# Rule: concentration_risk

**scenario_id**: concentration_risk
**weight**: 10
**threshold**: max_sector_exposure_pct > 50%
**action**: ACT_REBALANCE
**tier_contribution**: MEDIUM
**signal_unit**: %
**threshold_direction**: above
**pre_compute_type**: market_simulation

## Detection Summary
Fires when a single sector accounts for more than 50% of a client's portfolio exposure.
max_sector_exposure_pct is written to simulation_result during market simulation pre-compute.
Reads max_sector_exposure_pct from simulation_result.
"""),
]

DOMAIN: list[tuple[str, str]] = [
    ('client-tier-model', """# Concept: client-tier-model

**concept_type**: model
**applies_to**: client_state, risk
**version**: v1.0
**owner_team**: wealth-advisory

## Tier Thresholds
Derived from the sum of open risk weights for a client. Written to client_state.tier.

| Tier | Minimum priority_score |
|---|---|
| CRITICAL | >= 60 |
| HIGH | >= 35 |
| MEDIUM | >= 15 |
| LOW | >= 1 |
| NIL | = 0 |

A client with no open risks scores 0 and is assigned NIL tier.
"""),
    ('priority-score-weights', """# Concept: priority-score-weights

**concept_type**: model
**applies_to**: client_state, risk
**version**: v1.0
**owner_team**: wealth-advisory

## Weights per scenario_id
The priority_score for a client is the sum of weights for all OPEN risks.

| scenario_id | weight |
|---|---|
| behavioural_anomaly | 40 |
| ips_breach | 30 |
| critical_credit_score | 25 |
| cash_drag_severe | 20 |
| goal_proximity_near_term | 20 |
| sentiment_trend_negative | 18 |
| market_exposure_risk | 15 |
| low_credit_score | 15 |
| goal_proximity_target_gap | 12 |
| cash_drag_moderate | 12 |
| kyc_expired | 10 |
| goal_at_risk | 10 |
| concentration_risk | 10 |
| interaction_silence | 5 |
| behaviour_ips_combined | 0 |
"""),
    ('ips-risk-tolerance-map', """# Concept: ips-risk-tolerance-map

**concept_type**: policy
**applies_to**: investment_policy_statement, holding
**version**: v1.0
**owner_team**: wealth-advisory

## Risk Tolerance to Maximum Equity Allocation

| stated_risk_tolerance | max_equity_pct |
|---|---|
| Conservative | 30% |
| Low Risk | 30% |
| Moderate | 75% |
| Moderate Growth | 75% |
| Aggressive Growth | 100% |

Used by ips_breach scenario to determine whether a client's actual equity weight exceeds their IPS limit.
Reads stated_risk_tolerance from investment_policy_statement.
"""),
    ('kyc-policy', """# Concept: kyc-policy

**concept_type**: policy
**applies_to**: client
**version**: v1.0
**owner_team**: wealth-advisory

## Policy
KYC re-verification is required every 365 days.
Applies to clients with kyc_status = Verified.
Triggers ACT_KYC_REVERIFY action when last_verified_date is more than 365 days ago.

Reads kyc_status and last_verified_date from the client table.
"""),
    ('behavioural-heat-formula', """# Concept: behavioural-heat-formula

**concept_type**: formula
**applies_to**: interaction, decision, behavioural_profile
**version**: v1.0
**owner_team**: wealth-advisory

## Formula
heat = 0.4 x (initiated_by = 'client') + 0.3 x (decision.type = 'buy') + 0.3 x (sentiment IN ('excited', 'anxious'))

Each interaction produces a heat score between 0.0 and 1.0.

## Baseline vs Recent Windows
- Baseline: interactions from 60-365 days ago, minimum 10 events required
- Recent: interactions from last 60 days

## Z-score Calculation
z = (recent.mean_heat - baseline.mean_heat) / max(baseline.std_heat, 0.10)

Behavioural anomaly fires when z >= 3.0.
"""),
    ('cash-drag-thresholds', """# Concept: cash-drag-thresholds

**concept_type**: threshold
**applies_to**: client
**version**: v1.0
**owner_team**: wealth-advisory

## Thresholds

| Level | Condition | Weight | Action |
|---|---|---|---|
| Severe | cash / net_worth > 30% | 20 | ACT_DEPLOY_CASH |
| Moderate | cash / net_worth 15-30% | 12 | ACT_DEPLOY_CASH |

Both levels read cash_balance and net_worth from the client table.
"""),
    ('interaction-silence-window', """# Concept: interaction-silence-window

**concept_type**: threshold
**applies_to**: interaction
**version**: v1.0
**owner_team**: wealth-advisory

## Threshold
No interaction recorded in the last 90 days triggers the interaction_silence scenario.

| Field | Value |
|---|---|
| Window | 90 days |
| Weight | 5 |
| Action | ACT_SCHEDULE_CHECKIN |

Reads interaction date from the interaction table.
Clients with zero interactions ever also trigger this rule.
"""),
]

LINEAGE: list[tuple[str, str]] = [
    ('firestore-to-bq', """# Lineage: firestore-to-bq

**transform_agent**: data_agent
**trigger**: on-demand (force=True on reset)
**freshness_sla_hours**: 6

## Source to Target
Firestore collections wm_crm, wm_custodian, wm_kyc, wm_planning
to BQ tables: client, account, holding, instrument, interaction, decision,
investment_objective, investment_policy_statement, life_event, life_context, household

## Notes
- data_agent reads datasource_map table for field_map and depends_on config
- Topological sort ensures dependencies sync before dependents
- Freshness gate skips tables synced within refresh_hours
"""),
    ('data-to-computed', """# Lineage: data-to-computed

**transform_agent**: action_agent (pre-compute steps)
**trigger**: per /monitor/run
**freshness_sla_hours**: 0 (always re-computed)

## Source to Target
- client + interaction + decision to behavioural_profile (pre-compute for behavioural_anomaly)
- client + holding + account + instrument to simulation_result (market simulation pre-compute)
- simulation_result + investment_objective to goal_impact_assessment

## Notes
Pre-compute steps run before detection queries for scenarios that require them.
"""),
    ('computed-to-state', """# Lineage: computed-to-state

**transform_agent**: action_agent (_write_client_state)
**trigger**: per /monitor/run after all scenarios complete
**freshness_sla_hours**: 0 (always re-computed)

## Source to Target
risk + action_execution to client_state

## Notes
client_state.tier and priority_score are derived from sum of OPEN risk weights.
Written once per client per run date after all scenario detection is complete.
"""),
    ('state-to-board', """# Lineage: state-to-board

**transform_agent**: notify_tool.get_priority_board()
**trigger**: per /monitor/run (read-only, no writes)
**freshness_sla_hours**: 0

## Source to Target
client_state + action_execution + risk + client to priority board response

## Notes
Read-only aggregation. Joins client_state with client profile, open action tickets,
and previous state to produce the ranked priority board returned to the frontend.
"""),
]


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    create_entry_groups()
    seed_entries()
    delete_old_entries()
    log.info('Migration complete.')
    log.info('Entry group structure:')
    log.info('  wealth-advisor-cs-v1    → BQ table entries only (unchanged)')
    log.info('  wealth-advisor-rules    → 15 rule entries')
    log.info('  wealth-advisor-domain   → 7  domain entries')
    log.info('  wealth-advisor-lineage  → 4  lineage entries')


if __name__ == '__main__':
    main()
