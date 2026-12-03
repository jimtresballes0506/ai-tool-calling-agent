from fastapi.testclient import TestClient

import agent
import db
import main
from tools import calculate_budget

client = TestClient(main.app)


def _setup_isolated_db(monkeypatch, tmp_path):
    test_db = tmp_path / "test_tasks.db"
    db.init_db(db_path=test_db, seed=True)
    monkeypatch.setattr(main, "DB_PATH", test_db)
    monkeypatch.setattr(main, "GEMINI_API_KEY", "fake-test-key")
    main.SESSIONS.clear()
    return test_db


def test_sqlite_crud_and_summary(tmp_path):
    test_db = tmp_path / "crud.db"
    db.init_db(db_path=test_db, seed=True)

    summary = db.get_task_summary(db_path=test_db)
    assert summary["total_tasks"] == 4
    assert summary["open_count"] == 3
    assert summary["open_budget_usd"] == 720.0

    created = db.create_task("Test flight booking", "Elena", "High", 300.0, db_path=test_db)
    assert created["status"] == "open"
    assert created["priority"] == "High"

    completed = db.complete_task(created["id"], db_path=test_db)
    assert completed["updated"] is True
    assert completed["task"]["status"] == "done"

    deleted = db.delete_task(created["id"], db_path=test_db)
    assert deleted["deleted"] is True


def test_parameterized_sql_blocks_injection_input(tmp_path):
    test_db = tmp_path / "sqli.db"
    db.init_db(db_path=test_db, seed=True)

    # Injection payload treated strictly as a literal status value -> returns 0 rows
    rows = db.list_tasks(status="open' OR '1'='1", db_path=test_db)
    assert rows == []


def test_calculate_budget_deterministic_math():
    out = calculate_budget([240, 480], tax_percent=12)
    assert out["subtotal_usd"] == 720.0
    assert out["tax_usd"] == 86.4
    assert out["total_usd"] == 806.4


def test_autonomous_read_loop_preserves_thought_signature(monkeypatch, tmp_path):
    test_db = _setup_isolated_db(monkeypatch, tmp_path)
    recorded_payloads = []
    responses = [
        {
            "role": "model",
            "parts": [
                {
                    "functionCall": {"name": "list_tasks", "args": {"status": "open"}},
                    "thoughtSignature": "sig-token-abc123",
                }
            ],
        },
        {
            "role": "model",
            "parts": [{"text": "You have 3 open tasks totaling $720.00."}],
        },
    ]

    def fake_gemini(contents, **kwargs):
        recorded_payloads.append([dict(c) for c in contents])
        return responses.pop(0)

    monkeypatch.setattr(agent, "call_gemini_with_tools", fake_gemini)

    res = client.post("/chat", json={"message": "Show open tasks"})
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "completed"
    assert len(body["tool_trace"]) == 1
    assert body["tool_trace"][0]["tool"] == "list_tasks"
    assert body["tool_trace"][0]["status"] == "executed"

    # Verify second Gemini call received BOTH the echoed thoughtSignature and role='user' functionResponse
    second_call_contents = recorded_payloads[1]
    assert second_call_contents[1]["parts"][0]["thoughtSignature"] == "sig-token-abc123"
    assert second_call_contents[2]["role"] == "user"
    assert "functionResponse" in second_call_contents[2]["parts"][0]
    assert len(db.list_tasks(db_path=test_db)) == 4


