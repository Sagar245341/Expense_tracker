from datetime import datetime, timezone
from decimal import Decimal

from cli_expensetracker import auth, db


def test_user_records_are_isolated_and_migrations_repeat(test_database):
    conn = test_database
    db.run_migrations(conn, seed=False)
    first = db.register_user(conn, "alice", auth.hash_password("correct horse battery staple"))
    second = db.register_user(conn, "bob", auth.hash_password("another secure password"))
    assert first["role"] == "admin"
    assert second["role"] == "user"

    spent_at = datetime(2026, 3, 10, tzinfo=timezone.utc)
    db.add_expense(conn, first["id"], Decimal("12.34"), "USD", "food", False, "Cafe", None, spent_at)
    db.add_expense(conn, second["id"], Decimal("99.00"), "USD", "food", False, "Cafe", None, spent_at)
    db.add_expense(conn, first["id"], Decimal("5.00"), "EUR", "food", False, "Cafe", None, spent_at)
    injection_category = "food' OR 1=1 --"
    db.add_expense(conn, first["id"], Decimal("1.00"), "USD", injection_category, True, None, None, spent_at)

    rows = db.list_expenses(conn, first["id"])
    assert len(rows) == 3
    assert db.list_expenses(conn, first["id"], category=injection_category)[0]["category"] == injection_category
    with db.transaction(conn, first["id"]):
        assert conn.execute("SELECT id FROM expenses WHERE owner_user_id = %s", (second["id"],)).fetchall() == []

    assert db.set_budget(conn, first["id"], "food", Decimal("20.00"))
    summary = db.category_summary(
        conn,
        first["id"],
        datetime(2026, 3, 1, tzinfo=timezone.utc),
        datetime(2026, 4, 1, tzinfo=timezone.utc),
        "USD",
    )
    food_usd = next(row for row in summary if row["label"] == "food" and row["currency"] == "USD")
    food_eur = next(row for row in summary if row["label"] == "food" and row["currency"] == "EUR")
    assert food_usd["total"] == Decimal("12.34")
    assert food_usd["monthly_limit"] == Decimal("20.00")
    assert food_eur["total"] == Decimal("5.00")
    assert food_eur["monthly_limit"] is None

    grouped = db.grouped_summary(
        conn, first["id"], datetime(2026, 3, 1, tzinfo=timezone.utc),
        datetime(2026, 4, 1, tzinfo=timezone.utc), "day", "UTC",
    )
    assert any(row["label"].isoformat() == "2026-03-10" for row in grouped)
    totals = db.get_month_total(
        conn, first["id"], datetime(2026, 3, 1, tzinfo=timezone.utc),
        datetime(2026, 4, 1, tzinfo=timezone.utc),
    )
    assert {row["currency"]: row["total"] for row in totals} == {
        "USD": Decimal("13.34"),
        "EUR": Decimal("5.00"),
    }

    updated = db.update_expense(conn, first["id"], rows[0]["id"], {"amount": Decimal("13.34")})
    assert updated is not None
    assert db.delete_expense(conn, first["id"], rows[0]["id"])

    token, expiry = auth.issue_session()
    db.create_session(conn, second["id"], token, expiry)
    assert db.resolve_session(conn, "bob", token)["id"] == second["id"]
    db.revoke_session(conn, "bob", token)
    assert db.resolve_session(conn, "bob", token) is None


def test_login_lockout_after_five_failures(test_database):
    conn = test_database
    user = db.register_user(conn, "carol", auth.hash_password("correct horse battery staple"))
    for _ in range(5):
        assert db.authenticate_user(conn, user["username"], "incorrect password") is None
    assert db.authenticate_user(conn, user["username"], "correct horse battery staple") is None