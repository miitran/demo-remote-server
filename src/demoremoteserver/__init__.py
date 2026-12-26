
"""
ExpenseTracker MCP Server
Multi-user personal finance management using FastMCP and SQLite.

Security:
- User identity comes from the authenticated access token.
- Never accepts user_id from tool arguments.
- Every financial query is scoped to the authenticated user.
- Local development identity is explicitly opt-in.
"""

import os
import re
import sqlite3
import tempfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Optional

import aiosqlite
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_access_token


# ============================================================
# CONFIGURATION
# ============================================================

PROJECT_DIR = Path(__file__).resolve().parents[2]

APP_NAME = "ExpenseTracker"
APP_ENV = os.getenv("APP_ENV", "production").lower()

DEFAULT_CATEGORIES = [
    "Food & Dining",
    "Transportation",
    "Shopping",
    "Entertainment",
    "Bills & Utilities",
    "Healthcare",
    "Travel",
    "Education",
    "Business",
    "Rent",
    "Groceries",
    "Subscriptions",
    "Personal Care",
    "Other",
]

# DATABASE_PATH can point to a persistent mounted volume.
configured_db_path = os.getenv("DATABASE_PATH")

if configured_db_path:
    DB_PATH = Path(configured_db_path).expanduser()
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
else:
    try:
        local_data_dir = PROJECT_DIR / "data"
        local_data_dir.mkdir(parents=True, exist_ok=True)
        DB_PATH = local_data_dir / "expenses.db"
    except OSError:
        # Cloud fallback. Temporary storage is NOT durable.
        cloud_data_dir = Path(tempfile.gettempdir()) / "expense-tracker"
        cloud_data_dir.mkdir(parents=True, exist_ok=True)
        DB_PATH = cloud_data_dir / "expenses.db"

DB_PATH = DB_PATH.resolve()

MAX_AMOUNT = Decimal("999999999.99")
MAX_NOTE_LENGTH = 1000
MAX_CATEGORY_LENGTH = 60
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 25

mcp = FastMCP(APP_NAME)


# ============================================================
# AUTHENTICATION AND USER ISOLATION
# ============================================================

def get_current_user_id() -> str:
    """
    Obtain the current user's identity from a verified access token.

    Never trust user IDs supplied as tool arguments.
    """

    token = get_access_token()

    if token is not None:
        claims = token.claims or {}

        # Prefer stable identity-provider subject identifiers.
        possible_ids = [
            claims.get("sub"),
            claims.get("oid"),
            claims.get("user_id"),
            claims.get("userId"),
            claims.get("email"),
            claims.get("preferred_username"),
        ]

        for identity in possible_ids:
            if identity is not None and str(identity).strip():
                return str(identity).strip()

        raise PermissionError(
            "Authenticated token does not contain a usable user identity."
        )

    # Explicit local-only development mode.
    if (
        APP_ENV == "development"
        and os.getenv("ALLOW_INSECURE_LOCAL_DEV", "").lower() == "true"
    ):
        local_user = os.getenv("EXPENSE_TRACKER_DEV_USER_ID", "").strip()

        if local_user:
            return f"local:{local_user}"

    raise PermissionError(
        "Authentication required. Connect through an authenticated "
        "MCP Gateway account. For local testing, configure the "
        "development-only environment variables."
    )


# ============================================================
# DATE AND AMOUNT VALIDATION
# ============================================================

def parse_date(value: str) -> str:
    """
    Accept DD/MM/YYYY and store dates internally as YYYY-MM-DD.
    """

    if not isinstance(value, str):
        raise ValueError("Date must be a string in DD/MM/YYYY format.")

    if not re.fullmatch(r"\d{2}/\d{2}/\d{4}", value):
        raise ValueError("Invalid date format. Use DD/MM/YYYY.")

    try:
        parsed = datetime.strptime(value, "%d/%m/%Y")
        return parsed.strftime("%Y-%m-%d")
    except ValueError:
        raise ValueError("Invalid calendar date. Check day, month and year.")


def display_date(value: str) -> str:
    return datetime.strptime(value, "%Y-%m-%d").strftime("%d/%m/%Y")


def validate_date_range(start_date: str, end_date: str):
    start = parse_date(start_date)
    end = parse_date(end_date)

    if start > end:
        raise ValueError("Start date cannot be after end date.")

    return start, end


