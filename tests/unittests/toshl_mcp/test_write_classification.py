import json
from collections.abc import AsyncIterator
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

_TOOLS = {"create_category", "update_category", "create_tag", "update_tag"}
_MARKER = "toshl_mcp_create_operation"
_VERSION = "2026-12-10T09:00:00Z"
_NEXT_VERSION = "2026-12-10T10:00:00Z"


@asynccontextmanager
async def mcp_session(
    pytest_env: pytest.MonkeyPatch, *, writes: bool = True
) -> AsyncIterator[ClientSession]:
    try:
        with pytest_env.context() as environment:
            environment.setenv("TOSHL_ENABLE_WRITES", str(writes))
            environment.setenv("TOSHL_TOKEN", "synthetic-token")
            reload(server)
            async with create_connected_server_and_client_session(
                server.mcp
            ) as session:
                yield session
    finally:
        reload(server)


def _text(result: CallToolResult) -> str:
    return "\n".join(
        block.text for block in result.content if isinstance(block, TextContent)
    )


def _record(resource_id: str, kind: str, **fields: Any) -> dict[str, Any]:
    return {
        "id": resource_id,
        "type": kind,
        "name": "Original name",
        "modified": _VERSION,
        "deleted": False,
        **fields,
    }


async def test_classification_tools_are_hidden_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with respx.mock() as api:
        async with mcp_session(monkeypatch, writes=False) as session:
            assert _TOOLS.isdisjoint(
                tool.name for tool in (await session.list_tools()).tools
            )
            response = await session.call_tool(
                "create_category", {"kind": "income", "name": "Salary"}
            )
    assert response.isError
    assert not api.calls


@pytest.mark.parametrize(
    ("kind", "category_id", "tag_id"),
    [("expense", "42", "104"), ("income", "43", "105")],
)
async def test_create_category_and_tag_return_stable_ids(
    monkeypatch: pytest.MonkeyPatch, kind: str, category_id: str, tag_id: str
) -> None:
    with respx.mock(base_url="https://api.toshl.com") as api:
        category = api.post("/categories").respond(
            201, headers={"Location": f"https://api.toshl.com/categories/{category_id}"}
        )
        api.get(f"/categories/{category_id}").respond(
            200, json=_record(category_id, kind)
        )
        tag = api.post("/tags").respond(201, headers={"Location": f"/tags/{tag_id}"})
        async with mcp_session(monkeypatch) as session:
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            assert set(tools) >= _TOOLS
            assert set(tools["create_category"].inputSchema["required"]) == {
                "kind",
                "name",
            }
            assert set(tools["create_tag"].inputSchema["required"]) == {"kind", "name"}
            created_category = await session.call_tool(
                "create_category", {"kind": kind, "name": "Travel"}
            )
            created_tag = await session.call_tool(
                "create_tag", {"kind": kind, "name": "Trip", "category_id": category_id}
            )

    for response, resource_id, request, expected in (
        (created_category, category_id, category, {"name": "Travel", "type": kind}),
        (
            created_tag,
            tag_id,
            tag,
            {"name": "Trip", "type": kind, "category": category_id},
        ),
    ):
        assert not response.isError and response.structuredContent is not None
        result = response.structuredContent
        assert (result["status"], result["id"]) == ("created", resource_id)
        assert json.loads(request.calls.last.request.content) == {
            **expected,
            "extra": {_MARKER: result["operation_id"]},
        }


@pytest.mark.parametrize(
    ("resource", "reconciled"), [("categories", True), ("tags", False)]
)
async def test_classification_create_reconciles_exact_operation_or_reports_unknown(
    monkeypatch: pytest.MonkeyPatch, resource: str, reconciled: bool
) -> None:
    recorded: dict[str, Any] = {}

    def lose_response(request: httpx.Request) -> httpx.Response:
        recorded.update(json.loads(request.content))
        raise httpx.ReadError("Response lost", request=request)

    def find_resource(request: httpx.Request) -> httpx.Response:
        assert request.url.params["type"] == "expense"
        matching_extra = (
            recorded["extra"] if reconciled else {_MARKER: "another-operation"}
        )
        return httpx.Response(
            200, json=[{"id": "42", **recorded, "extra": matching_extra}]
        )

    with respx.mock(base_url="https://api.toshl.com") as api:
        post = api.post(f"/{resource}").mock(side_effect=lose_response)
        api.get(f"/{resource}").mock(side_effect=find_resource)
        tool = "create_category" if resource == "categories" else "create_tag"
        async with mcp_session(monkeypatch) as session:
            response = await session.call_tool(
                tool, {"kind": "expense", "name": "Travel"}
            )
    assert not response.isError and response.structuredContent is not None
    result = response.structuredContent
    assert post.call_count == 1
    assert result["reconciled"] is reconciled
    assert result["operation_id"] == recorded["extra"][_MARKER]
    assert result["id"] == ("42" if reconciled else None)
    assert result["status"] == ("created" if reconciled else "unknown")
    if not reconciled:
        assert "Check Toshl" in result["message"]


