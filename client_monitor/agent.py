"""agent.py — GCP equivalent of AWS agent.py.

AWS used Strands Agent + GeminiModel.
GCP: ADK LlmAgent + GlobalGemini(vertexai=True, location="global") — same pattern
as wealth-advisor-gcp-mcp-vishnu/agents_meeting_prep/agent.py.
No API key needed — uses Application Default Credentials (ADC).
The primary briefing call in orchestrator.run_monitor() also uses Vertex AI.
"""
from functools import cached_property

from google.adk.agents import LlmAgent
from google.adk.models import Gemini
from google.genai import Client

from client_monitor.config import GEMINI_MODEL_ID
from client_monitor.tools.fetch_detail_tool import fetch_detail
from client_monitor.tools.skill_runner_tool import run_skill
from client_monitor.tools.notify_tool import get_priority_board

SYSTEM_PROMPT = """\
You are the ClientMonitor agent for a wealth advisory platform.

Your job on every run:
1. REFRESH — Find stale BQ rows. For each stale entry, call fetch_detail to pull
   the latest data from Firestore, then the data_agent will MERGE it into BQ.
2. SKILLS — Run all registered skills by calling run_skill for each.
   Currently: 'behavioural-risk' and 'kyc-gap'. Pass $today to each.
3. BRIEFING — Call get_priority_board to get the final client list.
   Write a concise advisor briefing (2-3 sentences) summarising who is critical
   and why, using only the evidence returned by the skills — never invent numbers.
4. Return the briefing text as your final response.

RULES:
- Never rewrite or modify skill SQL — run it verbatim via run_skill.
- Never invent ActionTypes, z-scores, or tier values.
- Justifications must use only numbers returned from skill evidence rows.
"""


class GlobalGemini(Gemini):
    """ADK Gemini subclass that routes through Vertex AI global endpoint (ADC, no API key)."""
    @cached_property
    def api_client(self) -> Client:
        return Client(vertexai=True, location="global")


def _make_instruction_provider(text: str):
    """Wrap literal instruction text so ADK doesn't parse {braces} as state variables."""
    def _provide(_ctx) -> str:
        return text
    return _provide


def build_agent(skills: dict, conventions: dict) -> LlmAgent:
    """Build an ADK LlmAgent for direct client-monitor agent usage.

    Uses GlobalGemini (Vertex AI, ADC) — same pattern as meeting_prep agent.
    The primary briefing path in orchestrator.run_monitor() uses google.genai
    directly (also Vertex AI).
    """
    skills_context = "\n\n--- REGISTERED SKILLS ---\n"
    for name, skill in skills.items():
        skills_context += f"\n### {name}\n{skill['md']}\n"

    full_instruction = SYSTEM_PROMPT + skills_context

    return LlmAgent(
        name="client_monitor_agent",
        model=GlobalGemini(model=GEMINI_MODEL_ID),
        description="Wealth Advisor Client Monitor Agent — priority queue and risk detection.",
        instruction=_make_instruction_provider(full_instruction),
        tools=[fetch_detail, run_skill, get_priority_board],
        sub_agents=[],
    )
