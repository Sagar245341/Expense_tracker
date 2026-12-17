import csv
import json
import sys
from datetime import datetime
from decimal import Decimal
from io import StringIO
from pathlib import Path
from zoneinfo import ZoneInfo

from rich import box
from rich.console import Console
from rich.markup import escape
from rich.table import Table


def _display_time(value: datetime, timezone_name: str) -> str:
    return value.astimezone(ZoneInfo(timezone_name)).strftime("%Y-%m-%d %H:%M")


def render_expenses(rows: list[dict], timezone_name: str, console: Console | None = None) -> None:
    output = console or Console()
    table = Table(title="Expenses", box=box.SIMPLE)
    for column in ("ID", "Date", "Amount", "Category", "Merchant", "Note"):
        table.add_column(column)
    for row in rows:
        table.add_row(
            str(row["id"]),
            _display_time(row["spent_at"], timezone_name),
            f'{row["currency"].strip()} {row["amount"]:.2f}',
            escape(row["category"] or "uncategorized"),
            escape(row["merchant"] or ""),
            escape(row["note"] or ""),
        )
    output.print(table)
    output.print(f"{len(rows)} expense(s)")


def render_category_summary(rows: list[dict], console: Console | None = None) -> None:
    output = console or Console()
    table = Table(title="Monthly spending by category", box=box.SIMPLE)
    for column in ("Category", "Count", "Spent", "Budget", "Remaining", "Used"):
        table.add_column(column, justify="right" if column != "Category" else "left")
    totals: dict[str, Decimal] = {}
    for row in rows:
        spent = row["total"]
        currency = row["currency"].strip()
        totals[currency] = totals.get(currency, Decimal("0.00")) + spent
        limit = row["monthly_limit"]
        if limit is None:
            budget, remaining, used = "-", "-", "-"
        else:
            delta = limit - spent
            budget = f"{limit:.2f}"
            remaining = f"{delta:.2f}"
            used = "0.0%" if limit == 0 and spent == 0 else (
                "over budget" if limit == 0 else f"{(spent / limit * 100):.1f}%"
            )
        style = "red" if limit is not None and spent > limit else "green"
        table.add_row(
            escape(row["label"]),
            str(row["count"]),
            f"[{style}]{currency} {spent:.2f}[/{style}]",
            f"{currency} {budget}" if budget != "-" else budget,
            f"{currency} {remaining}" if remaining != "-" else remaining,
            used,
        )
    output.print(table)
    output.print("Totals: " + ", ".join(f"{currency} {total:.2f}" for currency, total in sorted(totals.items())))


def render_grouped_summary(rows: list[dict], totals: list[dict], console: Console | None = None) -> None:
    output = console or Console()
    table = Table(title="Monthly spending", box=box.SIMPLE)
    table.add_column("Group")
    table.add_column("Count", justify="right")
    table.add_column("Spent", justify="right")
    table.add_column("Currency")
    for row in rows:
        table.add_row(
            escape(str(row["label"])),
            str(row["count"]),
            f'{row["total"]:.2f}',
            row["currency"].strip(),
        )
    output.print(table)
    output.print(
        "Totals: "
        + (", ".join(f'{row["currency"].strip()} {row["total"]:.2f}' for row in totals) or "0.00")
    )


def render_users(rows: list[dict], timezone_name: str, console: Console | None = None) -> None:
    output = console or Console()
    table = Table(title="Accounts", box=box.SIMPLE)
    for column in ("ID", "Username", "Role", "Created", "Status"):
        table.add_column(column)
    for row in rows:
        table.add_row(
            str(row["id"]),
            escape(row["username"]),
            row["role"],
            _display_time(row["created_at"], timezone_name),
            "disabled" if row["disabled_at"] else "active",
        )
    output.print(table)


def export_expenses(rows: list[dict], output_format: str, timezone_name: str) -> str:
    fields = ("id", "amount", "currency", "category", "merchant", "note", "spent_at")
    serialized = []
    for row in rows:
        item = {}
        for field in fields:
            value = row[field]
            if isinstance(value, Decimal):
                item[field] = f"{value:.2f}"
            elif isinstance(value, datetime):
                item[field] = value.astimezone(ZoneInfo(timezone_name)).isoformat()
            else:
                item[field] = value.strip() if field == "currency" and value else value
        serialized.append(item)
    if output_format == "json":
        return json.dumps(serialized, ensure_ascii=False, indent=2) + "\n"
    for row in serialized:
        for field in ("category", "merchant", "note"):
            value = row[field]
            if isinstance(value, str) and value.lstrip(" \t\r\n")[:1] in ("=", "+", "-", "@", "\t", "\r", "\n"):
                row[field] = "'" + value
    buffer = StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(serialized)
    return buffer.getvalue()


def write_export(content: str, path: str | None) -> None:
    if path:
        Path(path).write_text(content, encoding="utf-8", newline="")
    else:
        sys.stdout.write(content)