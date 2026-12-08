"""Seed all 15 EvaluationScenario rows into BQ evaluation_scenario table.

Run on startup or via /monitor/seed endpoint.
Uses MERGE on scenario_id — safe to re-run.
Detection/signal queries are plain SQL (BQ dialect) stored as strings.
"""

from client_monitor.tools.bq_tool import bq_write
from client_monitor.tools.cs_tool import _cs_table

ACTION_TYPES = [
    "ACT_DEPLOY_CASH", "ACT_KYC_REVERIFY", "ACT_SCHEDULE_CHECKIN",
    "ACT_REASSURANCE_CALL", "ACT_CREDIT_REVIEW", "ACT_GOAL_REPLAN",
    "ACT_REBALANCE", "ACT_CALL_TODAY", "ACT_MARKET_REVIEW",
]

# All detection/signal queries use BQ SQL dialect.
# $today and $client_id are replaced at runtime by action_agent (string replace).

SCENARIOS = [
    {
        "scenario_id": "cash_drag_severe",
        "risk_type": "severe_cash_drag",
        "label": "Severe Cash Drag",
        "weight": 20,
        "action_id": "ACT_DEPLOY_CASH",
        "pre_compute_query": None,
        "pre_compute_type": "sql",
        "detection_query": (
            "SELECT client_id FROM `client` "
            "WHERE cash_balance IS NOT NULL AND net_worth IS NOT NULL "
            "AND net_worth > 0 AND cash_balance / net_worth > 0.30"
        ),
        "signal_query": (
            "SELECT ROUND(100.0 * cash_balance / net_worth) AS signal_value, "
            "CONCAT(CAST(ROUND(100.0 * cash_balance / net_worth) AS STRING), "
            "'% of net worth in cash — exceeds 30% threshold') AS signal_detail, "
            "CONCAT('cash_balance=', CAST(CAST(cash_balance AS INT64) AS STRING), "
            "', net_worth=', CAST(CAST(net_worth AS INT64) AS STRING)) AS evidence "
            "FROM `client` WHERE client_id = '$client_id'"
        ),
        "execution_order": 10,
        "active": True,
        "version": "v1.0",
    },
    {
        "scenario_id": "cash_drag_moderate",
        "risk_type": "cash_drag",
        "label": "Moderate Cash Drag",
        "weight": 12,
        "action_id": "ACT_DEPLOY_CASH",
        "pre_compute_query": None,
        "pre_compute_type": "sql",
        "detection_query": (
            "SELECT client_id FROM `client` "
            "WHERE cash_balance IS NOT NULL AND net_worth IS NOT NULL "
            "AND net_worth > 0 "
            "AND cash_balance / net_worth > 0.15 "
            "AND cash_balance / net_worth <= 0.30"
        ),
        "signal_query": (
            "SELECT ROUND(100.0 * cash_balance / net_worth) AS signal_value, "
            "CONCAT(CAST(ROUND(100.0 * cash_balance / net_worth) AS STRING), "
            "'% of net worth in cash — above 15% threshold') AS signal_detail, "
            "CONCAT('cash_balance=', CAST(CAST(cash_balance AS INT64) AS STRING), "
            "', net_worth=', CAST(CAST(net_worth AS INT64) AS STRING)) AS evidence "
            "FROM `client` WHERE client_id = '$client_id'"
        ),
        "execution_order": 11,
        "active": True,
        "version": "v1.0",
    },
    {
        "scenario_id": "kyc_expired",
        "risk_type": "kyc_expired",
        "label": "KYC Expired",
        "weight": 10,
        "action_id": "ACT_KYC_REVERIFY",
        "pre_compute_query": None,
        "pre_compute_type": "sql",
        "detection_query": (
            "SELECT client_id FROM `client` "
            "WHERE kyc_status = 'Verified' AND last_verified_date IS NOT NULL "
            "AND DATE_DIFF($today, DATE(last_verified_date), DAY) > 365"
        ),
        "signal_query": (
            "SELECT CAST(DATE_DIFF($today, DATE(last_verified_date), DAY) AS FLOAT64) AS signal_value, "
            "CONCAT('KYC expired ', CAST(DATE_DIFF($today, DATE(last_verified_date), DAY) AS STRING), "
            "' days ago — re-verification required') AS signal_detail, "
            "CONCAT('last_verified_date=', CAST(last_verified_date AS STRING), "
            "', days_overdue=', CAST(DATE_DIFF($today, DATE(last_verified_date), DAY) AS STRING)) AS evidence "
            "FROM `client` WHERE client_id = '$client_id'"
        ),
        "execution_order": 20,
        "active": True,
        "version": "v1.0",
    },
    {
        "scenario_id": "interaction_silence",
        "risk_type": "interaction_silence",
        "label": "Interaction Silence",
        "weight": 5,
        "action_id": "ACT_SCHEDULE_CHECKIN",
        "pre_compute_query": None,
        "pre_compute_type": "sql",
        "detection_query": (
            "SELECT c.client_id FROM `client` c "
            "WHERE NOT EXISTS ("
            "  SELECT 1 FROM `interaction` i "
            "  WHERE i.client_id = c.client_id "
            "  AND i.date >= DATE_SUB($today, INTERVAL 90 DAY))"
        ),
        "signal_query": (
            "SELECT CAST(COALESCE(DATE_DIFF($today, MAX(i.date), DAY), 999) AS FLOAT64) AS signal_value, "
            "CONCAT('No interaction recorded in ', "
            "CAST(COALESCE(DATE_DIFF($today, MAX(i.date), DAY), 999) AS STRING), ' days') AS signal_detail, "
            "CONCAT('last_interaction=', COALESCE(CAST(MAX(i.date) AS STRING), 'never')) AS evidence "
            "FROM `client` c LEFT JOIN `interaction` i ON i.client_id = c.client_id "
            "WHERE c.client_id = '$client_id'"
        ),
        "execution_order": 30,
        "active": True,
        "version": "v1.0",
    },
    {
        "scenario_id": "sentiment_trend_negative",
        "risk_type": "sentiment_trend_negative",
        "label": "Negative Sentiment Trend",
        "weight": 18,
        "action_id": "ACT_REASSURANCE_CALL",
        "pre_compute_query": None,
        "pre_compute_type": "sql",
        "detection_query": (
            "WITH ranked AS ("
            "  SELECT client_id, sentiment, "
            "  ROW_NUMBER() OVER (PARTITION BY client_id ORDER BY date DESC) AS rn "
            "  FROM `interaction`"
            "), last2 AS ("
            "  SELECT client_id, sentiment, rn FROM ranked WHERE rn <= 2"
            "), counts AS ("
            "  SELECT client_id, "
            "  COUNTIF(sentiment IN ('anxious','risk_averse','worried','frustrated')) AS neg_count, "
            "  COUNT(*) AS total "
            "  FROM last2 GROUP BY client_id"
            ") "
            "SELECT client_id FROM counts WHERE neg_count = 2 AND total = 2"
        ),
        "signal_query": (
            "WITH ranked AS ("
            "  SELECT sentiment, ROW_NUMBER() OVER (ORDER BY date DESC) AS rn "
            "  FROM `interaction` WHERE client_id = '$client_id'"
            ") "
            "SELECT 2.0 AS signal_value, "
            "CONCAT('Last 2 interactions: ', "
            "MAX(CASE WHEN rn=1 THEN sentiment END), ' / ', "
            "MAX(CASE WHEN rn=2 THEN sentiment END)) AS signal_detail, "
            "CONCAT('sentiments=', "
            "MAX(CASE WHEN rn=1 THEN sentiment END), ',', "
            "MAX(CASE WHEN rn=2 THEN sentiment END)) AS evidence "
            "FROM ranked WHERE rn <= 2"
        ),
        "execution_order": 40,
        "active": True,
        "version": "v1.0",
    },
    {
        "scenario_id": "critical_credit_score",
        "risk_type": "critical_credit_score",
        "label": "Critical Credit Score",
        "weight": 25,
        "action_id": "ACT_CREDIT_REVIEW",
        "pre_compute_query": None,
        "pre_compute_type": "sql",
        "detection_query": (
            "SELECT client_id FROM `client` "
            "WHERE credit_score IS NOT NULL AND credit_score < 500"
        ),
        "signal_query": (
            "SELECT CAST(credit_score AS FLOAT64) AS signal_value, "
            "CONCAT('Credit score ', CAST(credit_score AS STRING), ' — critical threshold (<500)') AS signal_detail, "
            "CONCAT('credit_score=', CAST(credit_score AS STRING)) AS evidence "
            "FROM `client` WHERE client_id = '$client_id'"
        ),
        "execution_order": 50,
        "active": True,
        "version": "v1.0",
    },
    {
        "scenario_id": "low_credit_score",
        "risk_type": "low_credit_score",
        "label": "Low Credit Score",
        "weight": 15,
        "action_id": "ACT_CREDIT_REVIEW",
        "pre_compute_query": None,
        "pre_compute_type": "sql",
        "detection_query": (
            "SELECT client_id FROM `client` "
            "WHERE credit_score IS NOT NULL "
            "AND credit_score >= 500 AND credit_score < 600"
        ),
        "signal_query": (
            "SELECT CAST(credit_score AS FLOAT64) AS signal_value, "
            "CONCAT('Credit score ', CAST(credit_score AS STRING), ' — below 600 threshold') AS signal_detail, "
            "CONCAT('credit_score=', CAST(credit_score AS STRING)) AS evidence "
            "FROM `client` WHERE client_id = '$client_id'"
        ),
        "execution_order": 51,
        "active": True,
        "version": "v1.0",
    },
    {
        "scenario_id": "goal_proximity_near_term",
        "risk_type": "goal_proximity_near_term",
        "label": "Goal Near Term",
        "weight": 20,
        "action_id": "ACT_GOAL_REPLAN",
        "pre_compute_query": None,
        "pre_compute_type": "sql",
        "detection_query": (
            "SELECT DISTINCT client_id FROM `investment_objective` "
            "WHERE target_date IS NOT NULL "
            "AND DATE_DIFF(DATE(target_date), $today, MONTH) >= 0 "
            "AND DATE_DIFF(DATE(target_date), $today, MONTH) <= 36"
        ),
        "signal_query": (
            "SELECT CAST(DATE_DIFF(DATE(target_date), $today, MONTH) AS FLOAT64) AS signal_value, "
            "CONCAT('Goal ', goal_id, ' (', type, ') target date in ', "
            "CAST(DATE_DIFF(DATE(target_date), $today, MONTH) AS STRING), ' months') AS signal_detail, "
            "CONCAT('goal_id=', goal_id, ', target_date=', CAST(target_date AS STRING), "
            "', months_remaining=', CAST(DATE_DIFF(DATE(target_date), $today, MONTH) AS STRING)) AS evidence "
            "FROM `investment_objective` "
            "WHERE client_id = '$client_id' "
            "AND DATE_DIFF(DATE(target_date), $today, MONTH) BETWEEN 0 AND 36 "
            "ORDER BY DATE_DIFF(DATE(target_date), $today, MONTH) ASC LIMIT 1"
        ),
        "execution_order": 60,
        "active": True,
        "version": "v1.0",
    },
    {
        "scenario_id": "goal_proximity_target_gap",
        "risk_type": "goal_proximity_target_gap",
        "label": "Goal Funding Gap",
        "weight": 12,
        "action_id": "ACT_GOAL_REPLAN",
        "pre_compute_query": None,
        "pre_compute_type": "sql",
        "detection_query": (
            "SELECT DISTINCT g.client_id "
            "FROM `investment_objective` g JOIN `client` c ON g.client_id = c.client_id "
            "WHERE g.target_amount IS NOT NULL AND c.net_worth IS NOT NULL AND c.net_worth > 0 "
            "AND g.target_amount > c.net_worth "
            "AND (g.target_amount - c.net_worth) / g.target_amount > 0.20"
        ),
        "signal_query": (
            "SELECT CAST(ROUND(100.0 * (g.target_amount - c.net_worth) / g.target_amount) AS FLOAT64) AS signal_value, "
            "CONCAT(CAST(ROUND(100.0*(g.target_amount-c.net_worth)/g.target_amount) AS STRING), "
            "'% gap: net worth $', CAST(CAST(c.net_worth AS INT64) AS STRING), "
            "' vs target $', CAST(CAST(g.target_amount AS INT64) AS STRING)) AS signal_detail, "
            "CONCAT('goal_id=', g.goal_id, ', net_worth=', CAST(CAST(c.net_worth AS INT64) AS STRING), "
            "', target_amount=', CAST(CAST(g.target_amount AS INT64) AS STRING)) AS evidence "
            "FROM `investment_objective` g JOIN `client` c ON g.client_id = c.client_id "
            "WHERE g.client_id = '$client_id' AND g.target_amount > c.net_worth "
            "ORDER BY (g.target_amount - c.net_worth) / g.target_amount DESC LIMIT 1"
        ),
        "execution_order": 61,
        "active": True,
        "version": "v1.0",
    },
    {
        "scenario_id": "ips_breach",
        "risk_type": "ips_breach",
        "label": "IPS Breach",
        "weight": 30,
        "action_id": "ACT_REBALANCE",
        "pre_compute_query": None,
        "pre_compute_type": "sql",
        "detection_query": (
            "WITH portfolio AS ("
            "  SELECT a.client_id, "
            "  SUM(CASE WHEN i.asset_class = 'Equity' THEN h.market_value ELSE 0 END) AS eq, "
            "  SUM(h.market_value) AS total "
            "  FROM `holding` h "
            "  JOIN `account` a ON h.account_id = a.account_id "
            "  JOIN `instrument` i ON h.instrument_id = i.instrument_id "
            "  GROUP BY a.client_id"
            "), ratios AS ("
            "  SELECT p.client_id, "
            "  CASE WHEN p.total > 0 THEN ROUND(100.0 * p.eq / p.total) ELSE 0 END AS equity_pct, "
            "  CASE c.stated_risk_tolerance "
            "    WHEN 'Conservative' THEN 30 WHEN 'Low Risk' THEN 30 "
            "    WHEN 'Conservative Income' THEN 30 "
            "    WHEN 'Moderate' THEN 75 ELSE 100 END AS max_equity "
            "  FROM portfolio p JOIN `client` c ON p.client_id = c.client_id"
            ") "
            "SELECT client_id FROM ratios WHERE equity_pct > max_equity"
        ),
        "signal_query": (
            "WITH portfolio AS ("
            "  SELECT SUM(CASE WHEN i.asset_class='Equity' THEN h.market_value ELSE 0 END) AS eq, "
            "  SUM(h.market_value) AS total "
            "  FROM `holding` h "
            "  JOIN `account` a ON h.account_id = a.account_id "
            "  JOIN `instrument` i ON h.instrument_id = i.instrument_id "
            "  WHERE a.client_id = '$client_id'"
            ") "
            "SELECT CAST(ROUND(100.0 * eq / total) AS FLOAT64) AS signal_value, "
            "CONCAT('Equity ', CAST(ROUND(100.0*eq/total) AS STRING), "
            "'% vs IPS max for risk tolerance') AS signal_detail, "
            "CONCAT('equity_pct=', CAST(ROUND(100.0*eq/total) AS STRING)) AS evidence "
            "FROM portfolio"
        ),
        "execution_order": 70,
        "active": True,
        "version": "v1.0",
    },
]

