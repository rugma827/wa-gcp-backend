import re
from pathlib import Path
from typing import Dict, List

import yaml

from client_monitor.config import SKILLS_DIR


def _extract_sql_blocks(md_text: str) -> List[str]:
    """Extract ```sql (or ```cypher) blocks, split on ;;;, skip comment-only blocks."""
    raw = re.findall(r"```(?:sql|cypher)\n(.*?)```", md_text, re.DOTALL)
    statements = []
    for block in raw:
        for stmt in re.split(r";;;\s*\n", block):
            stmt = stmt.strip().rstrip(";")
            non_comment = [
                l for l in stmt.splitlines()
                if l.strip() and not l.strip().startswith("--") and not l.strip().startswith("/")
            ]
            if non_comment:
                statements.append(stmt)
    return statements


def _extract_weights(md_text: str) -> Dict[str, int]:
    """Parse the ## Weights yaml block from a SKILL.md."""
    match = re.search(r"## Weights\s*```yaml\n(.*?)```", md_text, re.DOTALL)
    if not match:
        return {}
    return {k: int(v) for k, v in yaml.safe_load(match.group(1)).items()}


def load_skills() -> Dict[str, dict]:
    """Auto-discover all SKILL.md files under skills/.

    Returns dict keyed by skill name with raw md + extracted SQL steps + weights.
    """
    skills = {}
    for skill_file in SKILLS_DIR.rglob("SKILL.md"):
        skill_name = skill_file.parent.name
        md_text = skill_file.read_text(encoding="utf-8")
        skills[skill_name] = {
            "name": skill_name,
            "md": md_text,
            "cypher_steps": _extract_sql_blocks(md_text),  # key kept for compat
            "weights": _extract_weights(md_text),
        }
    return skills


def load_conventions() -> Dict[str, List[str]]:
    """Load conventions.md and return named query groups."""
    conv_file = SKILLS_DIR / "_shared" / "conventions.md"
    md_text = conv_file.read_text(encoding="utf-8")
    blocks = _extract_sql_blocks(md_text)
    return {
        "seed_catalog": [blocks[0]] if len(blocks) > 0 else [],
        "rollup":       blocks[1:3] if len(blocks) >= 3 else blocks[1:],
        "priority_list": [blocks[3]] if len(blocks) > 3 else [],
    }
