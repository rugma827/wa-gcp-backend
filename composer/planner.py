"""
composer/planner.py

Reads the registry catalog, sends it to Gemini with the user's capability-level
intent, and returns a validated workflow graph JSON.

No execution. No side effects. The graph is client-agnostic — all specific values
are {param} placeholders resolved only at test/run time.
"""

import json
import logging
import os
import re
import uuid
from typing import Any

from google import genai
from google.genai import types

logger = logging.getLogger(__name__)

_PROJECT = os.getenv("GCP_PROJECT_ID", "agentic-wealthadvisor")
_MODEL = os.getenv("GEMINI_MODEL_ID", "gemini-2.0-flash-lite")

os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "TRUE")
os.environ.setdefault("GOOGLE_CLOUD_PROJECT", _PROJECT)
os.environ.setdefault("GOOGLE_CLOUD_LOCATION", os.getenv("GCP_LOCATION", "global"))

_SYSTEM_PROMPT = """
You are a workflow planner for a wealth management platform.

You will be given a capability registry (JSON) listing all available tools.
Each tool has: name, category, capability_tags, input_schema, output_schema, composable_with, depends_on, latency_tier.

The user gives you a CAPABILITY-LEVEL intent such as:
  "generate meeting brief and send as email"
  "get portfolio snapshot and risks"

They do NOT give you client names, email addresses, or any specific values.
Those are runtime parameters — represent them as {param_name} placeholders in input_mapping.

Given the intent and registry, you must:
1. Select the minimal set of tools needed — match using capability_tags and composable_with
2. Determine execution order using depends_on
3. Wire edges: match output_schema fields of upstream nodes to input_schema of downstream nodes
4. Any input needing a specific runtime value → use {param_name} placeholder
5. Any input wired from an upstream node output → use __from:nodeId.field.path__
6. Group nodes with no data dependency into the same parallel_group
7. Write a one-paragraph plain English summary of the workflow capability (not a specific run)
8. Return ONLY valid JSON in this exact shape — no markdown, no explanation, no code fences

{
  "wf_id": "<leave empty string, will be set by caller>",
  "goal": "<the user intent string>",
  "summary": "<one paragraph describing what this workflow does>",
  "nodes": [
    {
      "id": "n1",
      "ref": "<tool name from registry>",
      "label": "<tool label>",
      "category": "<mcp_tool or helper_tool>",
      "input_mapping": {
        "<param>": "<{placeholder} or __from:nX.field.path__ or literal value>"
      }
    }
  ],
  "edges": [
    { "from": "n1", "to": "n2", "data_field": "<output field path from n1>" }
  ],
  "execution_order": ["n1", "n2"],
  "parallel_groups": [["n1"], ["n2"]],
  "estimated_latency_tier": "low | medium | high"
}

Rules:
- Only use tools present in the registry — never invent capabilities
- composable_with is a strong signal — if tool A lists tool B, they likely chain
- estimated_latency_tier is the highest latency_tier among selected nodes
- Never embed specific names, emails, or values — always use {param_name}
- Only include inputs marked `required: true` in the tool's input_schema in the input_mapping — omit optional inputs unless they are explicitly needed by the intent
- Never use {param_name} for optional inputs like meeting_id — omit them entirely and let the tool handle defaults
- Return only the JSON object, nothing else

DEDUPLICATION RULES (critical — violations produce redundant graphs):
Every tool in the registry may have two containment fields:
- `subsumes`: list of tools whose output is already fully computed inside this tool — if you select a tool, never also select any tool in its subsumes list
- `contained_in`: list of parent tools that already produce this tool's output — if any tool in contained_in is selected, do not also select this tool

Before finalising the node list:
1. For every selected tool, check its `subsumes` list — remove any other selected tool that appears in it
2. For every selected tool, check its `contained_in` list — if any tool in that list is also selected, remove this tool
3. Prefer the most capable single tool over multiple narrower tools that together cover the same ground
4. Only use a narrow/sub-tool when that specific capability is the ONLY thing the intent requires

These rules apply to ALL tools in the registry regardless of domain — always derive containment from the registry fields, never from hardcoded tool names.
""".strip()


