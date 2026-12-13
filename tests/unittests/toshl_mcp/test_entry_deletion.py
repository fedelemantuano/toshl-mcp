from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from importlib import reload
from typing import Any

import httpx
import pytest
import respx
from mcp import ClientSession
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult, TextContent

from toshl_mcp import server
from toshl_mcp.client import ToshlClient
from toshl_mcp.config import Settings

_BASE_URL = "https://api.toshl.com"
_TOKEN = "synthetic-token"
_ENTRY = {
    "id": "42",
    "amount": -12.50,
    "currency": {"code": "EUR", "rate": 1},
    "date": "2026-12-10",
    "desc": "Groceries",
    "account": "11",
    "category": "12",
    "tags": ["7"],
    "modified": "2026-12-10T08:30:00Z",
    "extra": {"provider_metadata": "unrelated to review"},
}
_REPEAT = {"id": "18", "frequency": "monthly", "iteration": 3}
_TRANSFER = {"id": "43", "account": "17", "currency": {"code": "EUR"}}


@pytest.fixture
def api() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=_BASE_URL, assert_all_called=False) as mock:
        yield mock


@asynccontextmanager
async def mcp_session(
    monkeypatch: pytest.MonkeyPatch, *, writes: bool = True
) -> AsyncIterator[ClientSession]:
    try:
        with monkeypatch.context() as env:
            env.setenv("TOSHL_TOKEN", _TOKEN)
            if writes:
                env.setenv("TOSHL_ENABLE_WRITES", "true")
            else:
                env.delenv("TOSHL_ENABLE_WRITES", raising=False)
            mcp = reload(server).mcp
            async with create_connected_server_and_client_session(
                mcp._mcp_server
            ) as session:
                yield session
    finally:
        reload(server)


def _content(result: CallToolResult) -> dict[str, Any]:
    assert not result.isError, result.content
    assert result.structuredContent is not None
    return result.structuredContent


def _error(result: CallToolResult) -> str:
    assert result.isError, result.content
    return "\n".join(c.text for c in result.content if isinstance(c, TextContent))


async def _preview(session: ClientSession, entry_id: str = "42") -> dict[str, Any]:
    return _content(
        await session.call_tool("preview_delete_entry", {"entry_id": entry_id})
    )


async def _delete(
    session: ClientSession, preview_token: str, entry_id: str = "42"
) -> CallToolResult:
    return await session.call_tool(
        "delete_entry", {"entry_id": entry_id, "preview_token": preview_token}
    )


async def test_default_hides_both_delete_tools(
    api: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with mcp_session(monkeypatch, writes=False) as session:
        assert {tool.name for tool in (await session.list_tools()).tools} == {
            "get_accounts",
            "get_budgets",
            "get_categories",
            "get_entries",
            "get_summary",
            "get_tag_usage",
            "get_tags",
        }
        preview = await session.call_tool("preview_delete_entry", {"entry_id": "42"})
        assert "preview_delete_entry" in _error(preview)
        assert "delete_entry" in _error(await _delete(session, "0" * 64))
    assert not api.calls


@pytest.mark.parametrize(
    ("extra", "scope"),
    [
        ({}, "entry"),
        ({"amount": 18.5, "import": {"connection": "17", "pending": False}}, "entry"),
        ({"repeat": _REPEAT}, "occurrence"),
    ],
)
async def test_preview_reads_exact_entry_and_delete_rechecks_scope(
    api: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    extra: dict[str, Any],
    scope: str,
) -> None:
    entry = {**_ENTRY, **extra}
    read = api.get("/entries/42").mock(return_value=httpx.Response(200, json=entry))
    deletion = api.delete("/entries/42").mock(return_value=httpx.Response(204))
    async with mcp_session(monkeypatch) as session:
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
        assert set(tools["delete_entry"].inputSchema["required"]) == {
            "entry_id",
            "preview_token",
        }
        assert tools["preview_delete_entry"].annotations is not None
        assert tools["preview_delete_entry"].annotations.readOnlyHint is True
        invalid = await session.call_tool("delete_entry", {"entry_id": "42"})
        assert "preview_token" in _error(invalid)
        assert not api.calls

        preview = await _preview(session)
        details = preview["entry"]
        assert preview["scope"] == scope and preview["id"] == "42"
        assert details["id"] == "42" and details["amount"] == entry["amount"]
        assert (
            details["account"] == entry["account"] and details["date"] == entry["date"]
        )
        assert details["repeat"] == entry.get("repeat")
        assert "extra" not in details and "import" not in details
        assert read.call_count == 1 and not deletion.called
        result = _content(await _delete(session, preview["preview_token"]))
        assert result["status"] == "deleted" and result["id"] == "42"

    assert [call.request.method for call in api.calls] == ["GET", "GET", "DELETE"]
    assert dict(deletion.calls.last.request.url.params) == (
        {"delete": "one"} if scope == "occurrence" else {}
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"modified": "2026-12-10T12:00:00Z"},
        {"amount": -15},
        {"repeat": _REPEAT},
        {"extra": {"provider_metadata": "changed"}},
    ],
)
async def test_stale_preview_returns_current_impact_without_deleting(
    api: respx.MockRouter, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any]
) -> None:
    changed = {**_ENTRY, **changes}
    read = api.get("/entries/42").mock(return_value=httpx.Response(200, json=_ENTRY))
    deletion = api.delete("/entries/42").mock(return_value=httpx.Response(204))
    async with mcp_session(monkeypatch) as session:
        old = await _preview(session)
        read.mock(return_value=httpx.Response(200, json=changed))
        result = _content(await _delete(session, old["preview_token"]))
        assert result["status"] == "stale_preview" and not deletion.called
        current = result["preview"]
        for field in ("amount", "modified", "repeat"):
            assert current["entry"][field] == changed.get(field)
        assert current["scope"] == ("occurrence" if "repeat" in changes else "entry")
        assert current["preview_token"] != old["preview_token"]

        read.mock(
            return_value=httpx.Response(200, json=dict(reversed(changed.items())))
        )
        accepted = _content(await _delete(session, current["preview_token"]))
        assert accepted["status"] == "deleted" and deletion.call_count == 1


