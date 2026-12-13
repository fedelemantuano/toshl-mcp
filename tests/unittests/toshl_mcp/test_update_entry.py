import json
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import replace
from importlib import reload
from typing import Any

import httpx
import pytest
import respx
from mcp import ClientSession
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult, TextContent

from toshl_mcp import server
from toshl_mcp.config import get_settings

_BASE_URL = "https://toshl.test"
_ENTRY_PATH = "/entries/42"


@asynccontextmanager
async def _mcp_session(
    monkeypatch: pytest.MonkeyPatch, *, enable_writes: bool
) -> AsyncIterator[ClientSession]:
    try:
        with monkeypatch.context() as settings:
            settings.setenv("TOSHL_TOKEN", "synthetic-token")
            if enable_writes:
                settings.setenv("TOSHL_ENABLE_WRITES", "true")
            else:
                settings.delenv("TOSHL_ENABLE_WRITES", raising=False)
            reload(server)
            settings.setattr(
                server,
                "get_settings",
                lambda: replace(get_settings(), base_url=_BASE_URL),
            )
            async with create_connected_server_and_client_session(
                server.mcp
            ) as session:
                yield session
    finally:
        reload(server)


SessionConnection = Callable[[], AbstractAsyncContextManager[ClientSession]]


@pytest.fixture
def connect(monkeypatch: pytest.MonkeyPatch) -> SessionConnection:
    return lambda: _mcp_session(monkeypatch, enable_writes=True)


@pytest.fixture
def api() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=_BASE_URL, assert_all_called=False) as api:
        yield api


@pytest.fixture
def entry() -> dict[str, Any]:
    return {
        "id": "42",
        "amount": -12.50,
        "currency": {"code": "EUR", "rate": 1.01, "main_rate": 2.0, "fixed": True},
        "date": "2026-12-10",
        "time": "09:52:31",
        "desc": "Shopping",
        "account": "bank-42",
        "category": "43",
        "tags": ["44", "47"],
        "created": "2026-12-10T12:52:00Z",
        "modified": "2026-12-10 12:52:00.435",
        "extra": {"label": "preserve", "nested": {"field": 123}},
        "location": {"id": "1", "latitude": 46.05, "longitude": 14.5},
        "images": [
            {"id": "img-1", "path": "https://img.toshl.test/1", "status": "uploaded"}
        ],
        "reminders": [{"period": "day", "number": 1, "at": "11:25"}],
        "completed": False,
    }


async def _update(
    session: ClientSession, changes: dict[str, Any], *, entry_id: str = "42"
) -> CallToolResult:
    return await session.call_tool(
        "update_entry", {"entry_id": entry_id, "changes": changes}
    )


def _error_message(result: CallToolResult) -> str:
    assert result.isError
    return "\n".join(
        item.text for item in result.content if isinstance(item, TextContent)
    )


def _result(result: CallToolResult, status: str, *, entry_id: str = "42") -> dict:
    assert not result.isError, result.content
    assert result.structuredContent is not None
    assert result.structuredContent["status"] == status
    assert result.structuredContent["id"] == entry_id
    return result.structuredContent


def _classifications(api: respx.MockRouter) -> None:
    api.get("/categories").respond(
        200,
        json=[
            {"id": "45", "name": "Food", "type": "expense"},
            {"id": "91", "name": "Salary", "type": "income"},
        ],
    )
    api.get("/tags").respond(
        200,
        json=[
            {"id": "48", "name": "New expense tag", "type": "expense"},
            {"id": "92", "name": "New income tag", "type": "income"},
        ],
    )


async def test_update_hidden_by_default(
    monkeypatch: pytest.MonkeyPatch, api: respx.MockRouter
) -> None:
    async with _mcp_session(monkeypatch, enable_writes=False) as session:
        assert "update_entry" not in {
            tool.name for tool in (await session.list_tools()).tools
        }
        result = await _update(session, {"description": "Changed"})
    assert "update_entry" in _error_message(result)
    assert not api.calls


