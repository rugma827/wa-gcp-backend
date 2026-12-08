"""skill_runner_tool.py — replaces Strands @tool + run_cypher with BQ SQL execution.

Skills are SKILL.md files whose SQL blocks are loaded by skill_loader.
run_skill() executes each SQL step via bq_query and returns the last step's rows.
"""

from typing import Any

from client_monitor.skill_loader import load_skills
from client_monitor.tools.bq_tool import bq_query

_skills_cache: dict | None = None


def _get_skills() -> dict:
    global _skills_cache
    if _skills_cache is None:
        _skills_cache = load_skills()
    return _skills_cache


def run_skill(skill_name: str, today: str) -> list[dict[str, Any]]:
    """Execute all SQL steps for a named skill, passing $today as a parameter.

    Returns the result rows from the final step (evidence rows).
    """
    skills = _get_skills()
    if skill_name not in skills:
        return [{"error": f"Skill '{skill_name}' not found. Available: {list(skills.keys())}"}]

    steps = skills[skill_name]["cypher_steps"]
    last_result: list[dict] = []
    for i, sql in enumerate(steps):
        parameterised = sql.replace("$today", f"'{today}'")
        last_result = bq_query(parameterised)
        print(f"[SKILL] {skill_name} step {i + 1}/{len(steps)} — {len(last_result)} rows")
    return last_result
