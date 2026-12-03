from pathlib import Path

import db

# Any tool in this set modifies or deletes database records -> MUST pause for human approval!
WRITE_TOOLS = {"create_task", "complete_task", "delete_task"}

# Exact Gemini REST API `functionDeclarations` schema describing our 6 Python tools
TOOL_DECLARATIONS = [
    {
        "name": "list_tasks",
        "description": "List tasks from the SQLite database, optionally filtered by status ('open' or 'done') and/or priority ('High', 'Medium', or 'Low').",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "status": {
                    "type": "STRING",
                    "description": "Optional status filter: 'open' or 'done'.",
                },
                "priority": {
                    "type": "STRING",
                    "description": "Optional priority filter: 'High', 'Medium', or 'Low'.",
                },
            },
        },
    },
    {
        "name": "get_task_summary",
        "description": "Get overall task counts (total, open, done, high-priority open) and total open budget in USD.",
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        },
    },
    {
        "name": "calculate_budget",
        "description": "Deterministically calculate subtotal, tax, and grand total for a list of USD amounts so math is exact.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "amounts": {
                    "type": "ARRAY",
                    "items": {"type": "NUMBER"},
                    "description": "List of USD amounts to sum.",
                },
                "tax_percent": {
                    "type": "NUMBER",
                    "description": "Optional tax percentage (e.g., 12 for 12%). Defaults to 0.",
                },
            },
            "required": ["amounts"],
        },
    },
    {
        "name": "create_task",
        "description": "Create a new task in the SQLite database. Requires human approval before executing.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "title": {"type": "STRING", "description": "Short, clear task title."},
                "owner": {"type": "STRING", "description": "Person assigned (e.g., Elena, Marcus)."},
                "priority": {"type": "STRING", "description": "One of High, Medium, or Low."},
                "budget_usd": {"type": "NUMBER", "description": "Estimated budget in USD (0 if none)."},
            },
            "required": ["title"],
        },
    },
    {
        "name": "complete_task",
        "description": "Mark an existing task as 'done' by its numeric task_id. Requires human approval.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "task_id": {"type": "INTEGER", "description": "Numeric ID of the task to complete."},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "delete_task",
        "description": "Permanently delete a task by its numeric task_id. Requires human approval.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "task_id": {"type": "INTEGER", "description": "Numeric ID of the task to delete."},
            },
            "required": ["task_id"],
        },
    },
]


def calculate_budget(amounts: list[float], tax_percent: float = 0.0) -> dict:
    nums = [float(x) for x in amounts]
    subtotal = round(sum(nums), 2)
    tax = round(subtotal * (float(tax_percent) / 100.0), 2)
    total = round(subtotal + tax, 2)
    return {
        "item_count": len(nums),
        "subtotal_usd": subtotal,
        "tax_percent": float(tax_percent),
        "tax_usd": tax,
        "total_usd": total,
    }


def is_write_tool(tool_name: str) -> bool:
    return tool_name in WRITE_TOOLS


def execute_tool(
    tool_name: str,
    args: dict | None = None,
    db_path: Path = db.DEFAULT_DB_PATH,
) -> dict:
    """Safely dispatch a tool call by name and return a JSON-serializable dict."""
    args = args or {}

    if tool_name == "list_tasks":
        tasks = db.list_tasks(
            status=args.get("status"),
            priority=args.get("priority"),
            db_path=db_path,
        )
        return {"count": len(tasks), "tasks": tasks}

    if tool_name == "get_task_summary":
        return db.get_task_summary(db_path=db_path)

    if tool_name == "calculate_budget":
        return calculate_budget(
            amounts=args.get("amounts", []),
            tax_percent=args.get("tax_percent", 0.0),
        )

    if tool_name == "create_task":
        task = db.create_task(
            title=str(args.get("title", "")),
            owner=str(args.get("owner", "Unassigned")),
            priority=str(args.get("priority", "Medium")),
            budget_usd=float(args.get("budget_usd", 0.0)),
            db_path=db_path,
        )
        return {"created": True, "task": task}

    if tool_name == "complete_task":
        return db.complete_task(task_id=int(args["task_id"]), db_path=db_path)

    if tool_name == "delete_task":
        return db.delete_task(task_id=int(args["task_id"]), db_path=db_path)

    return {"error": f"Unknown tool: {tool_name}"}


if __name__ == "__main__":
    db.init_db()
    print("Task summary:", execute_tool("get_task_summary"))
    print("High priority open tasks:", execute_tool("list_tasks", {"status": "open", "priority": "High"}))
    print("Budget math check:", execute_tool("calculate_budget", {"amounts": [240, 480], "tax_percent": 12}))