_BEHAVIOURAL_PRE_COMPUTE = (
    # Step 1 — baseline profile (interactions older than 60 days, within last year)
    "MERGE `behavioural_profile` T "
    "USING ("
    "  SELECT c.client_id, 'baseline' AS period, COUNT(i.interaction_id) AS n_events, "
    "  AVG(0.4*(CASE WHEN d.initiated_by='client' THEN 1.0 ELSE 0.0 END) "
    "    + 0.3*(CASE WHEN d.type='buy' THEN 1.0 ELSE 0.0 END) "
    "    + 0.3*(CASE WHEN i.sentiment IN ('excited','anxious') THEN 1.0 ELSE 0.0 END)) AS mean_heat, "
    "  STDDEV(0.4*(CASE WHEN d.initiated_by='client' THEN 1.0 ELSE 0.0 END) "
    "    + 0.3*(CASE WHEN d.type='buy' THEN 1.0 ELSE 0.0 END) "
    "    + 0.3*(CASE WHEN i.sentiment IN ('excited','anxious') THEN 1.0 ELSE 0.0 END)) AS std_heat, "
    "  DATE($today) AS computed_at "
    "  FROM `client` c "
    "  LEFT JOIN `interaction` i ON i.client_id = c.client_id "
    "    AND i.date >= DATE_SUB($today, INTERVAL 365 DAY) "
    "    AND i.date < DATE_SUB($today, INTERVAL 60 DAY) "
    "  LEFT JOIN `decision` d ON d.interaction_id = i.interaction_id "
    "  GROUP BY c.client_id"
    ") S ON T.profile_id = CONCAT(S.client_id, '_baseline') "
    "WHEN MATCHED THEN UPDATE SET "
    "  n_events=S.n_events, mean_heat=ROUND(S.mean_heat,3), "
    "  std_heat=ROUND(COALESCE(S.std_heat,0),3), computed_at=S.computed_at "
    "WHEN NOT MATCHED THEN INSERT "
    "  (profile_id, client_id, period, n_events, mean_heat, std_heat, computed_at) "
    "VALUES (CONCAT(S.client_id,'_baseline'), S.client_id, 'baseline', "
    "  S.n_events, ROUND(S.mean_heat,3), ROUND(COALESCE(S.std_heat,0),3), S.computed_at)"
    ";;;"
    # Step 2 — recent profile (last 60 days)
    "MERGE `behavioural_profile` T "
    "USING ("
    "  SELECT c.client_id, 'recent' AS period, COUNT(i.interaction_id) AS n_events, "
    "  AVG(0.4*(CASE WHEN d.initiated_by='client' THEN 1.0 ELSE 0.0 END) "
    "    + 0.3*(CASE WHEN d.type='buy' THEN 1.0 ELSE 0.0 END) "
    "    + 0.3*(CASE WHEN i.sentiment IN ('excited','anxious') THEN 1.0 ELSE 0.0 END)) AS mean_heat, "
    "  DATE($today) AS computed_at "
    "  FROM `client` c "
    "  LEFT JOIN `interaction` i ON i.client_id = c.client_id "
    "    AND i.date >= DATE_SUB($today, INTERVAL 60 DAY) "
    "  LEFT JOIN `decision` d ON d.interaction_id = i.interaction_id "
    "  GROUP BY c.client_id"
    ") S ON T.profile_id = CONCAT(S.client_id, '_recent') "
    "WHEN MATCHED THEN UPDATE SET "
    "  n_events=S.n_events, mean_heat=ROUND(S.mean_heat,3), computed_at=S.computed_at "
    "WHEN NOT MATCHED THEN INSERT "
    "  (profile_id, client_id, period, n_events, mean_heat, std_heat, computed_at) "
    "VALUES (CONCAT(S.client_id,'_recent'), S.client_id, 'recent', "
    "  S.n_events, ROUND(S.mean_heat,3), 0.0, S.computed_at)"
)

