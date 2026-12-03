import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB_PATH = Path("data/tasks.db")

SEED_TASKS = [
    ("Book VIP airport transfer for Marcus", "Elena", "High", "open", 240.0),
    ("Prepare Q4 client onboarding deck", "Sarah", "High", "open", 0.0),
    ("Order executive welcome gift baskets", "Marcus", "Medium", "open", 480.0),
    ("Archive Q3 vendor invoices", "Elena", "Low", "done", 0.0),
]


def _connect(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row  # Lets us read columns by name (row["title"])
    return conn


def init_db(db_path: Path = DEFAULT_DB_PATH, seed: bool = True) -> None:
    """Create the tasks table if needed and optionally seed realistic demo tasks."""
    with _connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                owner TEXT NOT NULL DEFAULT 'Unassigned',
                priority TEXT NOT NULL DEFAULT 'Medium',
                status TEXT NOT NULL DEFAULT 'open',
                budget_usd REAL NOT NULL DEFAULT 0.0,
                created_at TEXT NOT NULL
            )
            """
        )
        if seed:
            count = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            if count == 0:
                now = datetime.now(timezone.utc).isoformat()
                conn.executemany(
                    """
                    INSERT INTO tasks (title, owner, priority, status, budget_usd, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    [(t, o, p, s, b, now) for t, o, p, s, b in SEED_TASKS],
                )


def list_tasks(
    status: str | None = None,
    priority: str | None = None,
    db_path: Path = DEFAULT_DB_PATH,
) -> list[dict]:
    query = "SELECT id, title, owner, priority, status, budget_usd, created_at FROM tasks WHERE 1=1"
    params: list = []

    if status:
        query += " AND LOWER(status) = LOWER(?)"
        params.append(status.strip())
    if priority:
        query += " AND LOWER(priority) = LOWER(?)"
        params.append(priority.strip())

    query += " ORDER BY id ASC"
    with _connect(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(r) for r in rows]


def get_task_summary(db_path: Path = DEFAULT_DB_PATH) -> dict:
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT status, priority, budget_usd FROM tasks").fetchall()

    open_tasks = [r for r in rows if r["status"] == "open"]
    done_tasks = [r for r in rows if r["status"] == "done"]
    high_open = [r for r in open_tasks if r["priority"].lower() == "high"]

    return {
        "total_tasks": len(rows),
        "open_count": len(open_tasks),
        "done_count": len(done_tasks),
        "high_priority_open_count": len(high_open),
        "open_budget_usd": round(sum(float(r["budget_usd"]) for r in open_tasks), 2),
    }


def create_task(
    title: str,
    owner: str = "Unassigned",
    priority: str = "Medium",
    budget_usd: float = 0.0,
    db_path: Path = DEFAULT_DB_PATH,
) -> dict:
    clean_title = title.strip()
    if not clean_title:
        raise ValueError("Task title cannot be empty.")

    allowed_priorities = {"High", "Medium", "Low"}
    norm_priority = priority.strip().capitalize()
    if norm_priority not in allowed_priorities:
        norm_priority = "Medium"

    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO tasks (title, owner, priority, status, budget_usd, created_at)
            VALUES (?, ?, ?, 'open', ?, ?)
            """,
            (clean_title, owner.strip() or "Unassigned", norm_priority, float(budget_usd), now),
        )
        new_id = cursor.lastrowid
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (new_id,)).fetchone()
    return dict(row)


def complete_task(task_id: int, db_path: Path = DEFAULT_DB_PATH) -> dict:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
        if not row:
            return {"updated": False, "error": f"Task #{task_id} not found."}
        conn.execute("UPDATE tasks SET status = 'done' WHERE id = ?", (int(task_id),))
        updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
    return {"updated": True, "task": dict(updated)}


def delete_task(task_id: int, db_path: Path = DEFAULT_DB_PATH) -> dict:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
        if not row:
            return {"deleted": False, "error": f"Task #{task_id} not found."}
        conn.execute("DELETE FROM tasks WHERE id = ?", (int(task_id),))
    return {"deleted": True, "deleted_task": dict(row)}