from contextlib import contextmanager
from datetime import datetime, timezone
from importlib.resources import files
from ipaddress import ip_address
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from cli_expensetracker import auth

DEFAULT_CATEGORIES = ("food", "transport", "housing", "utilities", "entertainment", "health", "misc")


def connect(database_url: str) -> psycopg.Connection:
    options = conninfo_to_dict(database_url)
    hosts = [
        host.strip()
        for key in ("host", "hostaddr")
        for host in options.get(key, "").split(",")
        if host.strip()
    ]
    local_hosts = all(_is_local_host(host) for host in hosts)
    if not local_hosts:
        sslmode = options.get("sslmode")
        if sslmode and sslmode.lower() != "verify-full":
            raise ValueError("Remote PostgreSQL connections require sslmode=verify-full.")
        database_url = make_conninfo(database_url, sslmode="verify-full")
    return psycopg.connect(database_url, connect_timeout=5, row_factory=dict_row)


def _is_local_host(host: str) -> bool:
    if host.lower() == "localhost" or host.lower().endswith(".localhost"):
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


@contextmanager
def transaction(conn: psycopg.Connection, user_id: int | None = None):
    with conn.transaction():
        if user_id is not None:
            conn.execute("SELECT set_config('app.user_id', %s, true)", (str(user_id),))
        yield conn


def run_migrations(conn: psycopg.Connection, seed: bool = True) -> None:
    source_migrations = Path(__file__).parents[2] / "migrations"
    if source_migrations.is_dir():
        migration_files = sorted(source_migrations.glob("*.sql"))
    else:
        migration_dir = files("cli_expensetracker").joinpath("migrations")
        migration_files = sorted(migration_dir.iterdir(), key=lambda item: item.name)
    with conn.transaction():
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        for migration in migration_files:
            if migration.suffix != ".sql":
                continue
            version = migration.name
            if conn.execute("SELECT 1 FROM schema_migrations WHERE version = %s", (version,)).fetchone():
                continue
            conn.execute(migration.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
        if seed:
            users = conn.execute("SELECT id FROM app_users WHERE disabled_at IS NULL").fetchall()
            for user in users:
                with transaction(conn, user["id"]):
                    with conn.cursor() as cursor:
                        cursor.executemany(
                            "INSERT INTO categories (owner_user_id, name) VALUES (%s, %s) "
                            "ON CONFLICT (owner_user_id, name) DO NOTHING",
                            [(user["id"], name) for name in DEFAULT_CATEGORIES],
                        )


def register_user(conn: psycopg.Connection, username: str, password_hash: str) -> dict:
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (792384105,))
        role = (
            "admin"
            if conn.execute("SELECT NOT EXISTS (SELECT 1 FROM app_users) AS first_account").fetchone()[
                "first_account"
            ]
            else "user"
        )
        user = conn.execute(
            "INSERT INTO app_users (username, password_hash, role) VALUES (%s, %s, %s) "
            "RETURNING id, username, role",
            (username, password_hash, role),
        ).fetchone()
        with transaction(conn, user["id"]):
            with conn.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO categories (owner_user_id, name) VALUES (%s, %s)",
                    [(user["id"], name) for name in DEFAULT_CATEGORIES],
                )
        return user


def authenticate_user(conn: psycopg.Connection, username: str, password: str) -> dict | None:
    with conn.transaction():
        user = conn.execute(
            "SELECT id, username, password_hash, role, disabled_at, failed_login_count, locked_until "
            "FROM app_users WHERE username = %s FOR UPDATE",
            (username,),
        ).fetchone()
        if not user:
            auth.verify_password(password, auth.dummy_password_hash())
            return None
        if user["disabled_at"] or (user["locked_until"] and user["locked_until"] > datetime.now(timezone.utc)):
            auth.verify_password(password, user["password_hash"])
            return None
        if not auth.verify_password(password, user["password_hash"]):
            conn.execute(
                "UPDATE app_users SET failed_login_count = failed_login_count + 1, "
                "locked_until = CASE WHEN failed_login_count + 1 >= 5 "
                "THEN now() + INTERVAL '15 minutes' ELSE locked_until END WHERE id = %s",
                (user["id"],),
            )
            return None
        conn.execute(
            "UPDATE app_users SET failed_login_count = 0, locked_until = NULL WHERE id = %s",
            (user["id"],),
        )
        return user


def create_session(conn: psycopg.Connection, user_id: int, token: str, expires_at: datetime) -> None:
    with conn.transaction():
        conn.execute(
            "INSERT INTO auth_sessions (user_id, token_hash, expires_at) VALUES (%s, %s, %s)",
            (user_id, auth.token_digest(token), expires_at),
        )