def to_paise(amount) -> int:
    """
    Store money as integer paise to avoid floating-point errors.
    """

    try:
        value = Decimal(str(amount))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Enter a valid monetary amount.")

    if not value.is_finite():
        raise ValueError("Amount must be a finite number.")

    if value <= 0:
        raise ValueError("Amount must be greater than zero.")

    if value > MAX_AMOUNT:
        raise ValueError("Amount exceeds the permitted limit.")

    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    if value != rounded:
        raise ValueError("Maximum two decimal places are allowed.")

    return int(rounded * 100)


def format_amount(paise: int) -> str:
    return f"{Decimal(paise) / Decimal(100):.2f}"


def validate_text(value: str, field: str, max_length: int) -> str:
    if value is None:
        return ""

    if not isinstance(value, str):
        raise ValueError(f"{field} must be text.")

    value = value.strip()

    if len(value) > max_length:
        raise ValueError(f"{field} cannot exceed {max_length} characters.")

    return value


def validate_category(category: str) -> str:
    category = validate_text(
        category, "Category", MAX_CATEGORY_LENGTH
    )

    if not category:
        raise ValueError("Category cannot be empty.")

    return category


# ============================================================
# DATABASE CONNECTION
# ============================================================

@asynccontextmanager
async def database():
    """
    Provides a managed asynchronous SQLite connection.
    """

    async with aiosqlite.connect(
        str(DB_PATH),
        timeout=30
    ) as conn:

        conn.row_factory = aiosqlite.Row

        await conn.execute("PRAGMA foreign_keys = ON")
        await conn.execute("PRAGMA busy_timeout = 30000")

        yield conn


# ============================================================
# DATABASE INITIALIZATION
# ============================================================

def init_db():
    """
    Initialize tables and indexes.

    Safe to run repeatedly. Does not delete existing transactions.
    """

    with sqlite3.connect(str(DB_PATH), timeout=30) as conn:

        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,

                user_id TEXT NOT NULL,

                transaction_type TEXT NOT NULL
                    CHECK(transaction_type IN ('expense', 'income')),

                transaction_date TEXT NOT NULL,

                amount_paise INTEGER NOT NULL
                    CHECK(amount_paise > 0),

                category TEXT NOT NULL,

                subcategory TEXT NOT NULL DEFAULT '',

                note TEXT NOT NULL DEFAULT '',

                created_at TEXT NOT NULL,

                updated_at TEXT NOT NULL
            )
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_transactions_user_date
            ON transactions(user_id, transaction_date DESC)
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_transactions_user_category
            ON transactions(user_id, category)
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_transactions_user_type_date
            ON transactions(user_id, transaction_type, transaction_date)
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS user_categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                category TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(user_id, category)
            )
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_user_categories
            ON user_categories(user_id)
        """)

        conn.commit()

    print(f"Database initialized successfully: {DB_PATH}")


init_db()


# ============================================================
# SHARED DATABASE HELPERS
# ============================================================

def current_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def transaction_to_dict(row) -> dict:
    return {
        "id": row["id"],
        "type": row["transaction_type"],
        "date": display_date(row["transaction_date"]),
        "amount": format_amount(row["amount_paise"]),
        "currency": "INR",
        "category": row["category"],
        "subcategory": row["subcategory"],
        "note": row["note"],
    }


async def insert_transaction(
    transaction_type: str,
    transaction_date: str,
    amount,
    category: str,
    subcategory: str = "",
    note: str = "",
):
    user_id = get_current_user_id()

    db_date = parse_date(transaction_date)
    amount_paise = to_paise(amount)
    category = validate_category(category)

    subcategory = validate_text(
        subcategory, "Subcategory", MAX_CATEGORY_LENGTH
    )

    note = validate_text(note, "Note", MAX_NOTE_LENGTH)

    timestamp = current_timestamp()

    async with database() as conn:

        async with conn.execute(
            """
            INSERT INTO transactions (
                user_id,
                transaction_type,
                transaction_date,
                amount_paise,
                category,
                subcategory,
                note,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                transaction_type,
                db_date,
                amount_paise,
                category,
                subcategory,
                note,
                timestamp,
                timestamp,
            ),
        ) as cursor:

            transaction_id = cursor.lastrowid

        await conn.commit()

    return {
        "status": "success",
        "id": transaction_id,
        "type": transaction_type,
        "date": transaction_date,
        "amount": format_amount(amount_paise),
        "currency": "INR",
        "message": f"{transaction_type.capitalize()} recorded successfully.",
    }


