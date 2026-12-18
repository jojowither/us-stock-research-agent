"""Repository conventions a reviewer would otherwise have to remember."""

import ast
from pathlib import Path

import pytest
from fastmcp import Client

from stock_agent import db
from stock_agent.mcp_server import mcp

REPOSITORY = Path(__file__).parent.parent
SOURCE = REPOSITORY / "src" / "stock_agent"
PUBLIC_TABLES = "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
NUMBER_WORDS = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]


def test_every_decimal_rounding_names_its_rounding_mode():
    """Decimal.quantize rounds half-even unless told otherwise, which is not how people round:
    +0.125% would read +0.12%."""
    unnamed = [
        f"{path.relative_to(REPOSITORY)}:{node.lineno}"
        for path in sorted(SOURCE.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "quantize"
        and not any(keyword.arg == "rounding" for keyword in node.keywords)
    ]

    assert unnamed == []


def test_the_table_list_names_every_table_the_schema_creates(empty_database):
    with db.connect(empty_database) as conn:
        db.apply_schema(conn)
        created = conn.execute(PUBLIC_TABLES).fetchall()

    assert sorted(db.TABLES) == sorted(name for (name,) in created)


def test_dropping_the_table_list_leaves_no_table(empty_database):
    with db.connect(empty_database) as conn:
        db.apply_schema(conn)
        conn.execute(db.drop_tables_sql())
        left = conn.execute(PUBLIC_TABLES).fetchall()

    assert left == []


@pytest.mark.anyio
async def test_the_readme_describes_every_mcp_tool():
    async with Client(mcp) as client:
        names = [tool.name for tool in await client.list_tools()]
    readme = (REPOSITORY / "README.md").read_text()

    assert [name for name in names if f"`{name}(" not in readme] == []
    assert f"exposes {NUMBER_WORDS[len(names)]} tools" in readme
