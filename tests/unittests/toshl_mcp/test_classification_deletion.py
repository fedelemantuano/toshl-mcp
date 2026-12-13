from collections.abc import Iterator
from typing import Any

import httpx
import pytest
import respx
from mcp import ClientSession
from mcp.types import CallToolResult

from tests.unittests.toshl_mcp.test_entry_deletion import _content, _error, mcp_session

_TOOLS = {
    "preview_delete_category",
    "delete_category",
    "preview_delete_tag",
    "delete_tag",
}
_TARGET = {
    "id": "42",
    "name": "Coffee",
    "type": "expense",
    "modified": "2026-12-10T08:30:00Z",
    "counts": {"entries": 0, "budgets": 0},
}
_COLLECTION = {"category": "categories", "tag": "tags"}


@pytest.fixture
def api() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url="https://api.toshl.com", assert_all_called=False) as mock:
        yield mock


async def _preview(session: ClientSession, scope: str) -> dict[str, Any]:
    return _content(
        await session.call_tool(f"preview_delete_{scope}", {f"{scope}_id": "42"})
    )


async def _delete(
    session: ClientSession, scope: str, preview_token: str, resource_id: str = "42"
) -> CallToolResult:
    return await session.call_tool(
        f"delete_{scope}", {f"{scope}_id": resource_id, "preview_token": preview_token}
    )


def _reference_routes(
    api: respx.MockRouter,
    scope: str,
    entries: list[dict[str, Any]],
    budgets: list[dict[str, Any]],
) -> None:
    api.get(f"/{_COLLECTION[scope]}/42").respond(
        200,
        json={**_TARGET, "counts": {"entries": len(entries), "budgets": len(budgets)}},
    )
    api.get("/entries").respond(200, json=entries)
    api.get("/budgets").respond(200, json=budgets)