# ============================================================
# TOOL 1: ADD EXPENSE
# ============================================================

@mcp.tool()
async def add_expense(
    date: str,
    amount: float,
    category: str,
    subcategory: str = "",
    note: str = "",
):
    """Record a personal expense in INR using DD/MM/YYYY date format."""

    try:
        return await insert_transaction(
            "expense", date, amount, category, subcategory, note
        )
    except (ValueError, PermissionError) as e:
        return {"status": "error", "message": str(e)}
    except Exception:
        return {
            "status": "error",
            "message": "Unable to record expense. Check server logs.",
        }


# ============================================================
# TOOL 2: ADD INCOME
# ============================================================

@mcp.tool()
async def add_income(
    date: str,
    amount: float,
    category: str = "Other Income",
    subcategory: str = "",
    note: str = "",
):
    """Record salary, freelance income, refunds or other personal income."""

    try:
        return await insert_transaction(
            "income", date, amount, category, subcategory, note
        )
    except (ValueError, PermissionError) as e:
        return {"status": "error", "message": str(e)}
    except Exception:
        return {
            "status": "error",
            "message": "Unable to record income. Check server logs.",
        }


# ============================================================
# TOOL 3: LIST EXPENSES
# ============================================================

@mcp.tool()
async def list_expenses(
    start_date: str,
    end_date: str,
    category: Optional[str] = None,
    limit: int = DEFAULT_PAGE_SIZE,
    offset: int = 0,
):
    """List only your expenses within an inclusive DD/MM/YYYY date range."""

    try:
        user_id = get_current_user_id()
        start, end = validate_date_range(start_date, end_date)

        if not 1 <= limit <= MAX_PAGE_SIZE:
            raise ValueError(f"Limit must be between 1 and {MAX_PAGE_SIZE}.")

        if offset < 0:
            raise ValueError("Offset cannot be negative.")

        query = """
            SELECT *
            FROM transactions
            WHERE user_id = ?
              AND transaction_type = 'expense'
              AND transaction_date BETWEEN ? AND ?
        """

        params = [user_id, start, end]

        if category:
            query += " AND category = ?"
            params.append(validate_category(category))

        query += """
            ORDER BY transaction_date DESC, id DESC
            LIMIT ? OFFSET ?
        """

        params.extend([limit, offset])

        async with database() as conn:
            async with conn.execute(query, params) as cursor:
                rows = await cursor.fetchall()

        return {
            "status": "success",
            "count": len(rows),
            "expenses": [transaction_to_dict(row) for row in rows],
        }

    except (ValueError, PermissionError) as e:
        return {"status": "error", "message": str(e)}
    except Exception:
        return {
            "status": "error",
            "message": "Unable to retrieve expenses.",
        }


# ============================================================
# TOOL 4: LIST ALL TRANSACTIONS
# ============================================================

@mcp.tool()
async def list_transactions(
    start_date: str,
    end_date: str,
    transaction_type: str = "all",
    category: Optional[str] = None,
    limit: int = DEFAULT_PAGE_SIZE,
    offset: int = 0,
):
    """List your own income and expenses within a date range."""

    try:
        user_id = get_current_user_id()
        start, end = validate_date_range(start_date, end_date)

        if transaction_type not in ("all", "income", "expense"):
            raise ValueError("Type must be all, income or expense.")

        if not 1 <= limit <= MAX_PAGE_SIZE or offset < 0:
            raise ValueError("Invalid pagination parameters.")

        query = """
            SELECT *
            FROM transactions
            WHERE user_id = ?
              AND transaction_date BETWEEN ? AND ?
        """

        params = [user_id, start, end]

        if transaction_type != "all":
            query += " AND transaction_type = ?"
            params.append(transaction_type)

        if category:
            query += " AND category = ?"
            params.append(validate_category(category))

        query += """
            ORDER BY transaction_date DESC, id DESC
            LIMIT ? OFFSET ?
        """

        params.extend([limit, offset])

        async with database() as conn:
            async with conn.execute(query, params) as cursor:
                rows = await cursor.fetchall()

        return {
            "status": "success",
            "count": len(rows),
            "transactions": [transaction_to_dict(row) for row in rows],
        }

    except (ValueError, PermissionError) as e:
        return {"status": "error", "message": str(e)}
    except Exception:
        return {
            "status": "error",
            "message": "Unable to retrieve transactions.",
        }


