from contextlib import contextmanager
from datetime import date, datetime, time, timezone
from typing import Annotated
from unicodedata import category as unicode_category
from zoneinfo import ZoneInfo

import keyring
import psycopg
import typer
from keyring.errors import KeyringError
from pydantic import ValidationError
from rich.console import Console

from cli_expensetracker import auth, db, formatters
from cli_expensetracker.config import Settings, get_settings
from cli_expensetracker.models import (
    normalize_category,
    normalize_currency,
    normalize_username,
    parse_amount,
    parse_datetime,
    parse_month,
    validate_password,
)

app = typer.Typer(
    name="expense",
    help="Secure, multi-user command-line expense tracker.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
budget_app = typer.Typer(help="Manage category budgets.", no_args_is_help=True)
user_app = typer.Typer(help="Manage accounts (administrator only).", no_args_is_help=True)
app.add_typer(budget_app, name="budget")
app.add_typer(user_app, name="user")
_console = Console()


def _fail(message: str, code: int = 1) -> None:
    typer.echo(message, err=True)
    raise typer.Exit(code)


def _settings() -> Settings:
    try:
        return get_settings()
    except ValidationError as error:
        fields = sorted({str(item["loc"][0]) for item in error.errors() if item["loc"]})
        _fail(f"Configuration error for {', '.join(fields)}; check your .env settings.", 2)


@contextmanager
def _connection():
    settings = _settings()
    try:
        conn = db.connect(settings.database_url)
    except ValueError as error:
        _fail(f"Configuration error: {error}", 2)
    except psycopg.Error as error:
        sqlstate = getattr(error, "sqlstate", None)
        suffix = f" (SQLSTATE {sqlstate})" if sqlstate else ""
        _fail(f"Database operation failed{suffix}. Check DATABASE_URL, PostgreSQL, and database logs.", 2)
    try:
        with conn:
            yield conn, settings
    except psycopg.Error as error:
        sqlstate = getattr(error, "sqlstate", None)
        suffix = f" (SQLSTATE {sqlstate})" if sqlstate else ""
        _fail(f"Database operation failed{suffix}. Check DATABASE_URL, PostgreSQL, and database logs.", 2)


def _keyring_ready() -> None:
    try:
        if keyring.get_keyring().priority <= 0:
            _fail("No secure OS credential store is available; configure a supported keyring backend.", 2)
    except KeyringError:
        _fail("Could not access the OS credential store.", 2)


def _current_user(conn: psycopg.Connection, settings: Settings) -> dict:
    _keyring_ready()
    try:
        session = auth.load_session(settings.database_url)
    except KeyringError:
        _fail("Could not access the OS credential store.", 2)
    if not session:
        _fail("You are not logged in. Run 'expense login' first.")
    username, token = session
    user = db.resolve_session(conn, username, token)
    if not user:
        _fail("Your session is invalid or expired. Run 'expense login' again.")
    return user


def _record_field(value: str | None, name: str, max_length: int) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if len(value) > max_length or any(unicode_category(char) == "Cc" for char in value):
        _fail(f"{name} must be at most {max_length} characters.")
    return value


def _input_date(value: str | None, settings: Settings, *, end: bool = False) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        _fail("Date filters must use YYYY-MM-DD format.")
    if parsed.isoformat() != value:
        _fail("Date filters must use YYYY-MM-DD format.")
    if end:
        if parsed == date.max:
            _fail("The inclusive end date must be before 9999-12-31.")
        parsed = date.fromordinal(parsed.toordinal() + 1)
    return parse_datetime(parsed.isoformat(), settings.timezone)


def _validated_filters(
    category: str | None,
    merchant: str | None,
    from_date: str | None,
    to_date: str | None,
    settings: Settings,
) -> tuple[str | None, str | None, datetime | None, datetime | None]:
    try:
        category = normalize_category(category) if category is not None else None
    except ValueError as error:
        _fail(str(error))
    merchant = _record_field(merchant, "Merchant filter", 128)
    from_at = _input_date(from_date, settings)
    to_at = _input_date(to_date, settings, end=True)
    if from_at and to_at and from_at >= to_at:
        _fail("'--from' must be on or before '--to'.")
    return category, merchant, from_at, to_at


def _month_bounds(month: str, settings: Settings) -> tuple[datetime, datetime]:
    try:
        start, end = parse_month(month)
        zone = ZoneInfo(settings.timezone)
    except (ValueError, KeyError) as error:
        _fail(str(error))
    return (
        datetime.combine(start, time.min, tzinfo=zone).astimezone(timezone.utc),
        datetime.combine(end, time.min, tzinfo=zone).astimezone(timezone.utc),
    )


def _positive_id(value: int) -> int:
    if value < 1:
        _fail("ID must be a positive integer.")
    return value


@app.command()
def init(
    no_seed: Annotated[
        bool, typer.Option("--no-seed", help="Skip adding default categories to existing users.")
    ] = False,
) -> None:
    """Apply pending database migrations."""
    with _connection() as (conn, _):
        db.run_migrations(conn, seed=not no_seed)
    _console.print("Database schema is up to date.")


@app.command()
def register(
    username: Annotated[str, typer.Argument(help="New account username.")],
) -> None:
    """Create an account; the first account becomes administrator."""
    try:
        username = normalize_username(username)
        password = validate_password(typer.prompt("Password", hide_input=True, confirmation_prompt=True))
    except ValueError as error:
        _fail(str(error))
    _keyring_ready()
    with _connection() as (conn, settings):
        try:
            with conn.transaction():
                user = db.register_user(conn, username, auth.hash_password(password))
                token, expires_at = auth.issue_session()
                db.create_session(conn, user["id"], token, expires_at)
        except psycopg.errors.UniqueViolation:
            _fail("That username is already registered.")
    try:
        auth.save_session(settings.database_url, username, token)
    except KeyringError:
        _fail("Account created, but the secure OS credential store could not save the session. Run 'expense login'.", 2)
    _console.print(f"Account created as [bold]{user['role']}[/bold]; you are now logged in.")


@app.command()
def login(
    username: Annotated[str | None, typer.Option("--username", "-u", help="Account username.")] = None,
) -> None:
    """Authenticate and store a time-limited session in the OS credential store."""
    try:
        username = normalize_username(username or typer.prompt("Username"))
        password = typer.prompt("Password", hide_input=True)
    except ValueError as error:
        _fail(str(error))
    _keyring_ready()
    with _connection() as (conn, settings):
        if len(password) > 1024:
            _fail("Invalid username or password.")
        user = db.authenticate_user(conn, username, password)
        if not user:
            _fail("Invalid username or password.")
        token, expires_at = auth.issue_session()
        db.create_session(conn, user["id"], token, expires_at)
    try:
        auth.save_session(settings.database_url, username, token)
    except KeyringError:
        _fail("Could not save the session in the OS credential store.", 2)
    _console.print(f"Logged in as {username}. Session expires in {auth.SESSION_DAYS} days.")


@app.command()
def logout() -> None:
    """Revoke the current session and remove its local credential."""
    with _connection() as (conn, settings):
        try:
            session = auth.load_session(settings.database_url)
        except KeyringError:
            _fail("Could not access the OS credential store.", 2)
        if not session:
            _console.print("No active session.")
            return
        username, token = session
        db.revoke_session(conn, username, token)
    try:
        auth.clear_session(settings.database_url, username)
    except KeyringError:
        _fail("Session revoked, but the local credential could not be removed.", 2)
    _console.print("Logged out.")


@app.command()
def add(
    amount: Annotated[str, typer.Argument(help="Positive amount with at most 2 decimal places.")],
    category: Annotated[str | None, typer.Option("--category", "-c")] = None,
    create_category: Annotated[bool, typer.Option("--create-category")] = False,
    merchant: Annotated[str | None, typer.Option("--merchant", "-m")] = None,
    note: Annotated[str | None, typer.Option("--note", "-n")] = None,
    date_value: Annotated[str | None, typer.Option("--date", "-d")] = None,
    currency: Annotated[str | None, typer.Option("--currency")] = None,
) -> None:
    """Record an expense."""
    settings = _settings()
    try:
        amount_value = parse_amount(amount)
        category_value = normalize_category(category) if category is not None else None
        if create_category and category_value is None:
            _fail("--create-category requires --category.")
        currency_value = normalize_currency(currency or settings.default_currency)
        spent_at = parse_datetime(date_value, settings.timezone) if date_value else datetime.now(timezone.utc)
    except ValueError as error:
        _fail(str(error))
    merchant_value = _record_field(merchant, "Merchant", 128)
    note_value = _record_field(note, "Note", 1000)
    with _connection() as (conn, _):
        user = _current_user(conn, settings)
        try:
            expense = db.add_expense(
                conn, user["id"], amount_value, currency_value, category_value, create_category,
                merchant_value, note_value, spent_at,
            )
        except ValueError as error:
            _fail(str(error))
    _console.print(f"Added expense #{expense['id']}: {currency_value} {expense['amount']:.2f}")


@app.command("list")
def list_expenses(
    category: Annotated[str | None, typer.Option("--category", "-c")] = None,
    from_date: Annotated[str | None, typer.Option("--from")] = None,
    to_date: Annotated[str | None, typer.Option("--to")] = None,
    merchant: Annotated[str | None, typer.Option("--merchant", "-m")] = None,
    limit: Annotated[int, typer.Option("--limit", min=1, max=500)] = 25,
    offset: Annotated[int, typer.Option("--offset", min=0)] = 0,
) -> None:
    """List expenses with optional filters and pagination."""
    with _connection() as (conn, settings):
        category, merchant, from_at, to_at = _validated_filters(
            category, merchant, from_date, to_date, settings
        )
        user = _current_user(conn, settings)
        rows = db.list_expenses(conn, user["id"], category, from_at, to_at, merchant, limit, offset)
    formatters.render_expenses(rows, settings.timezone)


@app.command()
def summary(
    month: Annotated[str | None, typer.Option("--month", help="Month in YYYY-MM format.")] = None,
    group_by: Annotated[str, typer.Option("--group-by", help="category, day, or merchant.")] = "category",
) -> None:
    """Show spending totals and category budget utilization."""
    settings = _settings()
    if group_by not in ("category", "day", "merchant"):
        _fail("--group-by must be category, day, or merchant.")
    target_month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    start, end = _month_bounds(target_month, settings)
    with _connection() as (conn, _):
        user = _current_user(conn, settings)
        if group_by == "category":
            rows = db.category_summary(conn, user["id"], start, end, settings.default_currency)
        else:
            rows = db.grouped_summary(conn, user["id"], start, end, group_by, settings.timezone)
            total = db.get_month_total(conn, user["id"], start, end)
    if group_by == "category":
        formatters.render_category_summary(rows)
    else:
        formatters.render_grouped_summary(rows, total)


@app.command()
def edit(
    expense_id: Annotated[int, typer.Argument(help="Expense ID.")],
    amount: Annotated[str | None, typer.Option("--amount")] = None,
    category: Annotated[str | None, typer.Option("--category", "-c")] = None,
    create_category: Annotated[bool, typer.Option("--create-category")] = False,
    merchant: Annotated[str | None, typer.Option("--merchant", "-m")] = None,
    note: Annotated[str | None, typer.Option("--note", "-n")] = None,
    date_value: Annotated[str | None, typer.Option("--date", "-d")] = None,
    currency: Annotated[str | None, typer.Option("--currency")] = None,
) -> None:
    """Update selected fields on an expense."""
    _positive_id(expense_id)
    changes: dict = {}
    settings = _settings()
    try:
        if amount is not None:
            changes["amount"] = parse_amount(amount)
        if category is not None:
            changes["category"] = normalize_category(category)
            changes["create_category"] = create_category
        elif create_category:
            _fail("--create-category requires --category.")
        if currency is not None:
            changes["currency"] = normalize_currency(currency)
        if date_value is not None:
            changes["spent_at"] = parse_datetime(date_value, settings.timezone)
    except ValueError as error:
        _fail(str(error))
    if merchant is not None:
        changes["merchant"] = _record_field(merchant, "Merchant", 128)
    if note is not None:
        changes["note"] = _record_field(note, "Note", 1000)
    if not changes:
        _fail("Provide at least one field to update.")
    with _connection() as (conn, _):
        user = _current_user(conn, settings)
        try:
            updated = db.update_expense(conn, user["id"], expense_id, changes)
        except ValueError as error:
            _fail(str(error))
    if not updated:
        _fail(f"Expense #{expense_id} was not found.")
    _console.print(f"Updated expense #{expense_id}.")


@app.command()
def delete(
    expense_id: Annotated[int, typer.Argument(help="Expense ID.")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation.")] = False,
) -> None:
    """Delete an expense."""
    _positive_id(expense_id)
    if not yes and not typer.confirm(f"Delete expense #{expense_id}?"):
        _console.print("Deletion cancelled.")
        return
    with _connection() as (conn, settings):
        user = _current_user(conn, settings)
        deleted = db.delete_expense(conn, user["id"], expense_id)
    if not deleted:
        _fail(f"Expense #{expense_id} was not found.")
    _console.print(f"Deleted expense #{expense_id}.")


@app.command()
def export(
    output_format: Annotated[str, typer.Option("--format", "-f")] = "csv",
    output: Annotated[str | None, typer.Option("--output", "-o")] = None,
    category: Annotated[str | None, typer.Option("--category", "-c")] = None,
    from_date: Annotated[str | None, typer.Option("--from")] = None,
    to_date: Annotated[str | None, typer.Option("--to")] = None,
    merchant: Annotated[str | None, typer.Option("--merchant", "-m")] = None,
) -> None:
    """Export filtered expenses as CSV or JSON."""
    if output_format not in ("csv", "json"):
        _fail("--format must be csv or json.")
    with _connection() as (conn, settings):
        category, merchant, from_at, to_at = _validated_filters(
            category, merchant, from_date, to_date, settings
        )
        user = _current_user(conn, settings)
        rows = db.list_expenses(
            conn, user["id"], category, from_at, to_at, merchant, limit=None
        )
    try:
        content = formatters.export_expenses(rows, output_format, settings.timezone)
        formatters.write_export(content, output)
    except OSError as error:
        _fail(f"Could not write export: {error}")


@budget_app.command("set")
def set_budget(
    category: Annotated[str, typer.Argument(help="Existing category name.")],
    amount: Annotated[str | None, typer.Argument()] = None,
    clear: Annotated[bool, typer.Option("--clear")] = False,
) -> None:
    """Set or clear a category's monthly spending limit."""
    try:
        category_value = normalize_category(category)
        if clear and amount is not None:
            _fail("Do not provide an amount when using --clear.")
        if not clear and amount is None:
            _fail("Provide a limit amount or use --clear.")
        amount_value = None if clear else parse_amount(amount, allow_zero=True)
    except ValueError as error:
        _fail(str(error))
    with _connection() as (conn, settings):
        user = _current_user(conn, settings)
        updated = db.set_budget(conn, user["id"], category_value, amount_value)
    if not updated:
        _fail(f"Category '{category_value}' does not exist.")
    _console.print(f"Budget {'cleared' if clear else 'set'} for {category_value}.")


@user_app.command("list")
def list_users() -> None:
    """List accounts (administrator only)."""
    with _connection() as (conn, settings):
        user = _current_user(conn, settings)
        if user["role"] != "admin":
            _fail("Administrator permission is required.")
        users = db.list_users(conn, user["id"])
    formatters.render_users(users, settings.timezone)


@user_app.command("disable")
def disable_user(
    username: Annotated[str, typer.Argument(help="Username to disable.")],
) -> None:
    """Disable a non-administrator account and revoke its sessions."""
    try:
        username = normalize_username(username)
    except ValueError as error:
        _fail(str(error))
    with _connection() as (conn, settings):
        user = _current_user(conn, settings)
        if user["role"] != "admin":
            _fail("Administrator permission is required.")
        try:
            disabled = db.disable_user(conn, user["id"], username)
        except ValueError as error:
            _fail(str(error))
    if not disabled:
        _fail(f"Account '{username}' was not found.")
    _console.print(f"Disabled account {username}.")


def main() -> None:
    app()
