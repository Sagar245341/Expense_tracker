# Expense Tracker CLI

A Python 3.11+ command-line application for recording and reporting expenses in PostgreSQL 15+. It supports separate accounts, per-account data isolation, monthly category budgets, and CSV/JSON exports.

## Requirements

- Python 3.11 or newer
- PostgreSQL 15 or newer
- [`uv`](https://docs.astral.sh/uv/) for dependency management and packaging
- An OS credential store supported by Python `keyring` (Windows Credential Manager, macOS Keychain, or a Linux Secret Service)

## Install and configure

Create a dedicated database and login rather than using a PostgreSQL superuser:

```sql
CREATE ROLE expense_app LOGIN;
```

Set a password for `expense_app` using PostgreSQL's `\password expense_app` command, then create the database:

```text
createdb -O expense_app expense_tracker
```

From the project directory:

```text
uv sync --group dev
```

Copy `.env.example` to `.env` and set `DATABASE_URL` to your PostgreSQL connection string. Configure `DEFAULT_CURRENCY` (default `USD`) and `TZ` (default `UTC`, using an IANA timezone such as `America/New_York`) as needed. Keep `.env` private; it is ignored by Git.

Initialize the schema and create an account:

```text
uv run expense init
uv run expense register alice
```

The first account is the administrator; later registrations receive the regular-user role. Passwords are entered through a hidden prompt, never accepted as command-line arguments. A successful registration also logs in.

## Commands

```text
expense --help
expense add 14.50 --category food --merchant "Corner Cafe" --note lunch
expense add 8.00 --category hobbies --create-category --date 2026-03-10
expense list --from 2026-03-01 --to 2026-03-31 --limit 50
expense edit 1 --amount 16.25 --note "team lunch"
expense delete 1                 # asks for confirmation
expense delete 1 --yes
expense budget set food 450.00
expense budget set food --clear
expense summary --month 2026-03
expense summary --month 2026-03 --group-by day
expense summary --month 2026-03 --group-by merchant
expense export --format csv --output expenses.csv
expense export --format json --category food
expense user list                # administrator only
expense user disable bob          # administrator only
expense logout
```

Amounts use decimal arithmetic and support at most two fractional digits. Currency codes are normalized to uppercase three-letter codes. Date filters are inclusive in the configured timezone; summary months and output timestamps also use that timezone. Summaries do not convert currencies: totals are kept separate by currency, and budgets are compared only against `DEFAULT_CURRENCY` expenses. CSV fields that could be interpreted as spreadsheet formulas are escaped.

## Authentication and authorization

- Passwords are stored as salted, memory-hard `scrypt` hashes; plaintext passwords are not stored.
- Login sessions use random bearer tokens with a 30-day expiry. Only the OS credential store retains the token; the database stores its SHA-256 digest.
- Failed logins trigger a 15-minute account lock after five attempts. Administrators may disable non-administrator accounts, which revokes their sessions.
- Expense, category, and budget queries are scoped to the authenticated account. PostgreSQL row-level security and ownership constraints provide an additional guard against accidental cross-account queries.
- Remote PostgreSQL connections require `sslmode=verify-full` and a trusted server certificate; configure `sslrootcert` in `DATABASE_URL` or libpq settings when your CA is not in the system trust store. Local sockets and loopback hosts are allowed for development.
- Account registration is open: the first account becomes administrator, and subsequent accounts are regular users. Protect the database and restrict who can connect to it; this application is designed for a trusted PostgreSQL service, not as a defense against a database superuser or someone with the application's database credentials.

## Development and verification

```text
uv run --group dev pytest
uv build
```

Database integration tests are opt-in. Set `TEST_DATABASE_URL` to a disposable PostgreSQL 15+ database using a non-superuser role without `BYPASSRLS` that can create and drop schemas, then run `uv run --group dev pytest`. The tests use a unique temporary schema and remove only that schema.