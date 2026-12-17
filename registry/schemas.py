from typing import Any
from pydantic import BaseModel


class ToolEntry(BaseModel):
    name: str
    category: str                    # mcp_tool | helper_tool
    label: str
    description: str
    capability_tags: list[str]
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    composable_with: list[str]
    depends_on: list[str]
    latency_tier: str                # low | medium | high
    subsumes: list[str] = []         # tools whose output is already included in this tool
    contained_in: list[str] = []     # parent tools that already produce this tool's output
    domain: str = "utility"
    requires_oauth: bool = False


class CatalogResponse(BaseModel):
    tools: list[ToolEntry]
    total: int
