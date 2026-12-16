"""seed_aspect_data.py — Patch structured aspects onto all 26 entries.

Patches:
  scenario-rule    aspect → 15 entries in wealth-advisor-rules
  business-concept aspect → 7  entries in wealth-advisor-domain
  lineage-step     aspect → 4  entries in wealth-advisor-lineage

Idempotent — safe to re-run. Overwrites aspect data if already present.
Run from project root:
  python scripts/seed_aspect_data.py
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

EG_RULES   = f'projects/{PROJECT}/locations/{LOCATION}/entryGroups/wealth-advisor-rules'
EG_DOMAIN  = f'projects/{PROJECT}/locations/{LOCATION}/entryGroups/wealth-advisor-domain'
EG_LINEAGE = f'projects/{PROJECT}/locations/{LOCATION}/entryGroups/wealth-advisor-lineage'

AT_RULE    = f'projects/{PROJECT}/locations/global/aspectTypes/scenario-rule'
AT_CONCEPT = f'projects/{PROJECT}/locations/global/aspectTypes/business-concept'
AT_LINEAGE = f'projects/{PROJECT}/locations/global/aspectTypes/lineage-step'

AK_RULE    = f'{PROJECT}.global.scenario-rule'
AK_CONCEPT = f'{PROJECT}.global.business-concept'
AK_LINEAGE = f'{PROJECT}.global.lineage-step'

catalog = dataplex_v1.CatalogServiceClient()


def _aspect(aspect_type: str, data: dict) -> Aspect:
    s = struct_pb2.Struct()
    s.update(data)
    return Aspect(aspect_type=aspect_type, data=s)


def patch_aspect(eg_name: str, entry_id: str, aspect_key: str, aspect: Aspect) -> None:
    entry_name = f'{eg_name}/entries/{entry_id}'
    try:
        catalog.update_entry(
            request=dataplex_v1.UpdateEntryRequest(
                entry=Entry(name=entry_name, aspects={aspect_key: aspect}),
                update_mask=field_mask_pb2.FieldMask(paths=['aspects']),
                aspect_keys=[aspect_key],
            )
        )
        log.info('PATCHED  %s / %s', eg_name.split('/')[-1], entry_id)
    except Exception as e:
        log.error('FAILED   %s / %s: %s', eg_name.split('/')[-1], entry_id, e)


# ── scenario-rule aspect data (15 rules) ─────────────────────────────────────

RULE_ASPECTS: list[tuple[str, dict]] = [
    ('cash_drag_severe', {
        'scenario_id':             'cash_drag_severe',
        'weight':                  20.0,
        'threshold_value':         30.0,
        'threshold_direction':     'above',
        'action_id':               'ACT_DEPLOY_CASH',
        'signal_unit':             '%',
        'detection_logic_summary': 'Fires when cash/net_worth exceeds 30%. Reads cash_balance and net_worth from client table.',
        'tier_contribution':       'HIGH',
        'pre_compute_type':        'none',
        'requires_min_events':     0.0,
    }),
    ('cash_drag_moderate', {
        'scenario_id':             'cash_drag_moderate',
        'weight':                  12.0,
        'threshold_value':         15.0,
        'threshold_direction':     'above',
        'action_id':               'ACT_DEPLOY_CASH',
        'signal_unit':             '%',
        'detection_logic_summary': 'Fires when cash/net_worth is between 15–30%. Reads cash_balance and net_worth from client table.',
        'tier_contribution':       'MEDIUM',
        'pre_compute_type':        'none',
        'requires_min_events':     0.0,
    }),
    ('kyc_expired', {
        'scenario_id':             'kyc_expired',
        'weight':                  10.0,
        'threshold_value':         365.0,
        'threshold_direction':     'above',
        'action_id':               'ACT_KYC_REVERIFY',
        'signal_unit':             'days',
        'detection_logic_summary': 'Fires when last_verified_date is more than 365 days ago. Applies to clients with kyc_status=Verified.',
        'tier_contribution':       'MEDIUM',
        'pre_compute_type':        'none',
        'requires_min_events':     0.0,
    }),
    ('interaction_silence', {
        'scenario_id':             'interaction_silence',
        'weight':                  5.0,
        'threshold_value':         90.0,
        'threshold_direction':     'above',
        'action_id':               'ACT_SCHEDULE_CHECKIN',
        'signal_unit':             'days',
        'detection_logic_summary': 'Fires when no interaction has been recorded in the last 90 days.',
        'tier_contribution':       'LOW',
        'pre_compute_type':        'none',
        'requires_min_events':     0.0,
    }),
    ('sentiment_trend_negative', {
        'scenario_id':             'sentiment_trend_negative',
        'weight':                  18.0,
        'threshold_value':         2.0,
        'threshold_direction':     'equals',
        'action_id':               'ACT_REASSURANCE_CALL',
        'signal_unit':             'count',
        'detection_logic_summary': 'Fires when the two most recent interactions both carry negative sentiment.',
        'tier_contribution':       'HIGH',
        'pre_compute_type':        'none',
        'requires_min_events':     0.0,
    }),
    ('critical_credit_score', {
        'scenario_id':             'critical_credit_score',
        'weight':                  25.0,
        'threshold_value':         500.0,
        'threshold_direction':     'below',
        'action_id':               'ACT_CREDIT_REVIEW',
        'signal_unit':             'score',
        'detection_logic_summary': 'Fires when credit_score drops below 500. Reads credit_score from client table.',
        'tier_contribution':       'CRITICAL',
        'pre_compute_type':        'none',
        'requires_min_events':     0.0,
    }),
    ('low_credit_score', {
        'scenario_id':             'low_credit_score',
        'weight':                  15.0,
        'threshold_value':         600.0,
        'threshold_direction':     'below',
        'action_id':               'ACT_CREDIT_REVIEW',
        'signal_unit':             'score',
        'detection_logic_summary': 'Fires when credit_score is in the 500–599 band. Reads credit_score from client table.',
        'tier_contribution':       'HIGH',
        'pre_compute_type':        'none',
        'requires_min_events':     0.0,
    }),
    ('goal_proximity_near_term', {
        'scenario_id':             'goal_proximity_near_term',
        'weight':                  20.0,
        'threshold_value':         365.0,
        'threshold_direction':     'below',
        'action_id':               'ACT_GOAL_REPLAN',
        'signal_unit':             'days',
        'detection_logic_summary': 'Fires when goal target_date is within 12 months. Reads target_date from investment_objective.',
        'tier_contribution':       'HIGH',
        'pre_compute_type':        'none',
        'requires_min_events':     0.0,
    }),
    ('goal_proximity_target_gap', {
        'scenario_id':             'goal_proximity_target_gap',
        'weight':                  12.0,
        'threshold_value':         20.0,
        'threshold_direction':     'above',
        'action_id':               'ACT_GOAL_REPLAN',
        'signal_unit':             '%',
        'detection_logic_summary': 'Fires when portfolio is more than 20% short of goal target_amount.',
        'tier_contribution':       'MEDIUM',
        'pre_compute_type':        'none',
        'requires_min_events':     0.0,
    }),
    ('ips_breach', {
        'scenario_id':             'ips_breach',
        'weight':                  30.0,
        'threshold_value':         0.0,
        'threshold_direction':     'above',
        'action_id':               'ACT_REBALANCE',
        'signal_unit':             '%',
        'detection_logic_summary': 'Fires when equity allocation exceeds IPS max. Conservative/Low Risk: 30%, Moderate: 75%, Aggressive: 100%.',
        'tier_contribution':       'HIGH',
        'pre_compute_type':        'none',
        'requires_min_events':     0.0,
    }),
    ('behavioural_anomaly', {
        'scenario_id':             'behavioural_anomaly',
        'weight':                  40.0,
        'threshold_value':         3.0,
        'threshold_direction':     'above',
        'action_id':               '',
        'signal_unit':             'z-score',
        'detection_logic_summary': 'Fires when recent heat z-score >= 3.0 vs baseline. Pre-compute writes behavioural_profile. Requires min 10 baseline events.',
        'tier_contribution':       'CRITICAL',
        'pre_compute_type':        'sql',
        'requires_min_events':     10.0,
    }),
    ('behaviour_ips_combined', {
        'scenario_id':             'behaviour_ips_combined',
        'weight':                  0.0,
        'threshold_value':         0.0,
        'threshold_direction':     'equals',
        'action_id':               'ACT_CALL_TODAY',
        'signal_unit':             'count',
        'detection_logic_summary': 'Fires when both behavioural_anomaly and ips_breach are simultaneously OPEN. Weight=0 but triggers ACT_CALL_TODAY.',
        'tier_contribution':       'CRITICAL',
        'pre_compute_type':        'none',
        'requires_min_events':     0.0,
    }),
    ('market_exposure_risk', {
        'scenario_id':             'market_exposure_risk',
        'weight':                  15.0,
        'threshold_value':         -3.0,
        'threshold_direction':     'below',
        'action_id':               'ACT_MARKET_REVIEW',
        'signal_unit':             '%',
        'detection_logic_summary': 'Fires when Monte Carlo p50 shows portfolio loss > 3%. Pre-compute runs market simulation.',
        'tier_contribution':       'HIGH',
        'pre_compute_type':        'market_simulation',
        'requires_min_events':     0.0,
    }),
    ('goal_at_risk', {
        'scenario_id':             'goal_at_risk',
        'weight':                  10.0,
        'threshold_value':         0.0,
        'threshold_direction':     'equals',
        'action_id':               'ACT_GOAL_REPLAN',
        'signal_unit':             'bool',
        'detection_logic_summary': 'Fires when at_risk=TRUE in goal_impact_assessment. Market simulation pre-compute sets this flag.',
        'tier_contribution':       'MEDIUM',
        'pre_compute_type':        'market_simulation',
        'requires_min_events':     0.0,
    }),
    ('concentration_risk', {
        'scenario_id':             'concentration_risk',
        'weight':                  10.0,
        'threshold_value':         50.0,
        'threshold_direction':     'above',
        'action_id':               'ACT_REBALANCE',
        'signal_unit':             '%',
        'detection_logic_summary': 'Fires when max_sector_exposure_pct > 50%. Written to simulation_result during market simulation.',
        'tier_contribution':       'MEDIUM',
        'pre_compute_type':        'market_simulation',
        'requires_min_events':     0.0,
    }),
]


# ── business-concept aspect data (7 domain entries) ──────────────────────────

DOMAIN_ASPECTS: list[tuple[str, dict]] = [
    ('client-tier-model', {
        'concept_type': 'model',
        'applies_to':   'client_state, risk',
        'version':      'v1.0',
        'owner_team':   'wealth-advisory',
        'content':      'CRITICAL>=60, HIGH>=35, MEDIUM>=15, LOW>=1, NIL=0. Derived from sum of open risk weights. Written to client_state.tier.',
    }),
    ('priority-score-weights', {
        'concept_type': 'model',
        'applies_to':   'client_state, risk',
        'version':      'v1.0',
        'owner_team':   'wealth-advisory',
        'content':      'behavioural_anomaly=40, ips_breach=30, critical_credit_score=25, cash_drag_severe=20, goal_proximity_near_term=20, sentiment_trend_negative=18, market_exposure_risk=15, low_credit_score=15, goal_proximity_target_gap=12, cash_drag_moderate=12, kyc_expired=10, goal_at_risk=10, concentration_risk=10, interaction_silence=5, behaviour_ips_combined=0',
    }),
    ('ips-risk-tolerance-map', {
        'concept_type': 'policy',
        'applies_to':   'investment_policy_statement, holding',
        'version':      'v1.0',
        'owner_team':   'wealth-advisory',
        'content':      'Conservative->30%, Low Risk->30%, Moderate->75%, Moderate Growth->75%, Aggressive Growth->100%',
    }),
    ('kyc-policy', {
        'concept_type': 'policy',
        'applies_to':   'client',
        'version':      'v1.0',
        'owner_team':   'wealth-advisory',
        'content':      'KYC re-verification required every 365 days. Applies to kyc_status=Verified. Triggers ACT_KYC_REVERIFY.',
    }),
    ('behavioural-heat-formula', {
        'concept_type': 'formula',
        'applies_to':   'interaction, decision, behavioural_profile',
        'version':      'v1.0',
        'owner_team':   'wealth-advisory',
        'content':      'heat = 0.4*(initiated_by=client) + 0.3*(decision.type=buy) + 0.3*(sentiment IN excited,anxious). Baseline: 60-365 days ago min 10 events. Recent: last 60 days. z = (recent.mean_heat - baseline.mean_heat) / max(baseline.std_heat, 0.10).',
    }),
    ('cash-drag-thresholds', {
        'concept_type': 'threshold',
        'applies_to':   'client',
        'version':      'v1.0',
        'owner_team':   'wealth-advisory',
        'content':      'Severe: cash/net_worth>30% weight=20 ACT_DEPLOY_CASH. Moderate: cash/net_worth 15-30% weight=12 ACT_DEPLOY_CASH.',
    }),
    ('interaction-silence-window', {
        'concept_type': 'threshold',
        'applies_to':   'interaction',
        'version':      'v1.0',
        'owner_team':   'wealth-advisory',
        'content':      'No interaction in last 90 days triggers interaction_silence weight=5. Triggers ACT_SCHEDULE_CHECKIN.',
    }),
]


# ── lineage-step aspect data (4 lineage entries) ──────────────────────────────

LINEAGE_ASPECTS: list[tuple[str, dict]] = [
    ('firestore-to-bq', {
        'source_entries':      'wm_crm, wm_custodian, wm_kyc, wm_planning',
        'target_entries':      'client, account, holding, instrument, interaction, decision, investment_objective, investment_policy_statement, life_event, life_context, household',
        'transform_agent':     'data_agent',
        'trigger':             'on-demand',
        'freshness_sla_hours': 6.0,
    }),
    ('data-to-computed', {
        'source_entries':      'client, interaction, decision, holding, account, instrument, investment_objective',
        'target_entries':      'behavioural_profile, simulation_result, goal_impact_assessment',
        'transform_agent':     'action_agent',
        'trigger':             'per-run',
        'freshness_sla_hours': 0.0,
    }),
    ('computed-to-state', {
        'source_entries':      'risk, action_execution',
        'target_entries':      'client_state',
        'transform_agent':     'action_agent',
        'trigger':             'per-run',
        'freshness_sla_hours': 0.0,
    }),
    ('state-to-board', {
        'source_entries':      'client_state, action_execution, risk, client',
        'target_entries':      'priority_board',
        'transform_agent':     'notify_tool',
        'trigger':             'per-run',
        'freshness_sla_hours': 0.0,
    }),
]


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    log.info('=== Patching scenario-rule aspects onto 15 rule entries ===')
    for entry_id, data in RULE_ASPECTS:
        patch_aspect(EG_RULES, entry_id, AK_RULE, _aspect(AT_RULE, data))

    log.info('=== Patching business-concept aspects onto 7 domain entries ===')
    for entry_id, data in DOMAIN_ASPECTS:
        patch_aspect(EG_DOMAIN, entry_id, AK_CONCEPT, _aspect(AT_CONCEPT, data))

    log.info('=== Patching lineage-step aspects onto 4 lineage entries ===')
    for entry_id, data in LINEAGE_ASPECTS:
        patch_aspect(EG_LINEAGE, entry_id, AK_LINEAGE, _aspect(AT_LINEAGE, data))

    log.info('Done. 26 entries patched with structured aspects.')


if __name__ == '__main__':
    main()
