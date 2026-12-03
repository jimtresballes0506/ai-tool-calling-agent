import os
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv

import db
from tools import TOOL_DECLARATIONS, execute_tool, is_write_tool

GEMINI_ENDPOINT_TEMPLATE = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)

MAX_STEPS = 5

SYSTEM_PROMPT = (
    "You are a helpful Executive Operations AI Agent connected to a live SQLite task database "
    "and a deterministic budget calculator.\n"
    "Rules:\n"
    "1. ALWAYS use the provided tools to read tasks, check summaries, or compute budgets—never guess database state or do mental math.\n"
    "2. You may call multiple read-only tools if needed.\n"
    "3. When asked to create, complete, or delete a task, call the appropriate write tool directly "
    "(the system automatically pauses for human approval before modifying the database).\n"
    "4. If a user rejects a write action, politely acknowledge that no changes were made.\n"
    "5. Keep final responses clear, concise, and practical."
)


class AgentServiceError(Exception):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


def call_gemini_with_tools(
    contents: list[dict],
    api_key: str,
    model: str = "gemini-3.5-flash-lite",
    max_retries: int = 3,
) -> dict:
    """Send conversation history + tool schemas to Gemini REST API with retries."""
    if not api_key or api_key == "your_real_gemini_api_key_here":
        raise AgentServiceError(
            "Server misconfigured: GEMINI_API_KEY is missing in .env.",
            status_code=500,
        )

    url = GEMINI_ENDPOINT_TEMPLATE.format(model=model)
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": contents,
        "tools": [{"functionDeclarations": TOOL_DECLARATIONS}],
    }
    headers = {
        "x-goog-api-key": api_key,
        "Content-Type": "application/json",
    }

    last_error = "Unknown upstream error"
    for attempt in range(1, max_retries + 1):
        try:
            with httpx.Client(timeout=25.0) as client:
                response = client.post(url, headers=headers, json=body)

            if response.status_code in (429, 500, 502, 503, 504):
                last_error = f"Gemini returned HTTP {response.status_code}"
                if attempt < max_retries:
                    time.sleep(2 ** (attempt - 1))
                    continue
                raise AgentServiceError(
                    f"AI service unavailable after {max_retries} attempts ({last_error}).",
                    status_code=503,
                )

            if response.status_code >= 400:
                raise AgentServiceError(
                    f"Gemini API rejected request (HTTP {response.status_code}): {response.text[:300]}",
                    status_code=502,
                )

            data = response.json()
            candidates = data.get("candidates", [])
            if not candidates or "content" not in candidates[0]:
                raise AgentServiceError("Gemini returned no candidate content.", status_code=502)

            return candidates[0]["content"]
        except httpx.TimeoutException:
            last_error = "Gemini API timed out"
            if attempt < max_retries:
                time.sleep(2 ** (attempt - 1))
                continue
            raise AgentServiceError("Gemini API timed out after retries.", status_code=504)
        except httpx.HTTPError as exc:
            raise AgentServiceError(
                f"Network error calling Gemini: {type(exc).__name__}", status_code=502
            ) from exc

    raise AgentServiceError(last_error, status_code=502)


def _extract_function_calls(model_content: dict) -> list[dict]:
    calls = []
    for part in model_content.get("parts", []):
        if "functionCall" in part:
            fc = part["functionCall"]
            calls.append(
                {
                    "name": fc.get("name", ""),
                    "args": fc.get("args", {}) or {},
                    "requires_approval": is_write_tool(fc.get("name", "")),
                }
            )
    return calls


def _extract_text(model_content: dict) -> str:
    texts = [
        part["text"].strip()
        for part in model_content.get("parts", [])
        if "text" in part and part["text"].strip()
    ]
    return "\n".join(texts).strip()