def resolve_session(conn: psycopg.Connection, username: str, token: str) -> dict | None:
    return conn.execute(
        "SELECT u.id, u.username, u.role FROM auth_sessions s "
        "JOIN app_users u ON u.id = s.user_id "
        "WHERE u.username = %s AND s.token_hash = %s AND s.expires_at > now() "
        "AND u.disabled_at IS NULL",
        (username, auth.token_digest(token)),
    ).fetchone()


def revoke_session(conn: psycopg.Connection, username: str, token: str) -> None:
    with conn.transaction():
        conn.execute(
            "DELETE FROM auth_sessions s USING app_users u "
            "WHERE s.user_id = u.id AND u.username = %s AND s.token_hash = %s",
            (username, auth.token_digest(token)),
        )


def list_users(conn: psycopg.Connection, user_id: int) -> list[dict]:
    with transaction(conn, user_id):
        return conn.execute(
            "SELECT id, username, role, created_at, disabled_at FROM app_users ORDER BY id"
        ).fetchall()


def disable_user(conn: psycopg.Connection, actor_id: int, username: str) -> bool:
    with transaction(conn, actor_id):
        target = conn.execute(
            "SELECT id, role FROM app_users WHERE username = %s FOR UPDATE", (username,)
        ).fetchone()
        if not target:
            return False
        if target["role"] == "admin":
            raise ValueError("Administrator accounts cannot be disabled.")
        conn.execute("UPDATE app_users SET disabled_at = now() WHERE id = %s", (target["id"],))
        conn.execute("DELETE FROM auth_sessions WHERE user_id = %s", (target["id"],))
        return True


def _category_id(conn: psycopg.Connection, user_id: int, category: str | None, create: bool) -> int | None:
    if category is None:
        return None
    row = conn.execute(
        "SELECT id FROM categories WHERE owner_user_id = %s AND name = %s", (user_id, category)
    ).fetchone()
    if row:
        return row["id"]
    if not create:
        categories = conn.execute(
            "SELECT name FROM categories WHERE owner_user_id = %s ORDER BY name", (user_id,)
        ).fetchall()
        valid = ", ".join(item["name"] for item in categories)
        raise ValueError(f"Unknown category '{category}'. Valid categories: {valid}")
    return conn.execute(
        "INSERT INTO categories (owner_user_id, name) VALUES (%s, %s) RETURNING id",
        (user_id, category),
    ).fetchone()["id"]


def _expense_select() -> str:
    return (
        "SELECT e.id, e.amount, e.currency, c.name AS category, e.merchant, e.note, "
        "e.spent_at, e.created_at, e.updated_at FROM expenses e "
        "LEFT JOIN categories c ON c.id = e.category_id AND c.owner_user_id = e.owner_user_id "
    )


def add_expense(
    conn: psycopg.Connection,
    user_id: int,
    amount,
    currency: str,
    category: str | None,
    create_category: bool,
    merchant: str | None,
    note: str | None,
    spent_at: datetime,
) -> dict:
    with transaction(conn, user_id):
        category_id = _category_id(conn, user_id, category, create_category)
        return conn.execute(
            "INSERT INTO expenses "
            "(owner_user_id, amount, currency, category_id, merchant, note, spent_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id, amount, currency, merchant, note, spent_at",
            (user_id, amount, currency, category_id, merchant, note, spent_at),
        ).fetchone()


def _filters(user_id: int, category: str | None, from_at: datetime | None, to_at: datetime | None, merchant: str | None):
    clauses = ["e.owner_user_id = %s"]
    values: list = [user_id]
    if category is not None:
        clauses.append("c.name = %s")
        values.append(category)
    if from_at is not None:
        clauses.append("e.spent_at >= %s")
        values.append(from_at)
    if to_at is not None:
        clauses.append("e.spent_at < %s")
        values.append(to_at)
    if merchant is not None:
        clauses.append("e.merchant ILIKE %s")
        values.append(f"%{merchant}%")
    return " AND ".join(clauses), values


def list_expenses(
    conn: psycopg.Connection,
    user_id: int,
    category: str | None = None,
    from_at: datetime | None = None,
    to_at: datetime | None = None,
    merchant: str | None = None,
    limit: int | None = 25,
    offset: int = 0,
) -> list[dict]:
    filters, values = _filters(user_id, category, from_at, to_at, merchant)
    query = _expense_select() + f"WHERE {filters} ORDER BY e.spent_at DESC, e.id DESC"
    if limit is not None:
        query += " LIMIT %s OFFSET %s"
        values.extend((limit, offset))
    with transaction(conn, user_id):
        return conn.execute(query, values).fetchall()


