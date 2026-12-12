import base64
import json
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CallToolResult, TextContent

from toshl_mcp.client import ToshlClient
from toshl_mcp.config import Settings

_READ_TOOLS = {
    "get_accounts",
    "get_budgets",
    "get_categories",
    "get_entries",
    "get_summary",
    "get_tag_usage",
    "get_tags",
}
_TOKEN = "synthetic-token"
_MARKER = "toshl_mcp_create_operation"
_ARGUMENTS = {
    "kind": "expense",
    "amount": 12.5,
    "date": "2026-12-10",
    "currency": "EUR",
    "account_id": "42",
    "category_id": "43",
    "tag_ids": ["44"],
    "description": "Groceries",
}
_RUN_WITH_LOCAL_API = """
from dataclasses import replace
from sys import argv

from toshl_mcp import server
from toshl_mcp.config import get_settings

server.get_settings = lambda: replace(get_settings(), base_url=argv[1])
server.main()
"""


@dataclass
class FakeToshl:
    url: str = ""
    mode: str = "normal"
    calls: list[tuple[str, str, dict[str, list[str]]]] = field(default_factory=list)
    posts: list[dict[str, Any]] = field(default_factory=list)
    entries: list[dict[str, Any]] = field(default_factory=list)


@pytest.fixture
def toshl_api() -> Iterator[FakeToshl]:
    tos = FakeToshl()
    authorization = "Basic " + base64.b64encode(f"{_TOKEN}:".encode()).decode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def reply_json(self, status: int, data: Any) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            params = parse_qs(url.query)
            tos.calls.append(("GET", url.path, params))
            if self.headers.get("Authorization") != authorization:
                self.reply_json(401, {})
                return

            if url.path == "/entries":
                if tos.mode == "lost_response_verified" and params.get("page") == ["0"]:
                    self.send_response(200)
                    self.send_header(
                        "Link",
                        "</entries?from=2026-12-10&to=2026-12-10"
                        '&accounts=42&type=expense&page=1>; rel="next"',
                    )
                    self.end_headers()
                    self.wfile.write(b"[]")
                    return
                self.reply_json(200, tos.entries)
                return

            data = {
                "/accounts": [
                    {
                        "id": "42",
                        "name": "Wallet",
                        "currency": {"code": "EUR"},
                        "balance": 100,
                    },
                    {
                        "id": "48",
                        "name": "Old wallet",
                        "currency": {"code": "EUR"},
                        "balance": 0,
                        "status": "archived",
                    },
                ],
                "/categories": [
                    {"id": "1", "name": "Unsorted", "type": "system"},
                    {"id": "43", "name": "Food", "type": "expense"},
                    {"id": "45", "name": "Salary", "type": "income"},
                    {"id": "49", "name": "Old", "type": "expense", "deleted": True},
                ],
                "/tags": [
                    {"id": "44", "name": "Household", "type": "expense"},
                    {"id": "46", "name": "Work", "type": "income"},
                    {"id": "50", "name": "Old", "type": "expense", "deleted": True},
                ],
                "/currencies": {"USD": {"name": "US Dollar", "precision": 2}},
            }
            if url.path not in data:
                self.reply_json(404, {})
                return
            self.reply_json(200, data[url.path])

        def do_POST(self) -> None:
            tos.calls.append(("POST", self.path, {}))
            if self.headers.get("Authorization") != authorization:
                self.reply_json(401, {})
                return
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            tos.posts.append(payload)
            if tos.mode == "forbidden":
                self.reply_json(403, {"description": f"provider echoed {_TOKEN}"})
                return

            entry_id = str(len(tos.posts) + 100)
            if tos.mode == "lost_response_unverified":
                tos.entries.append(
                    {**payload, "id": entry_id, "extra": {_MARKER: "another-create"}}
                )
            else:
                tos.entries.append({**payload, "id": entry_id})
            if tos.mode.startswith("lost_response"):
                self.close_connection = True
                return
            if tos.mode == "server_error":
                self.reply_json(500, {"description": "Error after accepting request"})
                return

            self.send_response(201)
            self.send_header("Location", f"https://api.toshl.com/entries/{entry_id}")
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as http_server:
        tos.url = f"http://127.0.0.1:{http_server.server_port}"
        thread = Thread(target=http_server.serve_forever)
        thread.start()
        try:
            yield tos
        finally:
            http_server.shutdown()
            thread.join()