SCENARIOS += [
    {
        "scenario_id": "behavioural_anomaly",
        "risk_type": "behavioural_anomaly",
        "label": "Behavioural Anomaly",
        "weight": 40,
        "action_id": None,
        "pre_compute_query": _BEHAVIOURAL_PRE_COMPUTE,
        "pre_compute_type": "sql",
        "detection_query": (
            "SELECT b.client_id FROM `behavioural_profile` b "
            "JOIN `behavioural_profile` r ON r.client_id = b.client_id AND r.period = 'recent' "
            "WHERE b.period = 'baseline' AND b.n_events >= 10 "
            "AND (r.mean_heat - b.mean_heat) / GREATEST(b.std_heat, 0.10) >= 3.0"
        ),
        "signal_query": (
            "SELECT ROUND((r.mean_heat - b.mean_heat) / GREATEST(b.std_heat, 0.10), 2) AS signal_value, "
            "CONCAT('z=', CAST(ROUND((r.mean_heat-b.mean_heat)/GREATEST(b.std_heat,0.10),2) AS STRING), "
            "'σ vs 3σ threshold, ', CAST(b.n_events AS STRING), ' baseline events') AS signal_detail, "
            "CONCAT('z=', CAST(ROUND((r.mean_heat-b.mean_heat)/GREATEST(b.std_heat,0.10),2) AS STRING), "
            "', baseline_mean=', CAST(b.mean_heat AS STRING), ', recent_mean=', CAST(r.mean_heat AS STRING)) AS evidence "
            "FROM `behavioural_profile` b "
            "JOIN `behavioural_profile` r ON r.client_id = b.client_id AND r.period = 'recent' "
            "WHERE b.client_id = '$client_id' AND b.period = 'baseline'"
        ),
        "execution_order": 80,
        "active": True,
        "version": "v1.0",
    },
    {
        "scenario_id": "behaviour_ips_combined",
        "risk_type": "behaviour_ips_combined",
        "label": "Behaviour + IPS Combined",
        "weight": 0,
        "action_id": "ACT_CALL_TODAY",
        "pre_compute_query": None,
        "pre_compute_type": "sql",
        "detection_query": (
            "SELECT r1.client_id FROM `risk` r1 JOIN `risk` r2 ON r1.client_id = r2.client_id "
            "WHERE r1.type = 'behavioural_anomaly' AND r1.status = 'OPEN' AND r1.last_seen = $today "
            "AND r2.type = 'ips_breach' AND r2.status = 'OPEN' AND r2.last_seen = $today"
        ),
        "signal_query": (
            "SELECT 1.0 AS signal_value, "
            "CONCAT('Behaviour break (z=', CAST(r1.signal_value AS STRING), "
            "'σ) combined with IPS breach (', CAST(r2.signal_value AS STRING), '% equity)') AS signal_detail, "
            "CONCAT('behavioural_anomaly_signal=', CAST(r1.signal_value AS STRING), "
            "', ips_breach_signal=', CAST(r2.signal_value AS STRING)) AS evidence "
            "FROM `risk` r1 JOIN `risk` r2 ON r1.client_id = r2.client_id "
            "WHERE r1.client_id = '$client_id' "
            "AND r1.type = 'behavioural_anomaly' AND r2.type = 'ips_breach'"
        ),
        "execution_order": 90,
        "active": True,
        "version": "v1.0",
    },
    {
        "scenario_id": "market_exposure_risk",
        "risk_type": "market_exposure_risk",
        "label": "Market Exposure Risk",
        "weight": 15,
        "action_id": "ACT_MARKET_REVIEW",
        "pre_compute_query": None,
        "pre_compute_type": "market_simulation",
        "detection_query": (
            "SELECT sr.client_id FROM `simulation_result` sr "
            "JOIN `market_event` me ON sr.event_id = me.event_id "
            "WHERE me.state = 'ACTIVE' AND sr.p50_impact_pct < -3"
        ),
        "signal_query": (
            "SELECT ABS(sr.p50_impact_pct) AS signal_value, "
            "CONCAT('P50 portfolio impact: ', CAST(ROUND(sr.p50_impact_pct) AS STRING), "
            "'% from market event: ', me.title) AS signal_detail, "
            "CONCAT('event_id=', sr.event_id, ', p50_impact_pct=', CAST(sr.p50_impact_pct AS STRING), "
            "', p5=', CAST(sr.p5_impact_pct AS STRING), ', p95=', CAST(sr.p95_impact_pct AS STRING)) AS evidence "
            "FROM `simulation_result` sr JOIN `market_event` me ON sr.event_id = me.event_id "
            "WHERE sr.client_id = '$client_id' AND me.state = 'ACTIVE'"
        ),
        "execution_order": 100,
        "active": True,
        "version": "v1.0",
    },
    {
        "scenario_id": "goal_at_risk",
        "risk_type": "goal_at_risk",
        "label": "Goal At Risk",
        "weight": 10,
        "action_id": "ACT_GOAL_REPLAN",
        "pre_compute_query": None,
        "pre_compute_type": "sql",
        "detection_query": (
            "SELECT DISTINCT client_id FROM `goal_impact_assessment` WHERE at_risk = TRUE"
        ),
        "signal_query": (
            "SELECT CAST(gap_pct AS FLOAT64) AS signal_value, "
            "CONCAT('Goal ', goal_id, ' at risk: ', CAST(gap_pct AS STRING), "
            "'% gap post-event (P50 scenario)') AS signal_detail, "
            "CONCAT('goal_id=', goal_id, ', gap_pct=', CAST(gap_pct AS STRING), "
            "', post_event_net_worth_p50=', CAST(CAST(post_event_net_worth_p50 AS INT64) AS STRING)) AS evidence "
            "FROM `goal_impact_assessment` "
            "WHERE client_id = '$client_id' AND at_risk = TRUE "
            "ORDER BY gap_pct DESC LIMIT 1"
        ),
        "execution_order": 101,
        "active": True,
        "version": "v1.0",
    },
    {
        "scenario_id": "concentration_risk",
        "risk_type": "concentration_risk",
        "label": "Sector Concentration Risk",
        "weight": 10,
        "action_id": "ACT_REBALANCE",
        "pre_compute_query": None,
        "pre_compute_type": "sql",
        "detection_query": (
            "SELECT sr.client_id FROM `simulation_result` sr "
            "JOIN `market_event` me ON sr.event_id = me.event_id "
            "WHERE me.state = 'ACTIVE' AND sr.max_sector_exposure_pct > 50"
        ),
        "signal_query": (
            "SELECT ROUND(sr.max_sector_exposure_pct) AS signal_value, "
            "CONCAT('Max sector exposure ', CAST(ROUND(sr.max_sector_exposure_pct) AS STRING), "
            "'% — exceeds 50% concentration threshold') AS signal_detail, "
            "CONCAT('max_sector=', sr.max_sector_name, "
            "', exposure_pct=', CAST(ROUND(sr.max_sector_exposure_pct) AS STRING)) AS evidence "
            "FROM `simulation_result` sr JOIN `market_event` me ON sr.event_id = me.event_id "
            "WHERE sr.client_id = '$client_id' AND me.state = 'ACTIVE'"
        ),
        "execution_order": 102,
        "active": True,
        "version": "v1.0",
    },
]


