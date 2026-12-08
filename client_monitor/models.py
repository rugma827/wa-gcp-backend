from typing import Any, Dict, List, Optional
from pydantic import BaseModel


class TicketInfo(BaseModel):
    exec_id: str
    action: str
    status: str
    justification: str


class StateSnapshot(BaseModel):
    tier: str
    priority_score: int
    open_risks: List[str]
    next_best_actions: List[str]


class ClientProfile(BaseModel):
    net_worth: Optional[float] = None
    credit_score: Optional[int] = None
    stated_risk_tolerance: Optional[str] = None
    segment: Optional[str] = None
    lifecycle_stage: Optional[str] = None
    dob: Optional[str] = None
    profession: Optional[str] = None
    portfolio_return: Optional[float] = None


class PriorityClient(BaseModel):
    client_id: str
    name: str
    profile: ClientProfile
    current_state: StateSnapshot
    previous_state: Optional[StateSnapshot]
    tier_change: str
    tickets: List[TicketInfo]
    why_prioritised: Optional[str] = None


class GraphNode(BaseModel):
    id: str
    node_type: str
    label: str
    attrs: Dict[str, Any]
    is_new: bool = False


class GraphEdge(BaseModel):
    id: str
    source: str
    target: str
    rel_type: str
    is_new: bool = False
    props: Optional[Dict[str, Any]] = None


class GraphData(BaseModel):
    nodes: List[GraphNode]
    edges: List[GraphEdge]


class MonitorResponse(BaseModel):
    run_date: str
    stale_nodes_refreshed: int
    priority_clients: List[PriorityClient]
    briefing: str
    graph: Optional[GraphData] = None


class ResetResponse(BaseModel):
    status: str
    nodes_deleted: int
    nodes_synced: int


class InjectResponse(BaseModel):
    status: str
    message: str
