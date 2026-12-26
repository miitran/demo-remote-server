
import json
import sqlite3
from datetime import datetime
from pathlib import Path

import aiosqlite
from fastmcp import FastMCP


# ==================================================
# PROJECT CONFIGURATION
# ==================================================

PROJECT_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_DIR / "data"

DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "expenses.db"
CATEGORIES_PATH = PROJECT_DIR / "categories.json"

DATE_FORMAT = "%d/%m/%Y"
DATABASE_DATE_FORMAT = "%Y-%m-%d"

mcp = FastMCP("ExpenseTracker")


# ==================================================
# DATABASE INITIALIZATION
# ==================================================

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


# ==================================================
# DATE VALIDATION AND CONVERSION
# ==================================================

def validate_date(value: str) -> str:
    """
    Validate Indian date format DD/MM/YYYY
    and convert it to ISO format YYYY-MM-DD.
    """

    try:
        parsed_date = datetime.strptime(value, DATE_FORMAT)

        # Ensure strict DD/MM/YYYY formatting
        if parsed_date.strftime(DATE_FORMAT) != value:
            raise ValueError()

        return parsed_date.strftime(DATABASE_DATE_FORMAT)

    except (ValueError, TypeError):
        raise ValueError(
            "Invalid date. Please use Indian date format DD/MM/YYYY."
        )


def format_date(value: str) -> str:
    """Convert database ISO date into DD/MM/YYYY."""

    parsed_date = datetime.strptime(
        value, DATABASE_DATE_FORMAT
    )

    return parsed_date.strftime(DATE_FORMAT)


def validate_date_range(start_date: str, end_date: str):
    start_iso = validate_date(start_date)
    end_iso = validate_date(end_date)

    if start_iso > end_iso:
        raise ValueError(
            "Start date cannot be after end date."
        )

    return start_iso, end_iso


# ==================================================
# TOOL 1: ADD EXPENSE
# ==================================================

@mcp.tool()
async def add_expense(
    date: str,
    amount: float,
    category: str,
    subcategory: str = "",
    note: str = ""
):
    """
    Add a new expense entry.

    Date format: DD/MM/YYYY
    """

    try:
        db_date = validate_date(date)

        amount = float(amount)

        if amount <= 0:
            raise ValueError(
                "Amount must be greater than zero."
            )

        if not category or not category.strip():
            raise ValueError(
                "Category cannot be empty."
            )

        async with aiosqlite.connect(DB_PATH) as conn:

            cursor = await conn.execute(
                """
                INSERT INTO expenses
                (date, amount, category, subcategory, note)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    db_date,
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
                "date": date,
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


# ==================================================
# TOOL 2: LIST EXPENSES
# ==================================================

@mcp.tool()
async def list_expenses(
    start_date: str,
    end_date: str
):
    """
    List expenses within an inclusive date range.

    Both dates must use DD/MM/YYYY.
    """

    try:
        start_iso, end_iso = validate_date_range(
            start_date, end_date
        )

        async with aiosqlite.connect(DB_PATH) as conn:

            conn.row_factory = aiosqlite.Row

            cursor = await conn.execute(
                """
                SELECT
                    id,
                    date,
                    amount,
                    category,
                    subcategory,
                    note
                FROM expenses
                WHERE date BETWEEN ? AND ?
                ORDER BY date DESC, id DESC
                """,
                (start_iso, end_iso)
            )

            rows = await cursor.fetchall()

            expenses = []

            for row in rows:
                expense = dict(row)

                expense["date"] = format_date(
                    expense["date"]
                )

                expenses.append(expense)

            return expenses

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


# ==================================================
# TOOL 3: SUMMARIZE EXPENSES
# ==================================================

@mcp.tool()
async def summarize(
    start_date: str,
    end_date: str,
    category: str = None
):
    """
    Summarize expenses by category.

    Date format: DD/MM/YYYY
    """

    try:
        start_iso, end_iso = validate_date_range(
            start_date, end_date
        )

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

            params = [start_iso, end_iso]

            if category:
                query += " AND category = ?"
                params.append(category)

            query += """
                GROUP BY category
                ORDER BY total_amount DESC
            """

            cursor = await conn.execute(
                query, params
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
            "message": f"Error summarizing expenses: {str(e)}"
        }


# ==================================================
# RESOURCE: EXPENSE CATEGORIES
# ==================================================

@mcp.resource(
    "expense:///categories",
    mime_type="application/json"
)
def categories():
    """Return available expense categories."""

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

            with open(
                CATEGORIES_PATH,
                "r",
                encoding="utf-8"
            ) as file:

                return json.load(file)

        return default_categories

    except Exception as e:
        return {
            "error": f"Could not load categories: {str(e)}"
        }


# ==================================================
# SERVER ENTRY POINT
# ==================================================

def main():
    print("=" * 50)
    print("ExpenseTracker MCP Server")
    print("=" * 50)

    print(f"Project directory: {PROJECT_DIR}")
    print(f"Database location: {DB_PATH}")
    print("Transport: HTTP")
    print("Host: 0.0.0.0")
    print("Port: 8000")
    print("MCP endpoint: /mcp")

    mcp.run(
        transport="http",
        host="0.0.0.0",
        port=8000
    )


if __name__ == "__main__":
    main()