@asynccontextmanager
async def stdio_session(
    toshl_api: FakeToshl, *, enable_writes: bool = False
) -> AsyncIterator[ClientSession]:
    env = {"TOSHL_TOKEN": _TOKEN}
    if enable_writes:
        env["TOSHL_ENABLE_WRITES"] = "true"
    params = StdioServerParameters(
        command=sys.executable,
        args=["-c", _RUN_WITH_LOCAL_API, toshl_api.url],
        env=env,
    )
    async with (
        stdio_client(params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
    ):
        await session.initialize()
        yield session


def _result_text(result: CallToolResult) -> str:
    return "\n".join(
        content.text for content in result.content if isinstance(content, TextContent)
    )


async def test_default_stdio_is_read_only(toshl_api: FakeToshl) -> None:
    async with stdio_session(toshl_api) as session:
        assert {tool.name for tool in (await session.list_tools()).tools} == _READ_TOOLS
        accounts = await session.call_tool("get_accounts")
        assert not accounts.isError and "Wallet" in _result_text(accounts)
        denied = await session.call_tool("create_entry", _ARGUMENTS)
        assert denied.isError and "create_entry" in _result_text(denied)
    assert [method for method, _, _ in toshl_api.calls] == ["GET"]


async def test_opt_in_stdio_creates_expense_and_income(toshl_api: FakeToshl) -> None:
    async with stdio_session(toshl_api, enable_writes=True) as session:
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
        assert (_READ_TOOLS | {"create_entry"}).issubset(tools)
        schema = tools["create_entry"].inputSchema
        assert set(schema["required"]) == {
            "kind",
            "amount",
            "date",
            "currency",
            "account_id",
            "category_id",
        }
        assert schema["properties"]["kind"]["enum"] == ["expense", "income"]
        assert schema["properties"]["amount"]["exclusiveMinimum"] == 0

        expense = await session.call_tool("create_entry", _ARGUMENTS)
        duplicate = await session.call_tool("create_entry", _ARGUMENTS)
        income = await session.call_tool(
            "create_entry",
            {
                **_ARGUMENTS,
                "kind": "income",
                "amount": 100.25,
                "currency": "USD",
                "category_id": "45",
                "tag_ids": ["46"],
                "description": None,
            },
        )

    for response, entry_id in zip(
        (expense, duplicate, income), ("101", "102", "103"), strict=True
    ):
        assert not response.isError
        assert response.structuredContent is not None
        assert response.structuredContent["status"] == "created"
        assert response.structuredContent["id"] == entry_id
        assert response.structuredContent["reconciled"] is False
    first, second, third = toshl_api.posts
    assert {key: value for key, value in first.items() if key != "extra"} == {
        "amount": -12.5,
        "currency": {"code": "EUR"},
        "date": "2026-12-10",
        "account": "42",
        "category": "43",
        "tags": ["44"],
        "desc": "Groceries",
    }
    assert first["extra"] != second["extra"]
    assert third["amount"] == 100.25
    assert third["currency"] == {"code": "USD"}
    assert third["tags"] == ["46"]
    assert "desc" not in third
    assert ("GET", "/currencies", {"currencies": ["USD"]}) in toshl_api.calls


async def test_invalid_inputs_and_references_never_post(toshl_api: FakeToshl) -> None:
    async with stdio_session(toshl_api, enable_writes=True) as session:
        no_http = [
            ({"kind": "transfer"}, "kind"),
            ({"amount": 0}, "amount"),
            ({"amount": -1}, "amount"),
            ({"amount": True}, "amount"),
            ({"amount": "12.5"}, "amount"),
            ({"amount": 10**15}, "amount"),
            ({"date": "2026-12-50"}, "calendar date"),
            ({"date": "20261210"}, "date"),
            ({"date": "2026-12-10T00:00:00"}, "date"),
            ({"currency": "eur"}, "currency"),
            ({"account_id": ""}, "account_id"),
            ({"description": "a" * 256}, "description"),
        ]
        for changes, expected in no_http:
            response = await session.call_tool(
                "create_entry", {**_ARGUMENTS, **changes}
            )
            assert response.isError and expected in _result_text(response)
        assert not toshl_api.calls

        for changes, expected in [
            ({"account_id": "404"}, "active Toshl account"),
            ({"account_id": "48"}, "active Toshl account"),
            ({"currency": "NO_SUCH"}, "supported by Toshl"),
            ({"category_id": "45"}, "expense category"),
            ({"category_id": "49"}, "existing Toshl category"),
            ({"tag_ids": ["46"]}, "expense tag"),
            ({"tag_ids": ["50"]}, "existing Toshl tag"),
        ]:
            response = await session.call_tool(
                "create_entry", {**_ARGUMENTS, **changes}
            )
            assert response.isError and expected in _result_text(response)
    assert not toshl_api.posts


async def test_forbidden_write_explains_scope_without_echoing_token(
    toshl_api: FakeToshl,
) -> None:
    toshl_api.mode = "forbidden"
    async with stdio_session(toshl_api, enable_writes=True) as session:
        response = await session.call_tool("create_entry", _ARGUMENTS)
    assert response.isError and "entries:rw" in _result_text(response)
    assert _TOKEN not in _result_text(response)
    assert len(toshl_api.posts) == 1
    assert not any(
        path == "/entries" and method == "GET" for method, path, _ in toshl_api.calls
    )


@pytest.mark.parametrize(
    ("mode", "status"),
    [
        ("lost_response_verified", "created"),
        ("lost_response_unverified", "unknown"),
        ("server_error", "created"),
    ],
)
async def test_ambiguous_create_never_resubmits(
    toshl_api: FakeToshl, mode: str, status: str
) -> None:
    toshl_api.mode = mode
    async with stdio_session(toshl_api, enable_writes=True) as session:
        response = await session.call_tool("create_entry", _ARGUMENTS)
    assert not response.isError and response.structuredContent is not None
    content = response.structuredContent
    assert content["status"] == status
    assert len(toshl_api.posts) == 1
    assert content["operation_id"] == toshl_api.posts[0]["extra"][_MARKER]
    lookup_queries = [
        p
        for method, path, p in toshl_api.calls
        if (method, path) == ("GET", "/entries")
    ]
    assert lookup_queries[0] == {
        "from": ["2026-12-10"],
        "to": ["2026-12-10"],
        "accounts": ["42"],
        "type": ["expense"],
        "per_page": ["200"],
        "page": ["0"],
    }
    if status == "created":
        assert content["id"] == "101" and content["reconciled"] is True
    else:
        assert content["id"] is None and "Check Toshl" in content["message"]
    if mode == "lost_response_verified":
        assert len(lookup_queries) == 2 and lookup_queries[1]["page"] == ["1"]


async def test_http_write_boundary_rejects_create_when_disabled(
    toshl_api: FakeToshl,
) -> None:
    async with ToshlClient(
        Settings(toshl_token=_TOKEN, base_url=toshl_api.url)
    ) as client:
        with pytest.raises(PermissionError, match="TOSHL_ENABLE_WRITES"):
            await client.create_resource("/entries", {"amount": 1})
    assert not toshl_api.calls
