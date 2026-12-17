import re
from datetime import date, datetime, time, timezone
from decimal import Decimal, InvalidOperation
from unicodedata import category as unicode_category
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_CURRENCY = re.compile(r"^[A-Z]{3}$")
_USERNAME = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,31}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}")


def parse_amount(value: str, *, allow_zero: bool = False) -> Decimal:
    try:
        amount = Decimal(value)
    except (InvalidOperation, ValueError):
        raise ValueError("Amount must be a valid decimal number.") from None
    if not amount.is_finite() or amount < 0 or (amount == 0 and not allow_zero):
        raise ValueError("Amount must be greater than zero." if not allow_zero else "Amount cannot be negative.")
    if amount.as_tuple().exponent < -2:
        raise ValueError("Amount must have at most 2 decimal places.")
    if amount == 0:
        return Decimal("0.00")
    if amount >= Decimal("10000000000"):
        raise ValueError("Amount must be less than 10,000,000,000.00.")
    return amount.quantize(Decimal("0.01"))


def normalize_currency(value: str) -> str:
    currency = value.strip().upper()
    if not _CURRENCY.fullmatch(currency):
        raise ValueError("Currency must be a three-letter ISO-style code, such as USD.")
    return currency


def normalize_category(value: str) -> str:
    category = value.strip().lower()
    if not category or len(category) > 64 or any(unicode_category(char) == "Cc" for char in category):
        raise ValueError("Category must contain 1 to 64 printable characters.")
    return category


def normalize_username(value: str) -> str:
    username = value.strip().lower()
    if not _USERNAME.fullmatch(username):
        raise ValueError("Username must be 3-32 characters: letters, numbers, '.', '_' or '-'.")
    return username


def validate_password(value: str) -> str:
    if len(value) < 12:
        raise ValueError("Password must contain at least 12 characters.")
    if len(value) > 1024 or "\x00" in value:
        raise ValueError("Password must be at most 1024 characters and contain no NUL bytes.")
    return value


def parse_datetime(value: str, timezone_name: str) -> datetime:
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"Unknown timezone: {timezone_name}") from None
    if _DATE.fullmatch(value):
        try:
            parsed = datetime.combine(date.fromisoformat(value), time.min)
        except ValueError:
            raise ValueError("Date must be YYYY-MM-DD or an ISO-8601 datetime.") from None
    else:
        if not _DATETIME.match(value):
            raise ValueError("Date must be YYYY-MM-DD or an ISO-8601 datetime.")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("Date must be YYYY-MM-DD or an ISO-8601 datetime.") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=zone)
    return parsed.astimezone(timezone.utc)


def parse_month(value: str) -> tuple[date, date]:
    try:
        start = date.fromisoformat(f"{value}-01")
    except ValueError:
        raise ValueError("Month must use YYYY-MM format.") from None
    if start.strftime("%Y-%m") != value:
        raise ValueError("Month must use YYYY-MM format.")
    end = date(start.year + (start.month == 12), 1 if start.month == 12 else start.month + 1, 1)
    return start, end