async def test_schema_rejects_invalid_changes_before_toshl(
    connect: SessionConnection, api: respx.MockRouter
) -> None:
    async with connect() as session:
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
        schema = tools["update_entry"].inputSchema
        assert schema["required"] == ["entry_id", "changes"]
        assert schema["$defs"]["EntryUpdate"]["additionalProperties"] is False

        for changes, text in [
            ({}, "at least one Entry change"),
            ({"amount": -1}, "amount"),
            ({"date": "2026-02-31"}, "calendar date"),
            ({"clear_tags": "yes"}, "clear_tags"),
            ({"clear_tags": True, "add_tag_ids": ["48"]}, "clear_tags"),
            ({"add_tag_ids": ["48"], "remove_tag_ids": ["48"]}, "added and removed"),
            ({"kind": "income", "description": "Changed"}, "kind"),
        ]:
            assert text in _error_message(await _update(session, changes))
        assert "Invalid Toshl resource ID" in _error_message(
            await _update(session, {"description": "Changed"}, entry_id="..")
        )
        assert not api.calls


@pytest.mark.parametrize(
    ("changes", "changed_fields"),
    [
        ({"description": "Market"}, {"desc": "Market"}),
        ({"description": ""}, {"desc": ""}),
        ({"date": "2026-12-11"}, {"date": "2026-12-11"}),
        ({"category_id": "45"}, {"category": "45"}),
        ({"amount": 15.75}, {"amount": -15.75}),
    ],
)
async def test_bank_synced_update_preserves_all_other_values(
    connect: SessionConnection,
    api: respx.MockRouter,
    entry: dict[str, Any],
    changes: dict[str, Any],
    changed_fields: dict[str, Any],
) -> None:
    async with connect() as session:
        bank_metadata = {
            "import": {"connection": "bank-1", "memo": "Bank memo", "pending": False},
            "review": {"id": "review-42", "completed": True},
            "split": {"parent": "41"},
        }
        current = entry | bank_metadata
        file_state = {"images": [{"id": "img-1"}]}
        expected = (
            {key: value for key, value in entry.items() if key not in {"id", "created"}}
            | file_state
            | changed_fields
        )
        api.get(_ENTRY_PATH).respond(200, json=current)
        _classifications(api)

        def put(request: httpx.Request) -> httpx.Response:
            assert not request.url.params
            assert json.loads(request.content) == expected
            updated = current | changed_fields
            if updated["desc"] == "":
                del updated["desc"]
            return httpx.Response(200, json=updated)

        write = api.put(_ENTRY_PATH).mock(side_effect=put)
        _result(await _update(session, changes), "updated")
        assert write.call_count == 1


async def test_add_remove_and_clear_tags_explicitly(
    connect: SessionConnection, api: respx.MockRouter, entry: dict[str, Any]
) -> None:
    async with connect() as session:
        _classifications(api)
        current = entry.copy()
        api.get(_ENTRY_PATH).mock(
            side_effect=lambda _: httpx.Response(200, json=current)
        )

        def put(request: httpx.Request) -> httpx.Response:
            current.update(json.loads(request.content))
            updated = current.copy()
            tags = updated.pop("tags")
            if tags:
                updated["tags"] = list(reversed(tags))
            return httpx.Response(200, json=updated)

        write = api.put(_ENTRY_PATH).mock(side_effect=put)
        for changes, expected in [
            ({"add_tag_ids": ["48"]}, ["44", "47", "48"]),
            ({"remove_tag_ids": ["47"]}, ["44", "48"]),
            ({"clear_tags": True}, []),
        ]:
            _result(await _update(session, changes), "updated")
            assert current["tags"] == expected
        assert write.call_count == 3


async def test_income_accepts_only_income_references_and_keeps_positive_amount(
    connect: SessionConnection, api: respx.MockRouter, entry: dict[str, Any]
) -> None:
    async with connect() as session:
        current = entry | {"amount": 12.50, "category": "91"}
        del current["tags"]
        api.get(_ENTRY_PATH).respond(200, json=current)
        _classifications(api)

        assert "income category" in _error_message(
            await _update(session, {"category_id": "45"})
        )
        assert "income tag" in _error_message(
            await _update(session, {"add_tag_ids": ["48"]})
        )
        assert all(call.request.method == "GET" for call in api.calls)

        write = api.put(_ENTRY_PATH).respond(
            200, json=current | {"amount": 24, "tags": ["92"]}
        )
        _result(
            await _update(session, {"amount": 24, "add_tag_ids": ["92"]}), "updated"
        )
        payload = json.loads(write.calls.last.request.content)
        assert payload["amount"] == 24
        assert payload["tags"] == ["92"]