@pytest.mark.parametrize("status", [404, 410, 200])
async def test_gone_entry_returns_stale_preview_without_deleting(
    api: respx.MockRouter, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    api.get("/entries/42").mock(
        side_effect=[
            httpx.Response(200, json=_ENTRY),
            httpx.Response(status, json={**_ENTRY, "deleted": True}),
        ]
    )
    async with mcp_session(monkeypatch) as session:
        preview = await _preview(session)
        result = _content(await _delete(session, preview["preview_token"]))
    assert result["status"] == "stale_preview" and result["preview"] is None
    assert "no longer exists" in result["message"]
    assert [call.request.method for call in api.calls] == ["GET", "GET"]


async def test_transfer_is_routed_to_dedicated_tools(
    api: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    transfer = {**_ENTRY, "transaction": _TRANSFER}
    read = api.get("/entries/42").mock(return_value=httpx.Response(200, json=_ENTRY))
    async with mcp_session(monkeypatch) as session:
        preview = await _preview(session)
        read.mock(return_value=httpx.Response(200, json=transfer))
        refused = await session.call_tool("preview_delete_entry", {"entry_id": "42"})
        assert "transfer deletion" in _error(refused)
        result = _content(await _delete(session, preview["preview_token"]))
    assert result["status"] == "stale_preview" and result["preview"] is None
    assert result["current_entry"]["transaction"] == {"id": "43", "account": "17"}
    assert "transfer deletion" in result["message"]
    assert all(call.request.method == "GET" for call in api.calls)


async def test_preview_token_is_bound_to_the_entry_and_reads_validate_identity(
    api: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    api.get("/entries/42").mock(return_value=httpx.Response(200, json=_ENTRY))
    other = {**_ENTRY, "id": "42?other"}
    read = api.get("/entries/42%3Fother").mock(
        return_value=httpx.Response(200, json=other)
    )
    async with mcp_session(monkeypatch) as session:
        preview = await _preview(session)
        result = _content(await _delete(session, preview["preview_token"], other["id"]))
        assert result["status"] == "stale_preview"
        assert result["preview"]["entry"]["id"] == other["id"]
        assert read.calls.last.request.url.raw_path == b"/entries/42%3Fother"

        read.mock(return_value=httpx.Response(200, json=_ENTRY))
        response = await _delete(
            session, result["preview"]["preview_token"], other["id"]
        )
        assert "invalid response" in _error(response)
        invalid = await session.call_tool("preview_delete_entry", {"entry_id": ".."})
        assert "Invalid Toshl resource ID" in _error(invalid)
    assert [call.request.method for call in api.calls] == ["GET", "GET", "GET"]


async def test_provider_can_reject_a_bank_synced_entry(
    api: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = {**_ENTRY, "import": {"connection": "17", "pending": True}}
    api.get("/entries/42").mock(return_value=httpx.Response(200, json=entry))
    deletion = api.delete("/entries/42").mock(
        return_value=httpx.Response(403, json={"provider": _TOKEN})
    )
    async with mcp_session(monkeypatch) as session:
        preview = await _preview(session)
        message = _error(await _delete(session, preview["preview_token"]))
    assert "entries:rw" in message and _TOKEN not in message
    assert deletion.call_count == 1


async def test_lost_delete_response_is_not_retried(
    api: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    api.get("/entries/42").mock(return_value=httpx.Response(200, json=_ENTRY))
    deletion = api.delete("/entries/42").mock(side_effect=httpx.ReadTimeout("lost"))
    async with mcp_session(monkeypatch) as session:
        preview = await _preview(session)
        result = _content(await _delete(session, preview["preview_token"]))
    assert result["status"] == "unknown" and result["id"] == "42"
    assert deletion.call_count == 1


async def test_http_write_boundary_disallows_delete_when_disabled(
    api: respx.MockRouter,
) -> None:
    async with ToshlClient(Settings(toshl_token=_TOKEN)) as client:
        with pytest.raises(PermissionError, match="TOSHL_ENABLE_WRITES"):
            await client.delete_entry("42", single_occurrence=False)
    assert not api.calls