@pytest.mark.parametrize(
    ("collection", "id_argument", "kind", "changes", "tag_category"),
    [
        ("categories", "category_id", "income", {"name": "New name"}, {}),
        ("tags", "tag_id", "expense", {"name": "New name"}, {"category": "43"}),
        ("tags", "tag_id", "income", {"category_id": "44"}, {"category": "43"}),
        ("tags", "tag_id", "income", {"name": "New name"}, {}),
    ],
)
async def test_update_preserves_provider_fields_and_sends_version(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch,
    collection: str,
    id_argument: str,
    kind: str,
    changes: dict[str, str],
    tag_category: dict[str, str],
) -> None:
    extra = {"nested": {"custom": [1, 2]}, _MARKER: "earlier-operation"}
    current = _record(
        "42",
        kind,
        extra=extra,
        name_override=False,
        counts={"entries": 3},
        **tag_category,
    )
    writable = {
        "name": changes.get("name", "Original name"),
        "type": kind,
        "modified": _VERSION,
        "name_override": False,
        "extra": extra,
        **tag_category,
    }
    if "category_id" in changes:
        writable["category"] = changes["category_id"]
    updated = {**writable, "id": "42", "modified": _NEXT_VERSION, "deleted": False}
    tool = "update_category" if collection == "categories" else "update_tag"

    with respx.mock(base_url="https://api.toshl.com") as api:
        path = f"/{collection}/42"
        api.get(path).respond(200, json=current)
        if "category_id" in changes:
            api.get("/categories/44").respond(200, json=_record("44", kind))
        put = api.put(path).respond(200, json=updated)
        async with mcp_session(monkeypatch) as session:
            response = await session.call_tool(
                tool, {id_argument: "42", "changes": changes}
            )
    assert not response.isError and response.structuredContent is not None
    result = response.structuredContent
    assert (result["status"], result["id"]) == ("updated", "42")
    assert result["current"]["modified"] == _NEXT_VERSION
    assert result["current"]["category"] == writable.get("category")
    assert put.call_count == 1
    assert json.loads(put.calls.last.request.content) == writable


async def test_invalid_changes_and_wrong_kind_category_do_not_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with respx.mock(base_url="https://api.toshl.com") as api:
        api.get("/tags/42").respond(200, json=_record("42", "expense"))
        api.get("/categories/43").respond(200, json=_record("43", "income"))
        async with mcp_session(monkeypatch) as session:
            for tool, arguments in [
                ("create_category", {"kind": "system", "name": "Blank"}),
                ("create_category", {"kind": "expense", "name": " "}),
                (
                    "update_category",
                    {"category_id": "42", "changes": {"name": "New", "type": "income"}},
                ),
                (
                    "update_tag",
                    {"tag_id": "42", "changes": {"name": "New", "kind": "income"}},
                ),
                ("update_tag", {"tag_id": "42", "changes": {}}),
                ("update_tag", {"tag_id": "../42", "changes": {"name": "New"}}),
            ]:
                assert (await session.call_tool(tool, arguments)).isError
            assert not api.calls
            outcome = await session.call_tool(
                "update_tag", {"tag_id": "42", "changes": {"category_id": "43"}}
            )
            assert outcome.isError and "expense category" in _text(outcome)
            outcome = await session.call_tool(
                "create_tag", {"kind": "expense", "name": "Travel", "category_id": "43"}
            )
            assert outcome.isError and "expense category" in _text(outcome)
    assert all(call.request.method == "GET" for call in api.calls)


async def test_update_conflict_returns_latest_values_without_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with respx.mock(base_url="https://api.toshl.com") as api:
        current = _record("42", "income", category="43")
        latest = {**current, "name": "Renamed elsewhere", "modified": _NEXT_VERSION}
        read = api.get("/tags/42").mock(
            side_effect=[
                httpx.Response(200, json=current),
                httpx.Response(200, json=latest),
            ]
        )
        put = api.put("/tags/42").respond(409)
        async with mcp_session(monkeypatch) as session:
            response = await session.call_tool(
                "update_tag", {"tag_id": "42", "changes": {"name": "My edit"}}
            )
    assert not response.isError and response.structuredContent is not None
    result = response.structuredContent
    assert (result["status"], result["id"]) == ("conflict", "42")
    assert result["requested"] == {"name": "My edit"}
    assert result["current"] == latest
    assert read.call_count == 2 and put.call_count == 1
    assert json.loads(put.calls.last.request.content)["modified"] == _VERSION


@pytest.mark.parametrize("mode", ["lost_response", "unchanged_name", "different_id"])
async def test_unverified_update_is_reported_without_resubmitting(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    current = _record("42", "expense")
    with respx.mock(base_url="https://api.toshl.com") as api:
        api.get("/categories/42").respond(200, json=current)
        put = api.put("/categories/42")
        if mode == "lost_response":
            put.mock(side_effect=httpx.ReadError("Response lost"))
        elif mode == "different_id":
            put.respond(200, json={**current, "id": "43", "name": "New"})
        else:
            put.respond(200, json=current)
        async with mcp_session(monkeypatch) as session:
            response = await session.call_tool(
                "update_category", {"category_id": "42", "changes": {"name": "New"}}
            )
    assert not response.isError and response.structuredContent is not None
    assert response.structuredContent["status"] == "unknown"
    assert response.structuredContent["id"] == "42"
    assert "Check Toshl" in response.structuredContent["message"]
    assert put.call_count == 1