async def test_account_and_currency_are_validated(
    connect: SessionConnection, api: respx.MockRouter, entry: dict[str, Any]
) -> None:
    async with connect() as session:
        api.get(_ENTRY_PATH).respond(200, json=entry)
        api.get("/accounts").respond(
            200,
            json=[
                {
                    "id": "account-2",
                    "name": "New account",
                    "balance": 10.0,
                    "currency": {"code": "EUR"},
                },
            ],
        )
        api.get("/currencies").respond(200, json={"GBP": {"name": "Pound"}})
        assert "active Toshl account" in _error_message(
            await _update(session, {"account_id": "missing"})
        )
        assert "supported by Toshl" in _error_message(
            await _update(session, {"account_id": "account-2", "currency": "XX"})
        )
        assert all(call.request.method == "GET" for call in api.calls)

        changes = {"account_id": "account-2", "currency": "GBP"}
        write = api.put(_ENTRY_PATH).respond(
            200,
            json=entry
            | {"account": "account-2", "currency": {"code": "GBP", "rate": 1.13}},
        )
        _result(await _update(session, changes), "updated")
        payload = json.loads(write.calls.last.request.content)
        assert payload["account"] == "account-2"
        assert payload["currency"] == {"code": "GBP"}


@pytest.mark.parametrize(
    ("target_currency", "keeps_rate"), [("USD", True), ("EUR", False)]
)
async def test_account_move_preserves_rate_only_for_same_currency_pair(
    connect: SessionConnection,
    api: respx.MockRouter,
    entry: dict[str, Any],
    target_currency: str,
    keeps_rate: bool,
) -> None:
    async with connect() as session:
        api.get(_ENTRY_PATH).respond(200, json=entry)
        api.get("/accounts").respond(
            200,
            json=[
                {
                    "id": entry["account"],
                    "name": "Old",
                    "balance": 10,
                    "currency": {"code": "USD"},
                },
                {
                    "id": "account-2",
                    "name": "New",
                    "balance": 10,
                    "currency": {"code": target_currency},
                },
            ],
        )
        api.get("/currencies").respond(200, json={"EUR": {"name": "Euro"}})
        write = api.put(_ENTRY_PATH).respond(200, json=entry | {"account": "account-2"})

        _result(await _update(session, {"account_id": "account-2"}), "updated")
        payload = json.loads(write.calls.last.request.content)
        expected = (
            entry["currency"] if keeps_rate else {"code": "EUR", "main_rate": 2.0}
        )
        assert payload["currency"] == expected


async def test_recurring_update_scopes_to_one_and_keeps_repeat_data(
    connect: SessionConnection, api: respx.MockRouter, entry: dict[str, Any]
) -> None:
    async with connect() as session:
        repeat = {
            "id": "series-1",
            "start": "2026-10-10",
            "frequency": "monthly",
            "interval": 1,
            "iteration": 2,
            "count": 12,
        }
        current = entry | {
            "repeat": repeat | {"template": True, "template_start": "2026-10-10"}
        }
        api.get(_ENTRY_PATH).respond(200, json=current)
        write = api.put(_ENTRY_PATH).respond(
            200, json=current | {"desc": "This month only"}
        )

        _result(await _update(session, {"description": "This month only"}), "updated")
        assert write.call_count == 1
        request = write.calls.last.request
        assert dict(request.url.params) == {"update": "one"}
        assert json.loads(request.content)["repeat"] == repeat


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (
            {"transaction": {"id": "43", "account": "acct-2"}},
            "dedicated transfer workflow",
        ),
        ({"modified": ""}, "invalid response"),
        ({"id": "43"}, "invalid response"),
        ({"deleted": True}, "was deleted"),
    ],
)
async def test_unsafe_targets_are_rejected_without_writing(
    connect: SessionConnection,
    api: respx.MockRouter,
    entry: dict[str, Any],
    overrides: dict[str, Any],
    message: str,
) -> None:
    async with connect() as session:
        api.get(_ENTRY_PATH).respond(200, json=entry | overrides)
        assert message in _error_message(
            await _update(session, {"description": "Changed"})
        )
        assert [call.request.method for call in api.calls] == ["GET"]