def test_write_tool_pauses_and_reject_leaves_sqlite_unchanged(monkeypatch, tmp_path):
    test_db = _setup_isolated_db(monkeypatch, tmp_path)
    responses = [
        {
            "role": "model",
            "parts": [
                {
                    "functionCall": {
                        "name": "create_task",
                        "args": {
                            "title": "Renew lounge pass",
                            "owner": "Elena",
                            "priority": "Medium",
                            "budget_usd": 350,
                        },
                    },
                    "thoughtSignature": "sig-write-1",
                }
            ],
        },
        {
            "role": "model",
            "parts": [{"text": "Understood—no task was created."}],
        },
    ]

    monkeypatch.setattr(agent, "call_gemini_with_tools", lambda **kwargs: responses.pop(0))

    res1 = client.post("/chat", json={"message": "Create a lounge pass task"})
    assert res1.status_code == 200
    b1 = res1.json()
    assert b1["status"] == "pending_approval"
    assert b1["pending_approval"][0]["name"] == "create_task"
    sid = b1["session_id"]

    # Database must STILL have only the 4 seeded rows before approval
    assert len(db.list_tasks(db_path=test_db)) == 4

    # Sending another /chat while pending must return 409 Conflict
    conflict = client.post("/chat", json={"session_id": sid, "message": "Another msg"})
    assert conflict.status_code == 409

    # Reject the pending write -> DB still unchanged
    res2 = client.post("/approve", json={"session_id": sid, "approved": False})
    assert res2.status_code == 200
    b2 = res2.json()
    assert b2["status"] == "completed"
    assert b2["tool_trace"][0]["status"] == "rejected_by_user"
    assert len(db.list_tasks(db_path=test_db)) == 4


def test_write_tool_approve_executes_and_inserts_into_sqlite(monkeypatch, tmp_path):
    test_db = _setup_isolated_db(monkeypatch, tmp_path)
    responses = [
        {
            "role": "model",
            "parts": [
                {
                    "functionCall": {
                        "name": "create_task",
                        "args": {
                            "title": "Renew lounge pass",
                            "owner": "Elena",
                            "priority": "Medium",
                            "budget_usd": 350,
                        },
                    },
                    "thoughtSignature": "sig-write-2",
                }
            ],
        },
        {
            "role": "model",
            "parts": [{"text": "Done! Created task #5 for Elena."}],
        },
    ]

    monkeypatch.setattr(agent, "call_gemini_with_tools", lambda **kwargs: responses.pop(0))

    res1 = client.post("/chat", json={"message": "Create a lounge pass task"})
    sid = res1.json()["session_id"]

    res2 = client.post("/approve", json={"session_id": sid, "approved": True})
    assert res2.status_code == 200
    b2 = res2.json()
    assert b2["status"] == "completed"
    assert b2["tool_trace"][0]["status"] == "approved_and_executed"

    tasks = db.list_tasks(db_path=test_db)
    assert len(tasks) == 5
    assert tasks[-1]["title"] == "Renew lounge pass"
    assert tasks[-1]["budget_usd"] == 350.0


def test_max_steps_guard_stops_infinite_tool_loop(monkeypatch, tmp_path):
    test_db = _setup_isolated_db(monkeypatch, tmp_path)
    monkeypatch.setattr(
        agent,
        "call_gemini_with_tools",
        lambda **kwargs: {
            "role": "model",
            "parts": [{"functionCall": {"name": "get_task_summary", "args": {}}}],
        },
    )

    session = {
        "contents": [{"role": "user", "parts": [{"text": "Check summary forever"}]}],
        "pending_calls": None,
    }
    out = agent.run_agent_turn(session, api_key="fake", db_path=test_db, max_steps=3)
    assert out["status"] == "max_steps_reached"
    assert len(out["tool_trace"]) == 3


def test_health_tools_tasks_and_ui_endpoints(monkeypatch, tmp_path):
    _setup_isolated_db(monkeypatch, tmp_path)

    assert client.get("/health").status_code == 200
    tools_res = client.get("/tools")
    assert tools_res.status_code == 200
    assert tools_res.json()["total_tools"] == 6

    tasks_res = client.get("/tasks")
    assert tasks_res.status_code == 200
    assert tasks_res.json()["summary"]["total_tasks"] == 4

    ui_res = client.get("/")
    assert ui_res.status_code == 200
    assert "text/html" in ui_res.headers["content-type"]
    assert "AI Tool-Calling Agent" in ui_res.text
