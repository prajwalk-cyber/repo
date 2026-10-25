"""
Admin AI Conversational Agent for AnonChat.

Provides the human-facing interaction layer for administrators,
conversing naturally and casually while adhering strictly to calibrated safety tools.
"""

from typing import Dict, Any, List, Optional
from admin_ai.orchestrator import AdminAIOrchestrator
from context.manager import ContextManager


class AdminAIAgent:
    """Conversational administrator companion."""

    def __init__(self, model_name: str = "qwen2.5vl:3b"):
        self.model_name = model_name

    def interact(
        self,
        admin_prompt: str,
        room_id: str = "main",
        confirmed: bool = False
    ) -> Dict[str, Any]:
        """
        Processes an administrator instruction or query and returns a structured response.
        """
        # Fetch current active context
        context_data = ContextManager.get_room_context(room_id, limit=12)
        history = context_data["history"]

        # Run orchestrator
        result = AdminAIOrchestrator.process_command(
            command_text=admin_prompt,
            current_room=room_id,
            history=history,
            confirmed=confirmed
        )

        return {
            "prompt": admin_prompt,
            "reply": result["reply"],
            "intent": result["intent"],
            "tool_executed": result["tool_executed"],
            "tool_args": result.get("tool_args", {}),
            "execution_result": result.get("result"),
            "needs_clarification": result.get("needs_clarification", False)
        }