async def test_entry_id_is_encoded_and_unchanged_updates_skip_put(
    connect: SessionConnection, api: respx.MockRouter, entry: dict[str, Any]
) -> None:
    async with connect() as session:
        read = api.get("/entries/id%3F%23").respond(200, json=entry | {"id": "id?#"})
        _result(
            await _update(session, {"description": entry["desc"]}, entry_id="id?#"),
            "unchanged",
            entry_id="id?#",
        )
        assert read.call_count == 1
        assert [call.request.method for call in api.calls] == ["GET"]


@pytest.mark.parametrize("can_refetch", [True, False])
async def test_conflict_returns_values_for_review_and_does_not_replay(
    connect: SessionConnection,
    api: respx.MockRouter,
    entry: dict[str, Any],
    can_refetch: bool,
) -> None:
    async with connect() as session:
        latest = entry | {
            "desc": "Another editor",
            "date": "2026-12-12",
            "modified": "new version",
        }
        api.get(_ENTRY_PATH).mock(
            side_effect=[
                httpx.Response(200, json=entry),
                httpx.Response(200, json=latest)
                if can_refetch
                else httpx.Response(404),
            ]
        )
        write = api.put(_ENTRY_PATH).respond(409, json={"description": "Conflict"})

        result = _result(await _update(session, {"description": "My edit"}), "conflict")
        assert [call.request.method for call in api.calls] == ["GET", "PUT", "GET"]
        assert (
            json.loads(write.calls.last.request.content)["modified"]
            == entry["modified"]
        )
        assert result["changes"]["desc"] == {
            "before": "Shopping",
            "proposed": "My edit",
        } | ({"current": "Another editor"} if can_refetch else {})
        if can_refetch:
            assert result["changes"]["date"] == {
                "before": "2026-12-10",
                "proposed": "2026-12-10",
                "current": "2026-12-12",
            }
            assert result["changes"]["modified"]["current"] == "new version"
        else:
            assert "latest Entry could not be read" in result["message"]


@pytest.mark.parametrize(
    "changes",
    [{"description": "Changed"}, {"description": ""}, {"clear_tags": True}],
    ids=["change-description", "clear-description", "clear-tags"],
)
@pytest.mark.parametrize("complete", [True, False], ids=["unchanged", "id-only"])
async def test_same_id_without_confirmed_changes_returns_unknown(
    connect: SessionConnection,
    api: respx.MockRouter,
    entry: dict[str, Any],
    changes: dict[str, Any],
    complete: bool,
) -> None:
    async with connect() as session:
        api.get(_ENTRY_PATH).respond(200, json=entry)
        reported = entry if complete else {"id": entry["id"]}
        api.put(_ENTRY_PATH).respond(200, json=reported)

        result = _result(await _update(session, changes), "unknown")
        assert "Check Toshl before retrying" in result["message"]
        assert [call.request.method for call in api.calls] == ["GET", "PUT"]


@pytest.mark.parametrize("mode", ["lost", "server_failed", "unexpected_body"])
async def test_ambiguous_update_returns_unknown_without_replaying(
    connect: SessionConnection, api: respx.MockRouter, entry: dict[str, Any], mode: str
) -> None:
    async with connect() as session:
        api.get(_ENTRY_PATH).respond(200, json=entry)
        write = api.put(_ENTRY_PATH)
        if mode == "lost":
            write.mock(side_effect=httpx.ReadTimeout("response lost"))
        elif mode == "server_failed":
            write.respond(503)
        else:
            write.respond(200, json={"id": "unrelated-entry"})
        result = _result(await _update(session, {"description": "Changed"}), "unknown")
        assert "Check Toshl before retrying" in result["message"]
        assert write.call_count == 1