async def test_default_hides_all_classification_deletion_tools(
    api: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with mcp_session(monkeypatch, writes=False) as session:
        names = {tool.name for tool in (await session.list_tools()).tools}
        assert not names & _TOOLS
        for scope in _COLLECTION:
            preview = await session.call_tool(
                f"preview_delete_{scope}", {f"{scope}_id": "42"}
            )
            assert f"preview_delete_{scope}" in _error(preview)
            assert f"delete_{scope}" in _error(await _delete(session, scope, "0" * 64))
    assert not api.calls


@pytest.mark.parametrize("scope", _COLLECTION)
async def test_unused_classification_can_be_deleted_once(
    monkeypatch: pytest.MonkeyPatch, api: respx.MockRouter, scope: str
) -> None:
    path = f"/{_COLLECTION[scope]}/42"
    _reference_routes(api, scope, [], [])
    mutation = api.delete(path).respond(204)

    async with mcp_session(monkeypatch) as session:
        names = {tool.name: tool for tool in (await session.list_tools()).tools}
        preview_tool, delete_tool = (
            names[f"preview_delete_{scope}"],
            names[f"delete_{scope}"],
        )
        assert (
            preview_tool.annotations is not None
            and preview_tool.annotations.readOnlyHint
        )
        assert (
            delete_tool.annotations is not None
            and delete_tool.annotations.destructiveHint
        )
        assert set(delete_tool.inputSchema["required"]) == {
            f"{scope}_id",
            "preview_token",
        }
        assert _error(await _delete(session, scope, "0" * 64, "../42"))
        assert _error(await _delete(session, scope, "invalid"))
        assert not api.calls

        preview = await _preview(session, scope)
        assert preview["scope"] == scope
        assert preview["target"]["id"] == "42"
        assert preview["target"]["name"] == _TARGET["name"]
        assert (
            preview["entries"]
            == preview["budgets"]
            == {
                "count": 0,
                "verified": True,
                "reason": None,
            }
        )
        assert not preview["blockers"]
        assert [call.request.method for call in api.calls] == ["GET"] * 3
        assert _content(await _delete(session, scope, preview["preview_token"])) == {
            "status": "deleted",
            "id": "42",
            "preview": None,
            "message": None,
        }

    assert [call.request.method for call in api.calls] == ["GET"] * 7 + ["DELETE"]
    assert mutation.call_count == 1
    assert not mutation.calls.last.request.url.params
    assert not mutation.calls.last.request.content


@pytest.mark.parametrize(
    ("scope", "entries", "budgets", "blocker"),
    [
        ("category", [{"id": "e1", "category": "42"}], [], "Reclassify"),
        ("category", [], [{"id": "b1", "categories": ["42"]}], "Budget filter"),
        ("category", [], [{"id": "b1", "!categories": ["42"]}], "Budget filter"),
        ("tag", [], [{"id": "b1", "tags": ["42"]}], "Budget filter"),
        ("tag", [], [{"id": "b1", "!tags": ["42"]}], "Budget filter"),
    ],
)
async def test_budget_filter_or_category_entries_block_deletion(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch,
    api: respx.MockRouter,
    scope: str,
    entries: list[dict[str, Any]],
    budgets: list[dict[str, Any]],
    blocker: str,
) -> None:
    _reference_routes(api, scope, entries, budgets)
    async with mcp_session(monkeypatch) as session:
        preview = await _preview(session, scope)
        assert preview["entries"]["count"] == len(entries)
        assert preview["budgets"]["count"] == len(budgets)
        assert blocker in preview["blockers"][0]
        result = _content(await _delete(session, scope, preview["preview_token"]))
        assert result["status"] == "blocked"
        assert result["preview"] == preview
    assert all(call.request.method == "GET" for call in api.calls)


@pytest.mark.parametrize("collection", ["entries", "budgets"])
async def test_unverified_reference_scan_blocks_deletion(
    monkeypatch: pytest.MonkeyPatch, api: respx.MockRouter, collection: str
) -> None:
    _reference_routes(api, "tag", [], [])
    api.get(f"/{collection}").respond(403)
    async with mcp_session(monkeypatch) as session:
        preview = await _preview(session, "tag")
        assert preview[collection]["count"] is None
        assert preview[collection]["verified"] is False
        assert "HTTP 403" in preview[collection]["reason"]
        assert f"{collection}:r" in preview["blockers"][0]
        result = _content(await _delete(session, "tag", preview["preview_token"]))
        assert result["status"] == "blocked"
    assert all(call.request.method == "GET" for call in api.calls)


@pytest.mark.parametrize("scope", _COLLECTION)
async def test_missing_entry_counter_blocks_deletion_despite_empty_lists(
    monkeypatch: pytest.MonkeyPatch, api: respx.MockRouter, scope: str
) -> None:
    path = f"/{_COLLECTION[scope]}/42"
    _reference_routes(api, scope, [], [])
    api.get(path).respond(200, json={**_TARGET, "counts": {"budgets": 0}})
    mutation = api.delete(path).respond(204)

    async with mcp_session(monkeypatch) as session:
        preview = await _preview(session, scope)
        assert preview["entries"] == {
            "count": None,
            "verified": False,
            "reason": "Toshl did not provide an Entry usage counter.",
        }
        assert preview["blockers"]
        result = _content(await _delete(session, scope, preview["preview_token"]))
        assert result["status"] == "blocked"
        assert result["preview"] == preview

    assert mutation.call_count == 0


@pytest.mark.parametrize("collection", ["entries", "budgets"])
async def test_same_count_different_reference_ids_refresh_the_preview(
    monkeypatch: pytest.MonkeyPatch, api: respx.MockRouter, collection: str
) -> None:
    count = {"entries": 0, "budgets": 0, collection: 1}
    api.get("/tags/42").respond(200, json={**_TARGET, "counts": count})
    api.get("/entries").respond(200, json=[])
    api.get("/budgets").respond(200, json=[])
    api.get(f"/{collection}").mock(
        side_effect=[
            httpx.Response(200, json=[{"id": "previous", "tags": ["42"]}]),
            httpx.Response(200, json=[{"id": "current", "tags": ["42"]}]),
        ]
    )
    async with mcp_session(monkeypatch) as session:
        preview = await _preview(session, "tag")
        result = _content(await _delete(session, "tag", preview["preview_token"]))
        assert result["status"] == "stale_preview"
        assert result["preview"]["preview_token"] != preview["preview_token"]
        assert result["preview"][collection] == preview[collection]
    assert all(call.request.method == "GET" for call in api.calls)


async def test_new_budget_reference_returns_a_blocked_fresh_preview(
    monkeypatch: pytest.MonkeyPatch, api: respx.MockRouter
) -> None:
    api.get("/tags/42").mock(
        side_effect=[
            httpx.Response(200, json=_TARGET),
            httpx.Response(
                200, json={**_TARGET, "counts": {"entries": 0, "budgets": 1}}
            ),
        ]
    )
    api.get("/entries").respond(200, json=[])
    api.get("/budgets").mock(
        side_effect=[
            httpx.Response(200, json=[]),
            httpx.Response(200, json=[{"id": "b1", "!tags": ["42"]}]),
        ]
    )
    async with mcp_session(monkeypatch) as session:
        preview = await _preview(session, "tag")
        result = _content(await _delete(session, "tag", preview["preview_token"]))
        assert result["status"] == "stale_preview"
        assert result["preview"]["budgets"]["count"] == 1
        assert result["preview"]["blockers"]
    assert all(call.request.method == "GET" for call in api.calls)


async def test_preview_token_binds_target_and_scope(
    monkeypatch: pytest.MonkeyPatch, api: respx.MockRouter
) -> None:
    _reference_routes(api, "tag", [], [])
    _reference_routes(api, "category", [], [])
    api.get("/tags/43").respond(200, json={**_TARGET, "id": "43"})
    async with mcp_session(monkeypatch) as session:
        preview = await _preview(session, "tag")
        for scope, resource_id in [("category", "42"), ("tag", "43")]:
            result = _content(
                await _delete(session, scope, preview["preview_token"], resource_id)
            )
            assert result["status"] == "stale_preview"
            assert result["preview"]["scope"] == scope
            assert result["preview"]["id"] == resource_id
    assert all(call.request.method == "GET" for call in api.calls)


async def test_changed_revision_during_the_impact_scan_returns_a_fresh_preview(
    monkeypatch: pytest.MonkeyPatch, api: respx.MockRouter
) -> None:
    _reference_routes(api, "tag", [], [])
    revised = {**_TARGET, "modified": "2026-12-12T09:00:00Z"}
    api.get("/tags/42").mock(
        side_effect=[
            httpx.Response(200, json=_TARGET),
            httpx.Response(200, json=_TARGET),
            httpx.Response(200, json=revised),
        ]
    )
    async with mcp_session(monkeypatch) as session:
        preview = await _preview(session, "tag")
        result = _content(await _delete(session, "tag", preview["preview_token"]))
        assert result["status"] == "stale_preview"
        assert result["preview"]["target"]["modified"] == revised["modified"]
        assert result["preview"]["preview_token"] != preview["preview_token"]
    assert all(call.request.method == "GET" for call in api.calls)


@pytest.mark.parametrize("status", [404, 410, 200])
async def test_disappeared_target_never_sends_a_delete(
    monkeypatch: pytest.MonkeyPatch, api: respx.MockRouter, status: int
) -> None:
    _reference_routes(api, "tag", [], [])
    missing = httpx.Response(status, json={**_TARGET, "deleted": 1})
    api.get("/tags/42").mock(
        side_effect=[
            httpx.Response(200, json=_TARGET),
            httpx.Response(200, json=_TARGET),
            missing,
        ]
    )
    async with mcp_session(monkeypatch) as session:
        preview = await _preview(session, "tag")
        result = _content(await _delete(session, "tag", preview["preview_token"]))
        assert result["status"] == "stale_preview"
        assert result["preview"] is None
        assert "no longer exists" in result["message"]
    assert all(call.request.method == "GET" for call in api.calls)


@pytest.mark.parametrize("status", [200, 202, 408, 429, 503, None])
async def test_ambiguous_delete_outcome_is_not_retried(
    monkeypatch: pytest.MonkeyPatch, api: respx.MockRouter, status: int | None
) -> None:
    _reference_routes(api, "tag", [], [])
    mutation = api.delete("/tags/42")
    if status is None:
        mutation.mock(side_effect=httpx.ReadTimeout("response lost"))
    else:
        mutation.respond(status)

    async with mcp_session(monkeypatch) as session:
        preview = await _preview(session, "tag")
        result = _content(await _delete(session, "tag", preview["preview_token"]))
        assert result["status"] == "unknown"
        assert "Check Toshl before retrying" in result["message"]
    assert mutation.call_count == 1


@pytest.mark.parametrize("scope", _COLLECTION)
async def test_denied_mutation_reports_provider_scope(
    monkeypatch: pytest.MonkeyPatch, api: respx.MockRouter, scope: str
) -> None:
    _reference_routes(api, scope, [], [])
    collection = _COLLECTION[scope]
    denied = api.delete(f"/{collection}/42").respond(403, text="private diagnostics")
    async with mcp_session(monkeypatch) as session:
        preview = await _preview(session, scope)
        error = _error(await _delete(session, scope, preview["preview_token"]))
        assert f"{collection}:rw" in error
        assert "private diagnostics" not in error
    assert denied.call_count == 1


async def test_used_tag_delete_detaches_tag_in_synthetic_provider(
    monkeypatch: pytest.MonkeyPatch, api: respx.MockRouter
) -> None:
    entry = {
        "id": "expense-1",
        "amount": -3.50,
        "currency": {"code": "EUR", "rate": 1},
        "date": "2026-12-10",
        "desc": "Coffee",
        "account": "11",
        "category": "12",
        "tags": ["42", "tag-to-keep"],
    }
    records = [entry, {**entry, "id": "expense-2", "amount": -7.25}]

    def list_entries(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=records)

    def delete_tag(_request: httpx.Request) -> httpx.Response:
        for record in records:
            record["tags"] = [tag for tag in record["tags"] if tag != "42"]
        return httpx.Response(204)

    api.get("/entries").mock(side_effect=list_entries)
    api.get("/budgets").respond(200, json=[])
    api.get("/tags/42").respond(
        200, json={**_TARGET, "counts": {"entries": 2, "budgets": 0}}
    )
    deletion = api.delete("/tags/42").mock(side_effect=delete_tag)
    async with mcp_session(monkeypatch) as session:
        entry_query = {"from_date": "2026-12-10", "to_date": "2026-12-10"}
        original = _content(await session.call_tool("get_entries", entry_query))[
            "result"
        ]
        preview = await _preview(session, "tag")
        assert preview["entries"]["count"] == 2
        assert "detach" in preview["effect"]
        assert not preview["blockers"]
        result = _content(await _delete(session, "tag", preview["preview_token"]))
        assert result["status"] == "deleted"
        later = _content(await session.call_tool("get_entries", entry_query))["result"]

    assert later == [{**item, "tags": ["tag-to-keep"]} for item in original]
    assert deletion.call_count == 1
    writes = [call.request for call in api.calls if call.request.method != "GET"]
    assert [(req.method, req.url.path) for req in writes] == [("DELETE", "/tags/42")]