# ============================================================
# TOOL 5: UPDATE TRANSACTION
# ============================================================

@mcp.tool()
async def update_transaction(
    transaction_id: int,
    date: Optional[str] = None,
    amount: Optional[float] = None,
    category: Optional[str] = None,
    subcategory: Optional[str] = None,
    note: Optional[str] = None,
):
    """Update one of your own transactions. Other users' records are inaccessible."""

    try:
        user_id = get_current_user_id()

        if transaction_id <= 0:
            raise ValueError("Invalid transaction ID.")

        updates = []
        params = []

        if date is not None:
            updates.append("transaction_date = ?")
            params.append(parse_date(date))

        if amount is not None:
            updates.append("amount_paise = ?")
            params.append(to_paise(amount))

        if category is not None:
            updates.append("category = ?")
            params.append(validate_category(category))

        if subcategory is not None:
            updates.append("subcategory = ?")
            params.append(
                validate_text(subcategory, "Subcategory", MAX_CATEGORY_LENGTH)
            )

        if note is not None:
            updates.append("note = ?")
            params.append(validate_text(note, "Note", MAX_NOTE_LENGTH))

        if not updates:
            raise ValueError("Provide at least one field to update.")

        updates.append("updated_at = ?")
        params.append(current_timestamp())

        # CRITICAL: owner condition is part of the UPDATE itself.
        query = f"""
            UPDATE transactions
            SET {", ".join(updates)}
            WHERE id = ?
              AND user_id = ?
        """

        params.extend([transaction_id, user_id])

        async with database() as conn:
            cursor = await conn.execute(query, params)
            await conn.commit()

            if cursor.rowcount == 0:
                return {
                    "status": "error",
                    "message": "Transaction not found or access denied.",
                }

        return {
            "status": "success",
            "message": "Transaction updated successfully.",
        }

    except (ValueError, PermissionError) as e:
        return {"status": "error", "message": str(e)}
    except Exception:
        return {
            "status": "error",
            "message": "Unable to update transaction.",
        }


# ============================================================
# TOOL 6: DELETE TRANSACTION
# ============================================================

@mcp.tool()
async def delete_transaction(transaction_id: int):
    """Permanently delete one of your own transactions."""

    try:
        user_id = get_current_user_id()

        if transaction_id <= 0:
            raise ValueError("Invalid transaction ID.")

        async with database() as conn:

            cursor = await conn.execute(
                """
                DELETE FROM transactions
                WHERE id = ?
                  AND user_id = ?
                """,
                (transaction_id, user_id),
            )

            await conn.commit()

            if cursor.rowcount == 0:
                return {
                    "status": "error",
                    "message": "Transaction not found or access denied.",
                }

        return {
            "status": "success",
            "message": "Transaction deleted successfully.",
        }

    except (ValueError, PermissionError) as e:
        return {"status": "error", "message": str(e)}
    except Exception:
        return {
            "status": "error",
            "message": "Unable to delete transaction.",
        }


# ============================================================
# TOOL 7: SUMMARIZE EXPENSES
# ============================================================

@mcp.tool()
async def summarize(
    start_date: str,
    end_date: str,
    category: Optional[str] = None,
):
    """Generate your category-wise expense summary for a date range."""

    try:
        user_id = get_current_user_id()
        start, end = validate_date_range(start_date, end_date)

        query = """
            SELECT
                category,
                SUM(amount_paise) AS total_amount_paise,
                COUNT(*) AS transaction_count
            FROM transactions
            WHERE user_id = ?
              AND transaction_type = 'expense'
              AND transaction_date BETWEEN ? AND ?
        """

        params = [user_id, start, end]

        if category:
            query += " AND category = ?"
            params.append(validate_category(category))

        query += """
            GROUP BY category
            ORDER BY total_amount_paise DESC
        """

        async with database() as conn:
            async with conn.execute(query, params) as cursor:
                rows = await cursor.fetchall()

        return {
            "status": "success",
            "currency": "INR",
            "categories": [
                {
                    "category": row["category"],
                    "total": format_amount(row["total_amount_paise"]),
                    "transaction_count": row["transaction_count"],
                }
                for row in rows
            ],
        }

    except (ValueError, PermissionError) as e:
        return {"status": "error", "message": str(e)}
    except Exception:
        return {
            "status": "error",
            "message": "Unable to summarize expenses.",
        }


# ============================================================
# TOOL 8: MONTHLY FINANCIAL SUMMARY
# ============================================================

