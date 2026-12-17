import os
import secrets

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row

from cli_expensetracker import db


@pytest.fixture
def test_database():
    database_url = os.getenv("TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set TEST_DATABASE_URL to run PostgreSQL integration tests.")
    schema = f"expense_test_{secrets.token_hex(8)}"
    with psycopg.connect(database_url, row_factory=dict_row, autocommit=True) as conn:
        role = conn.execute(
            "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        if not role or role["rolsuper"] or role["rolbypassrls"]:
            pytest.fail("TEST_DATABASE_URL must use a non-superuser role without BYPASSRLS.")
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
        try:
            db.run_migrations(conn, seed=False)
            yield conn
        finally:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))