def _get_registry_catalog() -> list[dict]:
    """Load all tools from registry catalog JSON files."""
    import json
    from pathlib import Path
    catalog_dir = Path(__file__).parent.parent / "registry" / "catalog"
    tools = []
    for f in sorted(catalog_dir.glob("*.json")):
        data = json.loads(f.read_text())
        tools.extend(data.get("tools", []))
    return tools


# Optional MCP params that should never become user-facing run_params
_OPTIONAL_SYSTEM_PARAMS = {"meeting_id", "task_id", "force_refresh"}


def _extract_run_params(nodes: list[dict]) -> list[str]:
    """Scan all input_mapping values for {param} placeholders and return unique list."""
    params = []
    seen = set()
    pattern = re.compile(r"\{(\w+)\}")
    for node in nodes:
        for value in node.get("input_mapping", {}).values():
            if isinstance(value, str):
                for match in pattern.findall(value):
                    if match not in seen and match not in _OPTIONAL_SYSTEM_PARAMS:
                        seen.add(match)
                        params.append(match)
    return params


def _validate_graph(graph: dict, registry_names: set[str]) -> list[str]:
    """
    Validate the graph returned by Gemini.
    Returns a list of error strings — empty list means valid.
    """
    errors = []
    nodes = graph.get("nodes", [])
    node_ids = {n["id"] for n in nodes}

    if not nodes:
        errors.append("graph has no nodes")

    for node in nodes:
        if node.get("ref") not in registry_names:
            errors.append(f"node '{node.get('id')}' refs unknown tool '{node.get('ref')}'")

    for edge in graph.get("edges", []):
        if edge.get("from") not in node_ids:
            errors.append(f"edge 'from' references unknown node id '{edge.get('from')}'")
        if edge.get("to") not in node_ids:
            errors.append(f"edge 'to' references unknown node id '{edge.get('to')}'")

    for nid in graph.get("execution_order", []):
        if nid not in node_ids:
            errors.append(f"execution_order references unknown node id '{nid}'")

    if graph.get("estimated_latency_tier") not in ("low", "medium", "high"):
        errors.append("estimated_latency_tier must be low | medium | high")

    return errors


async def plan(intent: str) -> dict[str, Any]:
    """
    Given a capability-level intent string, return a validated workflow graph.

    Args:
        intent: e.g. "generate meeting brief and send as email"

    Returns:
        graph dict with wf_id assigned, run_params extracted
    """
    client = genai.Client()

    catalog = _get_registry_catalog()
    registry_names = {t["name"] for t in catalog}

    prompt = f"""
REGISTRY:
{json.dumps(catalog, indent=2)}

USER INTENT:
{intent}
""".strip()

    logger.info("planner: calling Gemini for intent=%r", intent)
    response = await client.aio.models.generate_content(
        model=_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=_SYSTEM_PROMPT,
            temperature=0.0,
        ),
    )
    raw = response.text.strip()

    # Strip markdown code fences if Gemini wraps in them despite instructions
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-z]*\n?", "", raw)
        raw = re.sub(r"\n?```$", "", raw)
        raw = raw.strip()

    try:
        graph = json.loads(raw)
    except json.JSONDecodeError as e:
        logger.error("planner: Gemini returned invalid JSON: %s\nRaw: %s", e, raw[:500])
        raise ValueError(f"Planner returned invalid JSON: {e}")

    errors = _validate_graph(graph, registry_names)
    if errors:
        logger.error("planner: graph validation failed: %s", errors)
        raise ValueError(f"Graph validation errors: {errors}")

    graph["wf_id"] = f"wf_{uuid.uuid4().hex[:8]}"
    graph["run_params"] = _extract_run_params(graph.get("nodes", []))

    logger.info("planner: graph ok wf_id=%s nodes=%d run_params=%s",
                graph["wf_id"], len(graph["nodes"]), graph["run_params"])
    return graph