def update_expense(conn: psycopg.Connection, user_id: int, expense_id: int, changes: dict) -> dict | None:
    with transaction(conn, user_id):
        if "category" in changes:
            category_id = _category_id(
                conn, user_id, changes.pop("category"), changes.pop("create_category", False)
            )
            changes["category_id"] = category_id
        assignments: list[str] = []
        values: list = []
        for key in ("amount", "currency", "category_id", "merchant", "note", "spent_at"):
            if key in changes:
                assignments.append(f"{key} = %s")
                values.append(changes[key])
        if not assignments:
            return None
        values.extend((user_id, expense_id))
        changed = conn.execute(
            f"UPDATE expenses SET {', '.join(assignments)}, updated_at = now() "
            "WHERE owner_user_id = %s AND id = %s RETURNING id",
            tuple(values),
        ).fetchone()
        if not changed:
            return None
        return conn.execute(
            _expense_select() + "WHERE e.owner_user_id = %s AND e.id = %s",
            (user_id, expense_id),
        ).fetchone()


def delete_expense(conn: psycopg.Connection, user_id: int, expense_id: int) -> bool:
    with transaction(conn, user_id):
        return conn.execute(
            "DELETE FROM expenses WHERE owner_user_id = %s AND id = %s RETURNING id",
            (user_id, expense_id),
        ).fetchone() is not None


def set_budget(conn: psycopg.Connection, user_id: int, category: str, amount) -> bool:
    with transaction(conn, user_id):
        result = conn.execute(
            "UPDATE categories SET monthly_limit = %s "
            "WHERE owner_user_id = %s AND name = %s RETURNING id",
            (amount, user_id, category),
        )
        return result.fetchone() is not None


def category_summary(
    conn: psycopg.Connection, user_id: int, start: datetime, end: datetime, default_currency: str
) -> list[dict]:
    with transaction(conn, user_id):
        categorized = conn.execute(
            "SELECT c.name AS label, COALESCE(e.currency, %s) AS currency, "
            "CASE WHEN e.currency IS NULL OR e.currency = %s THEN c.monthly_limit ELSE NULL END "
            "AS monthly_limit, COUNT(e.id) AS count, "
            "COALESCE(SUM(e.amount), 0) AS total "
            "FROM categories c LEFT JOIN expenses e ON e.owner_user_id = c.owner_user_id "
            "AND e.category_id = c.id AND e.spent_at >= %s AND e.spent_at < %s "
            "WHERE c.owner_user_id = %s GROUP BY c.id, c.name, c.monthly_limit, e.currency",
            (default_currency, default_currency, start, end, user_id),
        ).fetchall()
        uncategorized = conn.execute(
            "SELECT 'uncategorized' AS label, currency, NULL::NUMERIC(12,2) AS monthly_limit, "
            "COUNT(*) AS count, COALESCE(SUM(amount), 0) AS total "
            "FROM expenses WHERE owner_user_id = %s AND category_id IS NULL "
            "AND spent_at >= %s AND spent_at < %s GROUP BY currency",
            (user_id, start, end),
        ).fetchall()
        return categorized + uncategorized


def grouped_summary(
    conn: psycopg.Connection, user_id: int, start: datetime, end: datetime, group_by: str, timezone_name: str
) -> list[dict]:
    column = {
        "day": "(e.spent_at AT TIME ZONE %s)::date",
        "merchant": "COALESCE(e.merchant, 'unknown')",
    }[group_by]
    values = (timezone_name, user_id, start, end) if group_by == "day" else (user_id, start, end)
    with transaction(conn, user_id):
        return conn.execute(
            f"SELECT {column} AS label, e.currency, COUNT(*) AS count, SUM(e.amount) AS total "
            "FROM expenses e WHERE e.owner_user_id = %s AND e.spent_at >= %s AND e.spent_at < %s "
            "GROUP BY label, e.currency ORDER BY label, e.currency",
            values,
        ).fetchall()


def get_month_total(conn: psycopg.Connection, user_id: int, start: datetime, end: datetime) -> list[dict]:
    with transaction(conn, user_id):
        return conn.execute(
            "SELECT currency, SUM(amount) AS total FROM expenses "
            "WHERE owner_user_id = %s AND spent_at >= %s AND spent_at < %s GROUP BY currency",
            (user_id, start, end),
        ).fetchall()