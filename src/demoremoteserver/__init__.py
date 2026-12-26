
import json
import sqlite3
from datetime import date
from pathlib import Path

import aiosqlite
from fastmcp import FastMCP


# --------------------------------------------------
# PROJECT CONFIGURATION
# --------------------------------------------------

PROJECT_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_DIR / "data"

DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "expenses.db"
CATEGORIES_PATH = PROJECT_DIR / "categories.json"

mcp = FastMCP("ExpenseTracker")


# --------------------------------------------------
# DATABASE INITIALIZATION
# --------------------------------------------------

def init_db():
    try:
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("PRAGMA journal_mode=WAL")

            conn.execute("""
                CREATE TABLE IF NOT EXISTS expenses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    date TEXT NOT NULL,
                    amount REAL NOT NULL CHECK(amount > 0),
                    category TEXT NOT NULL,
                    subcategory TEXT DEFAULT '',
                    note TEXT DEFAULT ''
                )
            """)

            conn.commit()

        print(f"Database initialized: {DB_PATH}")

    except Exception as e:
        print(f"Database initialization failed: {e}")
        raise


init_db()


# --------------------------------------------------
# INPUT VALIDATION
# --------------------------------------------------

def validate_date(value: str):
    try:
        date.fromisoformat(value)
    except (ValueError, TypeError):
        raise ValueError("Invalid date. Use YYYY-MM-DD format.")


def validate_date_range(start_date: str, end_date: str):
    validate_date(start_date)
    validate_date(end_date)

    if start_date > end_date:
        raise ValueError("Start date cannot be after end date.")


# --------------------------------------------------
# TOOL 1: ADD EXPENSE
# --------------------------------------------------

@mcp.tool()
async def add_expense(
    date: str,
    amount: float,
    category: str,
    subcategory: str = "",
    note: str = ""
):
    """Add a new expense entry to the database."""

    try:
        validate_date(date)

        amount = float(amount)

        if amount <= 0:
            raise ValueError("Amount must be greater than zero.")

        if not category or not category.strip():
            raise ValueError("Category cannot be empty.")

        async with aiosqlite.connect(DB_PATH) as conn:

            cursor = await conn.execute(
                """
                INSERT INTO expenses
                (date, amount, category, subcategory, note)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    date,
                    amount,
                    category.strip(),
                    subcategory.strip(),
                    note.strip()
                )
            )

            expense_id = cursor.lastrowid

            await conn.commit()

            return {
                "status": "success",
                "id": expense_id,
                "message": "Expense added successfully."
            }

    except ValueError as e:
        return {
            "status": "error",
            "message": str(e)
        }

    except Exception as e:
        return {
            "status": "error",
            "message": f"Database error: {str(e)}"
        }


# --------------------------------------------------
# TOOL 2: LIST EXPENSES
# --------------------------------------------------

@mcp.tool()
async def list_expenses(start_date: str, end_date: str):
    """List all expenses within an inclusive date range."""

    try:
        validate_date_range(start_date, end_date)

        async with aiosqlite.connect(DB_PATH) as conn:

            conn.row_factory = aiosqlite.Row

            cursor = await conn.execute(
                """
                SELECT id, date, amount, category, subcategory, note
                FROM expenses
                WHERE date BETWEEN ? AND ?
                ORDER BY date DESC, id DESC
                """,
                (start_date, end_date)
            )

            rows = await cursor.fetchall()

            return [dict(row) for row in rows]

    except ValueError as e:
        return {
            "status": "error",
            "message": str(e)
        }

    except Exception as e:
        return {
            "status": "error",
            "message": f"Error listing expenses: {str(e)}"
        }


# --------------------------------------------------
# TOOL 3: SUMMARIZE EXPENSES
# --------------------------------------------------

@mcp.tool()
async def summarize(
    start_date: str,
    end_date: str,
    category: str = None
):
    """Summarize expenses by category within an inclusive date range."""

    try:
        validate_date_range(start_date, end_date)

        async with aiosqlite.connect(DB_PATH) as conn:

            conn.row_factory = aiosqlite.Row

            query = """
                SELECT
                    category,
                    SUM(amount) AS total_amount,
                    COUNT(*) AS count
                FROM expenses
                WHERE date BETWEEN ? AND ?
            """

            params = [start_date, end_date]

            if category:
                query += " AND category = ?"
                params.append(category)

            query += """
                GROUP BY category
                ORDER BY total_amount DESC
            """

            cursor = await conn.execute(query, params)

            rows = await cursor.fetchall()

            return [dict(row) for row in rows]

    except ValueError as e:
        return {
            "status": "error",
            "message": str(e)
        }

    except Exception as e:
        return {
            "status": "error",
            "message": f"Error summarizing expenses: {str(e)}"
        }


# --------------------------------------------------
# RESOURCE: EXPENSE CATEGORIES
# --------------------------------------------------

@mcp.resource(
    "expense:///categories",
    mime_type="application/json"
)
def categories():
    """Provide available expense categories."""

    default_categories = {
        "categories": [
            "Food & Dining",
            "Transportation",
            "Shopping",
            "Entertainment",
            "Bills & Utilities",
            "Healthcare",
            "Travel",
            "Education",
            "Business",
            "Other"
        ]
    }

    try:
        if CATEGORIES_PATH.exists():
            with open(CATEGORIES_PATH, "r", encoding="utf-8") as file:
                return json.load(file)

        return default_categories

    except Exception as e:
        return {
            "error": f"Could not load categories: {str(e)}"
        }


# --------------------------------------------------
# SERVER ENTRY POINT
# --------------------------------------------------

def main():
    print("Starting ExpenseTracker MCP Server...")
    print(f"Database: {DB_PATH}")
    print("HTTP Server: http://127.0.0.1:8000")
    print("MCP Endpoint: http://127.0.0.1:8000/mcp")

    mcp.run(
        transport="http",
        host="0.0.0.0",
        port=8000
    )


if __name__ == "__main__":
    main()