def run_agent_turn(
    session: dict,
    api_key: str,
    model: str = "gemini-3.5-flash-lite",
    db_path: Path = db.DEFAULT_DB_PATH,
    max_steps: int = MAX_STEPS,
) -> dict:
    """
    Execute the agent loop on `session["contents"]`:
    - Auto-executes read-only tool calls and feeds results back to Gemini.
    - Pauses immediately if Gemini requests any write/delete tool.
    - Stops safely after `max_steps` iterations.
    """
    tool_trace: list[dict] = []

    for step in range(1, max_steps + 1):
        model_content = call_gemini_with_tools(
            contents=session["contents"],
            api_key=api_key,
            model=model,
        )

        # IMPORTANT: Append the FULL model_content unchanged so `thoughtSignature` is preserved!
        session["contents"].append(model_content)

        function_calls = _extract_function_calls(model_content)
        if not function_calls:
            # No more tool calls -> Gemini produced the final text answer!
            return {
                "status": "completed",
                "reply": _extract_text(model_content) or "(No response text returned.)",
                "tool_trace": tool_trace,
                "pending_approval": None,
            }

        # Check whether ANY requested tool modifies/deletes the database
        if any(call["requires_approval"] for call in function_calls):
            session["pending_calls"] = function_calls
            return {
                "status": "pending_approval",
                "reply": "Approval required before modifying the task database.",
                "tool_trace": tool_trace,
                "pending_approval": function_calls,
            }

        # All calls in this step are safe read-only tools -> execute & send functionResponse back
        response_parts = []
        for call in function_calls:
            result = execute_tool(call["name"], call["args"], db_path=db_path)
            tool_trace.append(
                {
                    "step": step,
                    "tool": call["name"],
                    "args": call["args"],
                    "requires_approval": False,
                    "status": "executed",
                    "result": result,
                }
            )
            response_parts.append(
                {
                    "functionResponse": {
                        "name": call["name"],
                        "response": {"output": result},
                    }
                }
            )

        session["contents"].append({"role": "user", "parts": response_parts})

    return {
        "status": "max_steps_reached",
        "reply": "Stopped safely after reaching the maximum tool-calling step limit.",
        "tool_trace": tool_trace,
        "pending_approval": None,
    }


def resolve_pending_approval(
    session: dict,
    approved: bool,
    api_key: str,
    model: str = "gemini-3.5-flash-lite",
    db_path: Path = db.DEFAULT_DB_PATH,
) -> dict:
    """Resume a paused agent session after the human clicks Approve or Reject."""
    pending_calls = session.get("pending_calls")
    if not pending_calls:
        raise ValueError("No pending tool approval found for this session.")

    session["pending_calls"] = None
    resolution_trace: list[dict] = []
    response_parts = []

    for call in pending_calls:
        if approved or not call["requires_approval"]:
            result = execute_tool(call["name"], call["args"], db_path=db_path)
            status = "approved_and_executed" if call["requires_approval"] else "executed"
        else:
            result = {
                "approved": False,
                "message": "Action was rejected by the user. No database changes were made.",
            }
            status = "rejected_by_user"

        resolution_trace.append(
            {
                "step": 0,
                "tool": call["name"],
                "args": call["args"],
                "requires_approval": call["requires_approval"],
                "status": status,
                "result": result,
            }
        )
        response_parts.append(
            {
                "functionResponse": {
                    "name": call["name"],
                    "response": {"output": result},
                }
            }
        )

    session["contents"].append({"role": "user", "parts": response_parts})
    next_result = run_agent_turn(
        session=session,
        api_key=api_key,
        model=model,
        db_path=db_path,
    )
    next_result["tool_trace"] = resolution_trace + next_result["tool_trace"]
    return next_result


if __name__ == "__main__":
    load_dotenv()
    api_key = os.getenv("GEMINI_API_KEY", "")
    model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    db.init_db()

    # Demo 1: Autonomous multi-step read-only agent loop
    print("=== DEMO 1: Autonomous Read-Only Loop ===")
    session1 = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "text": (
                            "List my open tasks and use the calculator to find the total open "
                            "budget including 12% tax."
                        )
                    }
                ],
            }
        ],
        "pending_calls": None,
    }
    out1 = run_agent_turn(session1, api_key=api_key, model=model)
    print("Status:", out1["status"])
    print("Tools called:", [f"{t['tool']}({t['args']})" for t in out1["tool_trace"]])
    print("Reply:\n", out1["reply"])

    # Demo 2: Write tool pauses for Human Approval!
    print("\n=== DEMO 2: Write Action Safety Pause ===")
    session2 = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "text": (
                            "Create a Medium priority task for Elena to renew the executive "
                            "lounge pass with a $350 budget."
                        )
                    }
                ],
            }
        ],
        "pending_calls": None,
    }
    out2 = run_agent_turn(session2, api_key=api_key, model=model)
    print("Status:", out2["status"])
    print("Pending approval:", out2["pending_approval"])
    # Test REJECTING it so we don't pollute the DB yet
    out2_rejected = resolve_pending_approval(session2, approved=False, api_key=api_key, model=model)
    print("After Reject -> Reply:", out2_rejected["reply"])