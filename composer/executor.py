"""
composer/executor.py

Walks an approved workflow graph and executes it with runtime params.

- Reads the graph from Firestore (active_version)
- Executes nodes in parallel_groups order
- Resolves {param} placeholders from runtime params
- Resolves __from:nX.field.path__ from upstream node outputs
- Calls mcp_tool nodes via HTTP (MCP JSON-RPC)
- Calls helper_tool nodes via direct import
"""

import asyncio
import json
import logging
import os
import uuid
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_MCP_URL = os.getenv("MCP_SERVER_URL", "https://meeting-prep-mcp-675909555324.us-west1.run.app/mcp")

# Map helper tool name → (module, function)
_HELPER_REGISTRY = {
    "get_calendar_events":  ("Helper_tools.calendar_tool", "get_calendar_events"),
    "compose_email_body":   ("Helper_tools.email_tool",    "compose_email_body"),
    "send_email":           ("Helper_tools.email_tool",    "send_email"),
}


# ── Input resolution ──────────────────────────────────────────────────────────

def _resolve_value(value: Any, params: dict, outputs: dict) -> Any:
    """
    Resolve a single input_mapping value:
      - {param_name}           → params["param_name"]
      - __from:nX.field.path__ → outputs["nX"]["field"]["path"]
      - __runtime_uuid__       → fresh uuid hex
      - anything else          → returned as-is
    """
    if not isinstance(value, str):
        return value

    if value == "__runtime_uuid__":
        return uuid.uuid4().hex

    if value.startswith("__from:") and value.endswith("__"):
        path = value[7:-2]  # strip __from: and __
        parts = path.split(".")
        node_id = parts[0]
        node_output = outputs.get(node_id, {})
        result = node_output
        for part in parts[1:]:
            if isinstance(result, dict):
                result = result.get(part)
            else:
                result = None
                break
        return result

    # Replace all {param_name} occurrences in the string
    import re
    def _sub(m):
        key = m.group(1)
        return str(params.get(key, m.group(0)))
    return re.sub(r"\{(\w+)\}", _sub, value)


def _resolve_inputs(input_mapping: dict, params: dict, outputs: dict) -> dict:
    return {k: _resolve_value(v, params, outputs) for k, v in input_mapping.items()}


# ── MCP tool call ─────────────────────────────────────────────────────────────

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


# ── Helper tool call ──────────────────────────────────────────────────────────

async def _call_helper(tool_name: str, arguments: dict) -> dict:
    entry = _HELPER_REGISTRY.get(tool_name)
    if not entry:
        raise ValueError(f"Unknown helper tool: {tool_name}")
    module_path, fn_name = entry
    import importlib
    module = importlib.import_module(module_path)
    fn = getattr(module, fn_name)
    return await fn(**arguments)


# ── Node execution ────────────────────────────────────────────────────────────

async def _execute_node(node: dict, params: dict, outputs: dict) -> Any:
    node_id = node["id"]
    tool_name = node["ref"]
    category = node.get("category", "mcp_tool")
    input_mapping = node.get("input_mapping", {})

    resolved = _resolve_inputs(input_mapping, params, outputs)
    logger.info("executor: running node %s (%s) inputs=%s", node_id, tool_name, list(resolved.keys()))

    if category == "mcp_tool":
        return await _call_mcp(tool_name, resolved)
    elif category == "helper_tool":
        return await _call_helper(tool_name, resolved)
    else:
        raise ValueError(f"Unknown category '{category}' for node {node_id}")


# ── Graph walker ──────────────────────────────────────────────────────────────

async def execute(graph: dict, params: dict) -> dict:
    """
    Execute a workflow graph with the given runtime params.

    Args:
        graph:  The graph dict from Firestore versions/{active_version}/graph
        params: Runtime param values e.g. {"client_name": "John", "recipient_email": "..."}

    Returns:
        { "status": "done", "outputs": { "n1": {...}, "n2": {...}, ... } }
    """
    nodes_by_id = {n["id"]: n for n in graph.get("nodes", [])}
    parallel_groups = graph.get("parallel_groups", [])

    # Fall back to sequential if no parallel_groups
    if not parallel_groups:
        parallel_groups = [[nid] for nid in graph.get("execution_order", list(nodes_by_id.keys()))]

    outputs: dict[str, Any] = {}

    for group in parallel_groups:
        tasks = []
        node_ids = []
        for node_id in group:
            node = nodes_by_id.get(node_id)
            if not node:
                logger.warning("executor: node %s in parallel_group not found in nodes list", node_id)
                continue
            tasks.append(_execute_node(node, params, outputs))
            node_ids.append(node_id)

        results = await asyncio.gather(*tasks, return_exceptions=True)

        for node_id, result in zip(node_ids, results):
            if isinstance(result, Exception):
                logger.error("executor: node %s failed: %s", node_id, result)
                outputs[node_id] = {"error": str(result)}
            else:
                outputs[node_id] = result
                logger.info("executor: node %s completed", node_id)

    return {"status": "done", "outputs": outputs}
