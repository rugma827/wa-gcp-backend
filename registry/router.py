import json
from pathlib import Path

from fastapi import APIRouter, HTTPException

from registry.schemas import CatalogResponse, ToolEntry

router = APIRouter(prefix="/registry", tags=["Registry"])

_CATALOG_DIR = Path(__file__).parent / "catalog"


def _load_catalog() -> list[ToolEntry]:
    tools: list[ToolEntry] = []
    for json_file in sorted(_CATALOG_DIR.glob("*.json")):
        data = json.loads(json_file.read_text())
        for entry in data.get("tools", []):
            tools.append(ToolEntry(**entry))
    return tools


@router.get("/catalog", response_model=CatalogResponse)
def get_catalog():
    tools = _load_catalog()
    return CatalogResponse(tools=tools, total=len(tools))


@router.get("/tools/{name}", response_model=ToolEntry)
def get_tool(name: str):
    for tool in _load_catalog():
        if tool.name == name:
            return tool
    raise HTTPException(status_code=404, detail=f"Tool '{name}' not found in registry")
