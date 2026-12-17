"""
composer/codegen.py

Generates a fully self-contained wf_{id}.py from an approved workflow graph
and uploads it to GCS bucket COMPOSER_CODEGEN_BUCKET.

The generated file has zero imports from composer.* — it inlines all
resolution, MCP call, helper call, and graph-walking logic directly.
"""

import os
import textwrap
from typing import Any

from google.cloud import storage

_BUCKET = os.getenv("COMPOSER_CODEGEN_BUCKET", "wa-intent-composer")

# ── Inlined runtime template ──────────────────────────────────────────────────
# This block is embedded verbatim into every generated file.
# It must not import anything from composer.*

_RUNTIME_TEMPLATE = '''
import asyncio
import importlib
import json
import logging
import os
import re
import uuid
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_MCP_URL = os.getenv("MCP_SERVER_URL", "https://meeting-prep-mcp-675909555324.us-west1.run.app/mcp")

_HELPER_REGISTRY = {
    "get_calendar_events": ("Helper_tools.calendar_tool", "get_calendar_events"),
    "compose_email_body":  ("Helper_tools.email_tool",    "compose_email_body"),
    "send_email":          ("Helper_tools.email_tool",    "send_email"),
}


def _resolve_value(value: Any, params: dict, outputs: dict) -> Any:
    if not isinstance(value, str):
        return value
    if value == "__runtime_uuid__":
        return uuid.uuid4().hex
    if value.startswith("__from:") and value.endswith("__"):
        parts = value[7:-2].split(".")
        result = outputs.get(parts[0], {})
        for part in parts[1:]:
            result = result.get(part) if isinstance(result, dict) else None
        return result
    return re.sub(r"\\{(\\w+)\\}", lambda m: str(params.get(m.group(1), m.group(0))), value)


def _resolve_inputs(input_mapping: dict, params: dict, outputs: dict) -> dict:
    return {k: _resolve_value(v, params, outputs) for k, v in input_mapping.items()}


async def _call_mcp(tool_name: str, arguments: dict) -> dict:
    payload = {
        "jsonrpc": "2.0",
        "id": uuid.uuid4().hex,
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": arguments},
    }
    async with httpx.AsyncClient(timeout=3600) as client:
        resp = await client.post(
            _MCP_URL,
            json=payload,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        )
        resp.raise_for_status()
        body = resp.json()
        content = body.get("result", {}).get("content", [])
        text = next((c["text"] for c in content if c.get("type") == "text"), None)
        if text:
            try:
                return json.loads(text)
            except Exception:
                return {"reply": text}
        return body.get("result", {})


async def _call_helper(tool_name: str, arguments: dict) -> dict:
    entry = _HELPER_REGISTRY.get(tool_name)
    if not entry:
        raise ValueError(f"Unknown helper tool: {tool_name}")
    module_path, fn_name = entry
    module = importlib.import_module(module_path)
    return await getattr(module, fn_name)(**arguments)


async def _execute_node(node: dict, params: dict, outputs: dict) -> Any:
    resolved = _resolve_inputs(node.get("input_mapping", {}), params, outputs)
    logger.info("wf: node %s (%s)", node["id"], node["ref"])
    if node.get("category", "mcp_tool") == "mcp_tool":
        return await _call_mcp(node["ref"], resolved)
    return await _call_helper(node["ref"], resolved)


async def _run_graph(graph: dict, params: dict) -> dict:
    nodes_by_id = {n["id"]: n for n in graph.get("nodes", [])}
    groups = graph.get("parallel_groups") or [[nid] for nid in graph.get("execution_order", list(nodes_by_id))]
    outputs: dict[str, Any] = {}
    for group in groups:
        valid = [(nid, nodes_by_id[nid]) for nid in group if nid in nodes_by_id]
        results = await asyncio.gather(*[_execute_node(n, params, outputs) for _, n in valid], return_exceptions=True)
        for (nid, _), result in zip(valid, results):
            outputs[nid] = {"error": str(result)} if isinstance(result, Exception) else result
    return {"status": "done", "outputs": outputs}
'''


# ── Codegen ───────────────────────────────────────────────────────────────────

def _render_py(graph: dict) -> str:
    wf_id = graph["wf_id"]
    return textwrap.dedent(f"""\
        \"\"\"
        Generated workflow: {wf_id}
        Goal: {graph.get('goal', '')}
        DO NOT EDIT — regenerated on every approve.
        \"\"\"
        {_RUNTIME_TEMPLATE}

        _GRAPH = {repr(graph)}


        async def execute(params: dict) -> dict:
            return await _run_graph(_GRAPH, params)
    """)


def _gcs_path(wf_id: str) -> str:
    return f"workflows/{wf_id}.py"


def upload_workflow(graph: dict) -> str:
    """Generate wf_{id}.py, upload to GCS, return the GCS URI."""
    code = _render_py(graph)
    client = storage.Client()
    blob = client.bucket(_BUCKET).blob(_gcs_path(graph["wf_id"]))
    blob.upload_from_string(code.encode(), content_type="text/x-python")
    return f"gs://{_BUCKET}/{_gcs_path(graph['wf_id'])}"


def download_workflow_code(wf_id: str) -> str:
    """Download the generated .py source for wf_id from GCS."""
    client = storage.Client()
    return client.bucket(_BUCKET).blob(_gcs_path(wf_id)).download_as_text()
