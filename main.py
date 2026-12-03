import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import db
from agent import AgentServiceError, resolve_pending_approval, run_agent_turn
from tools import TOOL_DECLARATIONS, is_write_tool

load_dotenv()

DB_PATH = Path(os.getenv("DB_PATH", "data/tasks.db"))
STATIC_INDEX = Path("static/index.html")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

# In-memory multi-turn session store: { session_id: { "contents": [...], "pending_calls": None | [...] } }
SESSIONS: dict[str, dict] = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db(db_path=DB_PATH, seed=True)
    yield


app = FastAPI(
    title="AI Tool-Calling Operations Agent",
    description=(
        "Transparent AI Agent built directly on Gemini Function Calling REST API + SQLite, "
        "with autonomous read-only tool loops and a human-in-the-loop approval gate for write actions."
    ),
    version="1.0.0",
    lifespan=lifespan,
)


class ChatRequest(BaseModel):
    session_id: str | None = Field(default=None, description="Optional existing session ID.")
    message: str = Field(
        ...,
        min_length=2,
        max_length=600,
        examples=["List my open tasks and calculate the total open budget with 12% tax."],
    )


class ApprovalRequest(BaseModel):
    session_id: str = Field(..., min_length=4)
    approved: bool = Field(..., description="True to execute the pending write tool, False to reject.")


class AgentResponse(BaseModel):
    session_id: str
    status: str
    reply: str
    tool_trace: list[dict]
    pending_approval: list[dict] | None = None


@app.get("/", include_in_schema=False)
def serve_agent_ui():
    if STATIC_INDEX.exists():
        return FileResponse(STATIC_INDEX)
    return {"message": "Agent UI not added yet. Visit /docs to test the API!"}


@app.get("/health")
def health_check():
    summary = db.get_task_summary(db_path=DB_PATH)
    return {
        "status": "ok",
        "service": "ai-tool-calling-agent",
        "active_sessions": len(SESSIONS),
        "total_tasks": summary["total_tasks"],
    }


@app.get("/tools")
def list_registered_tools():
    """Inspect all tools exposed to Gemini and whether each requires human approval."""
    return {
        "total_tools": len(TOOL_DECLARATIONS),
        "tools": [
            {
                "name": t["name"],
                "description": t["description"],
                "mode": "requires_approval" if is_write_tool(t["name"]) else "auto_read_only",
            }
            for t in TOOL_DECLARATIONS
        ],
    }


@app.get("/tasks")
def get_all_tasks():
    """Live view of SQLite tasks and summary metrics."""
    return {
        "summary": db.get_task_summary(db_path=DB_PATH),
        "tasks": db.list_tasks(db_path=DB_PATH),
    }


@app.post("/chat", response_model=AgentResponse)
def chat_with_agent(payload: ChatRequest):
    session_id = payload.session_id or uuid.uuid4().hex[:12]
    session = SESSIONS.setdefault(session_id, {"contents": [], "pending_calls": None})

    if session.get("pending_calls"):
        raise HTTPException(
            status_code=409,
            detail="This session has a pending tool approval. Call POST /approve first.",
        )

    session["contents"].append(
        {"role": "user", "parts": [{"text": payload.message.strip()}]}
    )

    try:
        result = run_agent_turn(
            session=session,
            api_key=GEMINI_API_KEY,
            model=GEMINI_MODEL,
            db_path=DB_PATH,
        )
    except AgentServiceError as exc:
        # Roll back the failed user turn so the session stays clean
        session["contents"].pop()
        raise HTTPException(status_code=exc.status_code, detail=str(exc))

    return AgentResponse(session_id=session_id, **result)


@app.post("/approve", response_model=AgentResponse)
def approve_or_reject_action(payload: ApprovalRequest):
    session = SESSIONS.get(payload.session_id)
    if not session or not session.get("pending_calls"):
        raise HTTPException(
            status_code=404,
            detail="No pending tool approval found for this session_id.",
        )

    try:
        result = resolve_pending_approval(
            session=session,
            approved=payload.approved,
            api_key=GEMINI_API_KEY,
            model=GEMINI_MODEL,
            db_path=DB_PATH,
        )
    except AgentServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))

    return AgentResponse(session_id=payload.session_id, **result)