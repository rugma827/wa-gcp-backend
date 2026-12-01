"""
Planner Agent - The brain that orchestrates report generation
Uses Gemini 2.5 Flash to interpret vague prompts and guide users
"""
import os
import json
from typing import Dict, Optional, List
from datetime import datetime
from dotenv import load_dotenv

load_dotenv()

from client_report.config.gcp_config import create_adk_agent
from client_report.core.report_schema import REPORT_SCHEMA, get_next_step, get_required_inputs, get_missing_dependencies
from client_report.core.state_manager import WorkflowState
from client_report.core.tool_registry import get_tools_for_section
from client_report.agents.client_lookup_agent import client_lookup_agent
from client_report.observability.adk_adapter import ADKObservabilityAdapter


class PlannerAgent:
    """
    Planner Agent - Interprets user intent and orchestrates workflow
    
    Responsibilities:
    - Parse vague user prompts
    - Determine current step in workflow
    - Identify missing inputs
    - Guide user with clarifying questions
    - Route to appropriate section agent
    """
    
    def __init__(self):
        self._input_request_agent = create_adk_agent(
            name="planner_input_request_agent",
            instruction="You are a concise financial assistant. Ask the user for the missing information in one friendly sentence. No preamble.",
            temperature=0.3,
        )
        self.observer = ADKObservabilityAdapter(
            agent_name="planner_agent",
            description="Interprets user intent and orchestrates report workflow",
            evaluators=["llm_judge"],
            llm_judge_dimensions=["accuracy", "helpfulness", "hallucination", "safety"],
        )
    
    async def interpret_user_intent(self, user_message: str, state: WorkflowState) -> Dict:
        """
        Interpret what the user wants to do
        
        Returns:
            {
                "intent": "generate_report" | "generate_section" | "provide_data" | "question",
                "section_requested": "performance_summary" | None,
                "data_provided": {"client_name": "John", ...} | None,
                "client_found": True | False,
                "client_data": {...} | None,
                "needs_clarification": True | False,
                "clarification_question": "..." | None
            }
        """
        
        # Skip client extraction when the session already has a loaded client
        # (follow-up messages, pending sections, etc.) to avoid a wasted LLM call.
        _client_already_loaded = (
            "client_id" in state.collected_data or
            "holdings" in state.collected_data or
            state.collected_data.get("_pending_section") or
            state.collected_data.get("_pending_sections") or
            state.collected_data.get("_pending_full_report")
        )
        extracted_client = await client_lookup_agent.extract_client_from_message(
            user_message, skip_llm=bool(_client_already_loaded)
        )
        client_found = False
        client_data = None
        
        if extracted_client:
            # Use agent to find and load client data
            lookup_result = await client_lookup_agent.find_and_load_client(extracted_client)
            if lookup_result["found"]:
                client_found = True
                client_data = lookup_result
                print(f"[PlannerAgent] Found client: {lookup_result['client']['name']}")
        
        # Check what data we already have
        has_holdings = 'holdings' in state.collected_data or client_found
        has_period = 'period' in state.collected_data
        has_client = 'client_name' in state.collected_data or client_found
        
        # Get current date for context
        current_date = datetime.now().strftime("%Y-%m-%d")
        current_quarter = f"Q{(datetime.now().month - 1) // 3 + 1}-{datetime.now().year}"
        
        system_prompt = f"""You are a financial report planning assistant. Determine the user's intent.

CURRENT DATE: {current_date} | CURRENT QUARTER: {current_quarter}

STATE:
- Holdings available: {has_holdings}
- Period available: {has_period} ({state.collected_data.get('period', 'not set')})
- Client available: {has_client} ({state.collected_data.get('client_name', 'not set')})
- Completed sections: {list(state.section_results.keys())}

PERIOD PARSING: Convert any period mention to Q#-YYYY or YTD-YYYY format.
- "current quarter" / "this quarter" → "{current_quarter}"
- "last quarter" → previous quarter
- "YTD" → "YTD-{datetime.now().year}"
- Always include period in data_provided if mentioned anywhere in the message.

SECTION NAMES (use these exact strings):
- performance / returns / how did I do / portfolio summary / show my portfolio → "performance_summary"
- allocation / breakdown / sectors / asset mix → "allocation_overview"
- holdings / positions / what I own / securities → "holdings_detail"
- market / commentary / news / outlook / what happened → "market_commentary"
- activity / transactions / trades / buys / sells → "activity_summary"
- planning / recommendations / advice / goals → "planning_notes"

INTENT RULES:
- full_report: user explicitly says "full", "complete", "entire", "comprehensive", "all sections", or just "report" / "statement" with no section qualifier
- generate_section: user names one or more specific sections — return comma-separated if multiple
- provide_data: user is uploading a file or providing a value (period, client name, benchmark)
- question: user asks how the system works

CRITICAL — do NOT use full_report for:
- "portfolio summary" → performance_summary
- "show me my portfolio" → performance_summary  
- any message naming a specific section even if it also says "report"

needs_clarification rules:
- true only if a required input is genuinely missing AND cannot be inferred
- If holdings available AND period missing → needs_clarification=true, ask for period only
- If holdings available AND period available → needs_clarification=false, proceed
- If holdings NOT available AND no file uploaded → needs_clarification=true, ask for file
- NEVER ask for something already in state

IF holdings available, NEVER ask for portfolio file upload.
IF data already in state, NEVER ask for it again.

Return JSON only:
{{
  "intent": "full_report|generate_section|provide_data|question",
  "section_requested": "section_name or comma-separated or null",
  "data_provided": {{"period": "Q4-2025"}} or null,
  "needs_clarification": true/false,
  "clarification_question": "..." or null
}}"""

        intent_agent = create_adk_agent(
            name="planner_intent_agent",
            instruction=system_prompt,
            temperature=0.3,
        )
        response_text = await self.observer.ainvoke(
            intent_agent,
            user_message,
            metadata={"operation": "interpret_user_intent"},
        )
        
        try:
            # Extract JSON from response
            content = response_text.strip()
            if content.startswith("```json"):
                content = content[7:-3].strip()
            elif content.startswith("```"):
                content = content[3:-3].strip()
            
            result = json.loads(content)
            
            # Add client data if found
            if client_found:
                result["client_found"] = True
                result["client_data"] = client_data
            else:
                result["client_found"] = False
                result["client_data"] = None
            
            return result
        except Exception as e:
            print(f"[PlannerAgent] Error parsing intent: {e}")
            # Fallback
            return {
                "intent": "question",
                "section_requested": None,
                "data_provided": None,
                "client_found": False,
                "client_data": None,
                "needs_clarification": True,
                "clarification_question": "I didn't understand. Could you rephrase?"
            }
    
    async def plan_next_action(self, state: WorkflowState) -> Dict:
        """
        Determine what should happen next based on current state
        
        Returns:
            {
                "action": "request_input" | "execute_section" | "complete",
                "section": step_number | None,
                "missing_inputs": [...],
                "message": "User-facing message"
            }
        """
        
        # Check if all steps complete
        if len(state.completed_steps) == REPORT_SCHEMA["total_steps"]:
            return {
                "action": "complete",
                "section": None,
                "missing_inputs": [],
                "message": "All sections complete! Ready to generate final PDF report."
            }
        
        # Get next step
        next_step = get_next_step(state.completed_steps)
        
        if not next_step:
            return {
                "action": "error",
                "section": None,
                "missing_inputs": [],
                "message": "Unable to determine next step. Please contact support."
            }
        
        step_num = next_step["step_number"]
        step_name = next_step["name"]
        
        # Check required inputs for this specific step
        required = get_required_inputs(step_num)
        missing = []
        
        for req in required["required"]:
            if req not in state.collected_data:
                missing.append(req)
        
        # Check dependencies (previous sections that must be complete)
        missing_deps = get_missing_dependencies(step_num, state.completed_steps)
        
        if missing:
            # Need to request inputs
            state.set_missing_inputs(missing)
            
            # Generate user-friendly message
            message = await self._generate_input_request_message(step_name, missing, state)
            
            return {
                "action": "request_input",
                "section": step_num,
                "missing_inputs": missing,
                "message": message
            }
        elif missing_deps:
            # Need to complete dependencies first
            dep_names = [REPORT_SCHEMA["steps"][d]["title"] for d in missing_deps]
            return {
                "action": "request_input",
                "section": step_num,
                "missing_inputs": [],
                "message": f"Cannot generate {next_step['title']} yet. Please complete: {', '.join(dep_names)} first."
            }
        else:
            # Ready to execute section
            tools_needed = get_tools_for_section(step_name)
            
            return {
                "action": "execute_section",
                "section": step_num,
                "missing_inputs": [],
                "message": f"Generating {next_step['title']}...",
                "tools": tools_needed
            }
    
    async def _generate_input_request_message(self, section_name: str, missing_inputs: List[str], state: WorkflowState) -> str:
        """Ask the LLM to generate a friendly request for missing inputs.
        Prompt is intentionally minimal — no state dump, no schema.
        """
        client = state.collected_data.get('client_name', '')
        period = state.collected_data.get('period', '')
        context = f"Client: {client}" if client else ""
        if period:
            context += f", Period: {period}" if context else f"Period: {period}"

        prompt = f"Missing: {', '.join(missing_inputs)}. {context}. Ask for what's missing."
        try:
            response_text = await self.observer.ainvoke(
                self._input_request_agent,
                prompt,
                metadata={"operation": "input_request"},
            )
            return response_text.strip()
        except Exception:
            return f"Could you provide the {', '.join(missing_inputs)} to continue?"
    
    async def route_to_agent(self, section_number: int, state: WorkflowState) -> str:
        """
        Determine which section agent to use
        
        Returns:
            Agent class name (e.g., "PerformanceAgent")
        """
        step_config = REPORT_SCHEMA["steps"][section_number]
        return step_config["agent_class"]
    
    async def generate_progress_update(self, state: WorkflowState) -> str:
        """Generate progress summary for user"""
        
        total = REPORT_SCHEMA["total_steps"]
        completed = len(state.completed_steps)
        
        progress_pct = (completed / total) * 100
        
        completed_names = []
        for step_num in state.completed_steps:
            step_config = REPORT_SCHEMA["steps"][step_num]
            completed_names.append(step_config["title"])
        
        message = f"Progress: {completed}/{total} sections complete ({progress_pct:.0f}%)\n\n"
        message += "Completed:\n"
        for name in completed_names:
            message += f"  ✓ {name}\n"
        
        next_step = get_next_step(state.completed_steps)
        if next_step:
            message += f"\nNext: {next_step['title']}"
        
        return message
