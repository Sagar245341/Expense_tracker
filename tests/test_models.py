from datetime import date, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from cli_expensetracker.auth import hash_password, verify_password
from cli_expensetracker.db import connect
from cli_expensetracker.formatters import export_expenses
from cli_expensetracker.models import (
    normalize_category,
    normalize_currency,
    normalize_username,
    parse_amount,
    parse_datetime,
    parse_month,
)


def test_amount_uses_fixed_precision_and_rejects_invalid_values():
    assert parse_amount("10.2") == Decimal("10.20")
    assert parse_amount("0", allow_zero=True) == Decimal("0.00")
    assert parse_amount("0E+999999999", allow_zero=True) == Decimal("0.00")
    for invalid in ("0", "-1", "1.001", "NaN", "Infinity", "10000000000"):
        with pytest.raises(ValueError):
            parse_amount(invalid)


def test_normalization_and_datetime_timezone():
    assert normalize_currency(" inr ") == "INR"
    assert normalize_category(" Food ") == "food"
    assert normalize_username("Alice-1") == "alice-1"
    assert parse_datetime("2026-03-10", "America/Los_Angeles").isoformat() == "2026-03-10T07:00:00+00:00"
    assert parse_datetime("2026-03-10T10:00:00+02:00", "UTC").tzinfo == timezone.utc
    with pytest.raises(ValueError):
        normalize_currency("US")
    with pytest.raises(ValueError):
        normalize_category("food\x07")
    with pytest.raises(ValueError):
        parse_datetime("20260310", "UTC")


def test_month_handles_year_boundary():
    assert parse_month("2026-12") == (
        date(2026, 12, 1),
        date(2027, 1, 1),
    )
    with pytest.raises(ValueError):
        parse_month("2026-13")


def test_password_hash_is_salted_and_verified():
    first = hash_password("correct horse battery staple")
    second = hash_password("correct horse battery staple")
    assert first != second
    assert verify_password("correct horse battery staple", first)
    assert not verify_password("wrong password", first)
    assert not verify_password("password", "malformed")
    assert not verify_password("password", "scrypt$16384$8$1$" + "A" * 256)


def test_export_escapes_spreadsheet_formulas():
    content = export_expenses(
        [{
            "id": 1,
            "amount": Decimal("12.34"),
            "currency": "USD ",
            "category": "food",
            "merchant": "=HYPERLINK(\"bad\")",
            "note": "@SUM(1,2)",
            "spent_at": parse_datetime("2026-03-10T10:00:00Z", "UTC"),
        }],
        "csv",
        "UTC",
    )
    assert "'=HYPERLINK" in content
    assert "'@SUM" in content


def test_remote_database_urls_require_verified_tls(monkeypatch):
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    captured = {}
    monkeypatch.setattr(psycopg, "connect", lambda dsn, **kwargs: captured.update(dsn=dsn, kwargs=kwargs))

    connect("postgresql://tracker@example.com/expenses")
    assert conninfo_to_dict(captured["dsn"])["sslmode"] == "verify-full"

    with pytest.raises(ValueError, match="verify-full"):
        connect("postgresql://tracker@example.com/expenses?sslmode=disable")
    with pytest.raises(ValueError, match="verify-full"):
        connect("host=localhost hostaddr=203.0.113.1 dbname=expenses sslmode=disable")

    connect("postgresql://tracker@127.0.0.1/expenses?sslmode=disable")
    assert conninfo_to_dict(captured["dsn"])["sslmode"] == "disable"


def test_packaged_migration_matches_source_migration():
    root = Path(__file__).parents[1]
    source = (root / "migrations" / "001_init.sql").read_text(encoding="utf-8")
    packaged = (root / "src" / "cli_expensetracker" / "migrations" / "001_init.sql").read_text(encoding="utf-8")
    assert packaged.splitlines() == source.splitlines()
