import json
import os
import re

from typer.testing import CliRunner

from cli_expensetracker.cli import app
from cli_expensetracker.config import get_settings


def test_help_exposes_expense_commands():
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in ("register", "login", "add", "list", "summary", "budget", "export", "user"):
        assert command in result.output


def test_nested_budget_help():
    result = CliRunner().invoke(app, ["budget", "set", "--help"], color=True)
    assert result.exit_code == 0
    help_output = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    assert "--clear" in help_output


def test_full_cli_workflow(test_database, monkeypatch):
    schema = test_database.execute("SELECT current_schema() AS name").fetchone()["name"]
    monkeypatch.setenv("PGOPTIONS", f"-c search_path={schema}")
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    get_settings.cache_clear()

    credentials = {}

    class TestKeyring:
        priority = 1

    monkeypatch.setattr("keyring.get_keyring", lambda: TestKeyring())
    monkeypatch.setattr("keyring.set_password", lambda service, username, value: credentials.__setitem__(
        (service, username), value
    ))
    monkeypatch.setattr("keyring.get_password", lambda service, username: credentials.get((service, username)))
    monkeypatch.setattr("keyring.delete_password", lambda service, username: credentials.pop((service, username), None))

    runner = CliRunner()
    result = runner.invoke(app, ["init"])
    assert result.exit_code == 0, result.output

    result = runner.invoke(
        app,
        ["register", "alice"],
        input="correct horse battery staple\ncorrect horse battery staple\n",
    )
    assert result.exit_code == 0, result.output
    assert "admin" in result.output

    result = runner.invoke(app, ["add", "12.34", "--category", "food", "--date", "2026-03-10"])
    assert result.exit_code == 0, result.output
    assert "Added expense #1" in result.output

    result = runner.invoke(app, ["budget", "set", "food", "20.00"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(app, ["summary", "--month", "2026-03"])
    assert result.exit_code == 0, result.output
    assert "USD 12.34" in result.output
    result = runner.invoke(app, ["summary", "--month", "2026-03", "--group-by", "day"])
    assert result.exit_code == 0, result.output
    assert "2026-03-10" in result.output
    result = runner.invoke(app, ["budget", "set", "food", "--clear"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(app, ["budget", "set", "food", "20.00"])
    assert result.exit_code == 0, result.output

    result = runner.invoke(app, ["export", "--format", "json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)[0]["amount"] == "12.34"

    result = runner.invoke(app, ["edit", "1", "--amount", "13.00"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(app, ["delete", "1", "--yes"])
    assert result.exit_code == 0, result.output

    result = runner.invoke(
        app,
        ["register", "bob"],
        input="another secure password\nanother secure password\n",
    )
    assert result.exit_code == 0, result.output
    result = runner.invoke(app, ["user", "list"])
    assert result.exit_code == 1
    result = runner.invoke(app, ["list"])
    assert result.exit_code == 0, result.output
    assert "0 expense(s)" in result.output

    result = runner.invoke(app, ["login", "--username", "alice"], input="correct horse battery staple\n")
    assert result.exit_code == 0, result.output
    result = runner.invoke(app, ["user", "list"])
    assert result.exit_code == 0, result.output
    assert "bob" in result.output
    result = runner.invoke(app, ["user", "disable", "bob"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(app, ["login", "--username", "bob"], input="another secure password\n")
    assert result.exit_code == 1

    result = runner.invoke(app, ["logout"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(app, ["list"])
    assert result.exit_code == 1
    get_settings.cache_clear()