@mcp.tool()
async def monthly_summary(year: int, month: int):
    """Show your monthly income, expenses, savings and category breakdown."""

    try:
        user_id = get_current_user_id()

        if not 2000 <= year <= 2100:
            raise ValueError("Invalid year.")

        if not 1 <= month <= 12:
            raise ValueError("Month must be between 1 and 12.")

        month_start = f"{year:04d}-{month:02d}-01"

        if month == 12:
            next_month = f"{year + 1:04d}-01-01"
        else:
            next_month = f"{year:04d}-{month + 1:02d}-01"

        async with database() as conn:

            async with conn.execute(
                """
                SELECT
                    transaction_type,
                    COALESCE(SUM(amount_paise), 0) AS total
                FROM transactions
                WHERE user_id = ?
                  AND transaction_date >= ?
                  AND transaction_date < ?
                GROUP BY transaction_type
                """,
                (user_id, month_start, next_month),
            ) as cursor:
                totals = await cursor.fetchall()

            async with conn.execute(
                """
                SELECT
                    category,
                    SUM(amount_paise) AS total,
                    COUNT(*) AS count
                FROM transactions
                WHERE user_id = ?
                  AND transaction_type = 'expense'
                  AND transaction_date >= ?
                  AND transaction_date < ?
                GROUP BY category
                ORDER BY total DESC
                """,
                (user_id, month_start, next_month),
            ) as cursor:
                categories = await cursor.fetchall()

        totals_map = {
            row["transaction_type"]: row["total"]
            for row in totals
        }

        income = totals_map.get("income", 0)
        expenses = totals_map.get("expense", 0)

        return {
            "status": "success",
            "month": f"{month:02d}/{year}",
            "currency": "INR",
            "total_income": format_amount(income),
            "total_expenses": format_amount(expenses),
            "net_balance": format_amount(income - expenses),
            "category_breakdown": [
                {
                    "category": row["category"],
                    "total": format_amount(row["total"]),
                    "transaction_count": row["count"],
                }
                for row in categories
            ],
        }

    except (ValueError, PermissionError) as e:
        return {"status": "error", "message": str(e)}
    except Exception:
        return {
            "status": "error",
            "message": "Unable to generate monthly summary.",
        }


# ============================================================
# TOOL 9: ADD PERSONAL CATEGORY
# ============================================================

@mcp.tool()
async def add_category(category: str):
    """Create a custom expense category visible only to your account."""

    try:
        user_id = get_current_user_id()
        category = validate_category(category)

        async with database() as conn:

            await conn.execute(
                """
                INSERT INTO user_categories (user_id, category, created_at)
                VALUES (?, ?, ?)
                """,
                (user_id, category, current_timestamp()),
            )

            await conn.commit()

        return {
            "status": "success",
            "category": category,
            "message": "Personal category created.",
        }

    except PermissionError as e:
        return {"status": "error", "message": str(e)}
    except sqlite3.IntegrityError:
        return {
            "status": "error",
            "message": "This personal category already exists.",
        }
    except ValueError as e:
        return {"status": "error", "message": str(e)}
    except Exception:
        return {
            "status": "error",
            "message": "Unable to create category.",
        }


# ============================================================
# RESOURCE: DEFAULT EXPENSE CATEGORIES
# ============================================================

@mcp.resource(
    "expense:///categories",
    mime_type="application/json",
)
def categories():
    """Return the standard expense and income category suggestions."""

    return {
        "currency": "INR",
        "date_format": "DD/MM/YYYY",
        "expense_categories": DEFAULT_CATEGORIES,
        "income_categories": [
            "Salary",
            "Freelance",
            "Business Income",
            "Investment Returns",
            "Interest",
            "Refund",
            "Gift",
            "Other Income",
        ],
    }


# ============================================================
# SERVER ENTRY POINT
# ============================================================

def main():
    print("=" * 55)
    print("ExpenseTracker MCP Server")
    print("=" * 55)
    print(f"Environment: {APP_ENV}")
    print(f"Database: {DB_PATH}")
    print("Currency: INR")
    print("Date format: DD/MM/YYYY")
    print("User isolation: Enabled")
    print("Transport: HTTP")
    print("Endpoint: http://127.0.0.1:8000/mcp")
    print("=" * 55)

    mcp.run(
        transport="http",
        host="0.0.0.0",
        port=int(os.getenv("PORT", "8000")),
    )


if __name__ == "__main__":
    main()
