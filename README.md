# AI Tool-Calling Operations Agent (Gemini Function Calling + SQLite + HITL Approval Gate)

A transparent **AI Agent** built from scratch in **Python, FastAPI, SQLite, and vanilla JavaScript** using the native **Gemini Function Calling REST API**—with zero black-box agent frameworks.

The agent autonomously chains read-only tools (querying SQLite tasks and running deterministic budget math) while **pausing automatically for human approval** before executing any database write or delete action (`create_task`, `complete_task`, `delete_task`).

---

## Architecture

```mermaid
flowchart LR
    U["User\n(Browser Agent UI / API)"] -->|"POST /chat"| L["Agent Loop (agent.py)\nMax 5 Steps + Retries\nPreserves thoughtSignature"]
    L -->|"POST generateContent\n+ functionDeclarations"| G["Gemini REST API"]
    G -->|"Final Text"| R["Reply + Full Tool Trace"]
    G -->|"functionCall"| C{"Write / Delete Tool?"}
    C -- "No (Read-Only)\nlist_tasks / summary / calc" --> E["Execute Tool (tools.py -> db.py)\nAppend role='user' functionResponse"]
    E --> L
    C -- "Yes (Mutating)\ncreate / complete / delete" --> P["PAUSE (pending_approval)\nLock Input + Show JSON Args"]
    P -->|"POST /approve\nApprove or Reject"| A["Execute if Approved\nElse Return Rejected Notice"]
    A --> L
```

---

## Key Engineering & Safety Highlights

- **Native Function Calling Loop From Scratch ([`agent.py`](agent.py)):** Implements the real multi-step `functionCall` → `functionResponse` REST loop directly against Gemini (`gemini-3.5-flash-lite`), preserving encrypted **`thoughtSignature`** tokens across turns, pairing responses under `role: "user"`, and enforcing a **`MAX_STEPS = 5`** anti-infinite-loop cap.
- **Human-in-the-Loop (HITL) Write Safety Gate:** Separates tools into **Read-Only** (`list_tasks`, `get_task_summary`, `calculate_budget`) vs. **Write/Delete** (`create_task`, `complete_task`, `delete_task`). Mutating actions pause the loop (`status: "pending_approval"`), block overlapping prompts with `409 Conflict`, and require explicit `POST /approve` confirmation before touching SQLite.
- **Parameterized SQLite Persistence ([`db.py`](db.py)):** Uses Python's built-in `sqlite3` with strict `?` parameterized queries (blocking SQL injection) and automatic demo seeding.
- **Deterministic Math Tool ([`tools.py`](tools.py)):** Offloads budget/tax arithmetic to Python (`calculate_budget`) so the LLM never hallucinates dollar totals.
- **Interactive Browser UI ([`static/index.html`](static/index.html)):** XSS-safe vanilla JS frontend displaying the live SQLite Task Board, open budget metrics, registered tools, expandable **Tool Execution Trace** per turn, and interactive **Approve & Execute / Reject** confirmation cards.
- **Automated Offline Test Suite (`pytest`):** 8 unit and API integration tests in [`tests/test_agent_api.py`](tests/test_agent_api.py) verifying CRUD, SQL injection safety, `thoughtSignature` echoing, approval pausing, `409` conflict locking, approve vs. reject database effects, and the `MAX_STEPS` loop guardrail.

---

## Demo & Screenshots

### Interactive Agent UI — Live SQLite Task Board, Multi-Step Tool Trace & Human Approval Gate
![AI Tool-Calling Operations Agent UI](assets/agent-ui-demo.png)

---

## API Reference

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/` | Interactive Agent Chat UI with Live SQLite Task Board & Tool Trace |
| `GET` | `/health` | Liveness check + active session and task counts |
| `GET` | `/tools` | Lists all 6 agent tools and their mode (`auto_read_only` vs `requires_approval`) |
| `GET` | `/tasks` | Live SQLite tasks list + open count and open USD budget summary |
| `POST` | `/chat` | Sends a user message into the multi-turn agent loop (`409` if approval pending) |
| `POST` | `/approve` | Approves (`true`) or rejects (`false`) a paused write tool call and resumes the agent |

---

## Quick Start (Run Locally)

```bash
# 1. Create and activate a virtual environment
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure environment variables
cp .env.example .env
# Add your GEMINI_API_KEY inside .env

# 4. Run the offline automated test suite
pytest -v

# 5. Start the server & open the Agent UI
uvicorn main:app --reload
```

Open **`http://127.0.0.1:8000/`** for the interactive Agent UI, or **`http://127.0.0.1:8000/docs`** for Swagger API docs.

---

## Repository Structure

| Path | Description |
| :--- | :--- |
| [`db.py`](db.py) | Parameterized SQLite CRUD layer & demo task seeder |
| [`tools.py`](tools.py) | Gemini `functionDeclarations` JSON schemas, write-tool registry & dispatcher |
| [`agent.py`](agent.py) | Native Gemini Function Calling loop, `thoughtSignature` preservation & HITL approval pause |
| [`main.py`](main.py) | FastAPI backend serving `/`, `/health`, `/tools`, `/tasks`, `/chat`, and `/approve` |
| [`static/index.html`](static/index.html) | XSS-safe Agent Chat UI with live SQLite sidebar, tool trace, and Approve/Reject cards |
| [`tests/test_agent_api.py`](tests/test_agent_api.py) | Automated offline `pytest` suite (CRUD, SQLi, tool loop, HITL approval, `MAX_STEPS`) |
