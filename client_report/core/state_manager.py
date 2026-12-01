"""
State Manager - Maintains workflow state across chat interactions, backed by Cloud Firestore.
"""
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from client_report.config.gcp_config import CR_COLLECTION_SESSIONS, get_firestore_client

logger = logging.getLogger(__name__)


def _is_firestore_safe(value: Any) -> bool:
    if value is None or isinstance(value, (str, int, float, bool)):
        return True
    if isinstance(value, list):
        return all(_is_firestore_safe(v) for v in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _is_firestore_safe(v) for k, v in value.items())
    return False


class WorkflowState:
    """Manages state for a single report generation session."""

    def __init__(self, session_id: str):
        self.session_id = session_id
        self.created_at = datetime.now().isoformat()
        self.updated_at = datetime.now().isoformat()

        # Workflow tracking
        self.report_type = "client_report"
        self.completed_steps: List[int] = []
        self.current_step: Optional[int] = None
        self.failed_steps: List[int] = []

        # Collected data
        self.collected_data: Dict[str, Any] = {}
        self.missing_inputs: List[str] = []

        # Section results
        self.section_results: Dict[str, Any] = {}

        # Chat context
        self.chat_history: List[Dict[str, str]] = []
        self.user_preferences: Dict[str, Any] = {}

    def _sync(self):
        state_manager.save_session(self)

    def update_step(self, step_number: int, status: str):
        """Update step status."""
        self.current_step = step_number
        self.updated_at = datetime.now().isoformat()

        if status == "completed" and step_number not in self.completed_steps:
            self.completed_steps.append(step_number)
        elif status == "failed" and step_number not in self.failed_steps:
            self.failed_steps.append(step_number)
        self._sync()

    def add_data(self, key: str, value: Any):
        """Add collected data."""
        self.collected_data[key] = value
        self.updated_at = datetime.now().isoformat()

        if key in self.missing_inputs:
            self.missing_inputs.remove(key)
        self._sync()

    def invalidate_step_cascade(self, from_step: int, schema: Dict):
        """Remove a step and all downstream dependents from completed state."""
        steps = schema.get("steps", {})
        to_invalidate = {from_step}
        changed = True
        while changed:
            changed = False
            for num, cfg in steps.items():
                if num not in to_invalidate and any(d in to_invalidate for d in cfg.get("depends_on", [])):
                    to_invalidate.add(num)
                    changed = True

        for num in to_invalidate:
            if num in self.completed_steps:
                self.completed_steps.remove(num)
            if num in self.failed_steps:
                self.failed_steps.remove(num)
            name = steps.get(num, {}).get("name")
            if name and name in self.section_results:
                del self.section_results[name]

        if 2 in to_invalidate:
            self.collected_data.pop("_price_cache", None)

        self.updated_at = datetime.now().isoformat()
        self._sync()

    def add_section_result(self, section_name: str, result: Dict):
        """Store section result."""
        self.section_results[section_name] = result
        self.updated_at = datetime.now().isoformat()
        self._sync()

    def set_missing_inputs(self, inputs: List[str]):
        """Set list of missing inputs."""
        self.missing_inputs = inputs
        self.updated_at = datetime.now().isoformat()
        self._sync()

    def add_chat_message(self, role: str, content: str):
        """Add message to chat history."""
        self.chat_history.append({
            "role": role,
            "content": content,
            "timestamp": datetime.now().isoformat(),
        })
        self._sync()

    def get_context_summary(self) -> str:
        """Get summary of current state for LLM context."""
        summary = f"""
WORKFLOW STATE:
- Session: {self.session_id}
- Report Type: {self.report_type}
- Completed Steps: {self.completed_steps}
- Current Step: {self.current_step}
- Missing Inputs: {self.missing_inputs}

COLLECTED DATA:
"""
        for key, value in self.collected_data.items():
            if isinstance(value, (list, dict)):
                summary += f"- {key}: [collected]\n"
            else:
                summary += f"- {key}: {value}\n"

        summary += f"\nCOMPLETED SECTIONS: {list(self.section_results.keys())}"
        return summary

    def to_dict(self, firestore_safe: bool = False) -> Dict:
        """Convert to dictionary."""
        collected = (
            {k: v for k, v in self.collected_data.items() if _is_firestore_safe(v)}
            if firestore_safe
            else self.collected_data
        )
        return {
            "session_id": self.session_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "report_type": self.report_type,
            "completed_steps": self.completed_steps,
            "current_step": self.current_step,
            "failed_steps": self.failed_steps,
            "collected_data": collected,
            "missing_inputs": self.missing_inputs,
            "section_results": self.section_results,
            "chat_history": self.chat_history,
            "user_preferences": self.user_preferences,
        }

    @classmethod
    def from_dict(cls, data: Dict):
        """Create from dictionary."""
        state = cls(data["session_id"])
        state.created_at = data.get("created_at", state.created_at)
        state.updated_at = data.get("updated_at", state.updated_at)
        state.report_type = data.get("report_type", "client_report")
        state.completed_steps = data.get("completed_steps", [])
        state.current_step = data.get("current_step")
        state.failed_steps = data.get("failed_steps", [])
        state.collected_data = data.get("collected_data", {})
        state.missing_inputs = data.get("missing_inputs", [])
        state.section_results = data.get("section_results", {})
        state.chat_history = data.get("chat_history", [])
        state.user_preferences = data.get("user_preferences", {})
        return state


class StateManager:
    """Manages workflow states with Cloud Firestore persistence and local memory cache."""

    def __init__(self):
        self.states: Dict[str, WorkflowState] = {}

    def save_session(self, state: WorkflowState):
        """Persist serializable state snapshot to Firestore."""
        self.states[state.session_id] = state
        try:
            db = get_firestore_client()
            db.collection(CR_COLLECTION_SESSIONS).document(state.session_id).set(
                state.to_dict(firestore_safe=True)
            )
        except Exception as exc:
            logger.debug("[StateManager] Firestore save skipped for %s: %s", state.session_id, exc)

    def create_session(self, session_id: str) -> WorkflowState:
        """Create new session."""
        state = WorkflowState(session_id)
        self.save_session(state)
        return state

    def get_session(self, session_id: str) -> Optional[WorkflowState]:
        """Get existing session from memory or Cloud Firestore."""
        if session_id in self.states:
            return self.states[session_id]
        try:
            db = get_firestore_client()
            doc = db.collection(CR_COLLECTION_SESSIONS).document(session_id).get()
            if doc.exists:
                state = WorkflowState.from_dict(doc.to_dict() or {})
                self.states[session_id] = state
                return state
        except Exception as exc:
            logger.debug("[StateManager] Firestore get skipped for %s: %s", session_id, exc)
        return None

    def get_or_create_session(self, session_id: str) -> WorkflowState:
        """Get existing or create new session."""
        existing = self.get_session(session_id)
        if existing is not None:
            return existing
        return self.create_session(session_id)

    def delete_session(self, session_id: str):
        """Delete session."""
        self.states.pop(session_id, None)
        try:
            db = get_firestore_client()
            db.collection(CR_COLLECTION_SESSIONS).document(session_id).delete()
        except Exception as exc:
            logger.debug("[StateManager] Firestore delete skipped for %s: %s", session_id, exc)

    def list_sessions(self) -> List[str]:
        """List all session IDs."""
        try:
            db = get_firestore_client()
            return [doc.id for doc in db.collection(CR_COLLECTION_SESSIONS).stream()]
        except Exception:
            return list(self.states.keys())


# Global state manager instance
state_manager = StateManager()