def _esc(val: str | None) -> str:
    """Escape a string value for inline SQL."""
    if val is None:
        return "NULL"
    return "'" + val.replace("'", "\\'") + "'"


def _qualify(query: str | None) -> str | None:
    """Replace bare `table` references with fully-qualified project.dataset.table names."""
    if not query:
        return query
    tables = [
        "behavioural_profile", "client", "interaction", "decision",
        "risk", "account", "holding", "instrument", "investment_objective",
        "investment_policy_statement", "life_event", "life_context",
        "action_execution", "client_state", "market_event", "market_impact",
        "simulation_result", "goal_impact_assessment", "evaluation_scenario",
    ]
    for t in tables:
        query = query.replace(f"`{t}`", _cs_table(t))
    return query


def seed_scenarios() -> int:
    """Seed all EvaluationScenario rows into BQ. Returns count seeded.

    Uses DELETE + single INSERT for all rows — 2 BQ jobs instead of 15.
    """
    es_tbl = _cs_table("evaluation_scenario")

    # Resolve all table refs once (avoids repeated Dataplex calls inside _qualify)
    qualified_scenarios = [
        {
            **s,
            "pre_compute_query": _qualify(s.get("pre_compute_query")),
            "detection_query":   _qualify(s["detection_query"]),
            "signal_query":      _qualify(s["signal_query"]),
        }
        for s in SCENARIOS
    ]

    value_rows = ",\n".join(
        f"({_esc(s['scenario_id'])}, {_esc(s['risk_type'])}, {_esc(s['label'])}, "
        f"{s['weight']}, {_esc(s.get('action_id'))}, "
        f"{_esc(s.get('pre_compute_query'))}, {_esc(s.get('pre_compute_type', 'sql'))}, "
        f"{_esc(s['detection_query'])}, {_esc(s['signal_query'])}, "
        f"{s['execution_order']}, {str(s['active']).upper()}, {_esc(s['version'])})"
        for s in qualified_scenarios
    )

    bq_write(f"DELETE FROM {es_tbl} WHERE TRUE")
    bq_write(f"""
        INSERT INTO {es_tbl}
            (scenario_id, risk_type, label, weight, action_id,
             pre_compute_query, pre_compute_type, detection_query,
             signal_query, execution_order, active, version)
        VALUES {value_rows}
    """)

    return len(SCENARIOS)
