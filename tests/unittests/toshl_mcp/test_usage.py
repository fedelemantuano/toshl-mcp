from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib import reload
from typing import Any

import pytest
import respx
from mcp import ClientSession
from mcp.shared.memory import create_connected_server_and_client_session

import toshl_mcp.server as server_module
from toshl_mcp.client import ToshlClient
from toshl_mcp.config import Settings
from toshl_mcp.usage import get_classification_usage


@asynccontextmanager
async def _read_only_session(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[ClientSession, respx.MockRouter]]:
    try:
        with (
            monkeypatch.context() as environment,
            respx.mock(base_url="https://api.toshl.com") as api,
        ):
            environment.delenv("TOSHL_ENABLE_WRITES", raising=False)
            environment.setenv("TOSHL_TOKEN", "synthetic-token")
            reload(server_module)
            async with create_connected_server_and_client_session(
                server_module.mcp
            ) as session:
                yield session, api
    finally:
        reload(server_module)


def _records(
    api: respx.MockRouter,
    path: str,
    *,
    page: int = 0,
    links: dict[str, int] | None = None,
    records: list[dict[str, Any]] | None = None,
) -> None:
    params = {"page": str(page), "per_page": "200"}
    if page == 0 and path != "/tags":
        params["expand"] = "false"
    link_header = ", ".join(
        f'<{path}?page={number}&per_page=200>; rel="{relation}"'
        for relation, number in (links or {}).items()
    )
    api.get(path, params=params).respond(
        200,
        headers={"Link": link_header} if links else None,
        json=records if records is not None else [],
    )


async def _usage(
    session: ClientSession, tag_id: str | None = None
) -> list[dict[str, Any]]:
    result = await session.call_tool(
        "get_tag_usage", {} if tag_id is None else {"tag_id": tag_id}
    )
    assert not result.isError and result.structuredContent is not None
    return result.structuredContent["result"]


async def test_lists_tag_usage_with_one_date_unfiltered_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _read_only_session(monkeypatch) as (session, api):
        registered = {tool.name: tool for tool in (await session.list_tools()).tools}
        tool = registered["get_tag_usage"]
        assert tool.annotations is not None and tool.annotations.readOnlyHint
        assert "create_entry" not in registered
        _records(
            api,
            "/tags",
            links={"next": 1},
            records=[
                {"id": "1", "name": "Old", "counts": {"entries": 2, "budgets": 0}},
                {"id": "2", "name": "Budget", "counts": {"entries": 0, "budgets": 2}},
            ],
        )
        _records(
            api,
            "/tags",
            page=1,
            records=[
                {"id": "3", "name": "Empty", "counts": {"entries": 0, "budgets": 0}},
                {"id": "4", "name": "Missing counters", "count": 0},
                {"id": "5", "name": "Deleted", "deleted": True},
            ],
        )
        _records(api, "/entries", links={"next": 1}, records=[{"id": "untagged"}])
        _records(
            api,
            "/entries",
            page=1,
            records=[
                {"id": "old-entry", "date": "2012-01-01", "tags": ["1"]},
                {"id": "transfer-side", "transaction": {"id": "other"}, "tags": ["1"]},
                {"id": "tombstone", "tags": ["3"], "deleted": True},
            ],
        )
        _records(
            api,
            "/budgets",
            links={"next": 1},
            records=[{"id": "included", "tags": ["2"], "!tags": ["2"]}],
        )
        _records(
            api,
            "/budgets",
            page=1,
            records=[
                {"id": "excluded", "status": "archived", "!tags": ["2"]},
                {"id": "tombstone", "tags": ["3"], "deleted": True},
            ],
        )

        result = await _usage(session)
        assert [call.request.url.path for call in api.calls] == [
            "/tags",
            "/tags",
            "/entries",
            "/entries",
            "/budgets",
            "/budgets",
        ]
        for call in api.calls:
            assert call.request.method == "GET"
            assert set(call.request.url.params) <= {"page", "per_page", "expand"}

    assert [
        (r["tag_id"], r["tag_name"], r["status"], r["verified"]) for r in result
    ] == [
        ("1", "Old", "used", True),
        ("2", "Budget", "used", True),
        ("3", "Empty", "unused", True),
        ("4", "Missing counters", "unknown", False),
    ]
    assert [(r["entries"]["count"], r["budgets"]["count"]) for r in result] == [
        (2, 0),
        (0, 2),
        (0, 0),
        (None, None),
    ]
    assert "did not provide an Entry usage counter" in result[-1]["entries"]["reason"]
    assert "did not provide a Budget usage counter" in result[-1]["budgets"]["reason"]
    assert all(set(r["entries"]) == {"count", "verified", "reason"} for r in result)


@pytest.mark.parametrize(
    "failure",
    [
        "failed_page",
        "full_terminal_page",
        "lost_next_link",
        "skipped_page",
        "counter_mismatch",
    ],
)
async def test_incomplete_entries_never_report_verified_zero(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    async with _read_only_session(monkeypatch) as (session, api):
        counts = {"entries": int(failure == "counter_mismatch"), "budgets": 0}
        api.get("/tags/1").respond(
            200, json={"id": "1", "name": "Coffee", "counts": counts}
        )
        _records(api, "/budgets")
        if failure == "failed_page":
            _records(api, "/entries", links={"next": 1})
            api.get("/entries", params={"page": "1", "per_page": "200"}).respond(403)
        elif failure == "full_terminal_page":
            _records(api, "/entries", records=[{"id": str(i)} for i in range(200)])
        elif failure == "lost_next_link":
            _records(api, "/entries", links={"next": 1, "last": 2})
            _records(api, "/entries", page=1)
        elif failure == "skipped_page":
            _records(api, "/entries", links={"next": 2})
        else:
            _records(api, "/entries")

        (result,) = await _usage(session, "1")

    assert result["status"] == "unknown"
    assert result["verified"] is False
    assert result["entries"]["count"] is None
    assert result["entries"]["verified"] is False
    assert result["entries"]["reason"]
    assert result["budgets"] == {"count": 0, "verified": True, "reason": None}


@pytest.mark.parametrize(
    ("counts", "entries", "expected_status", "expected_count"),
    [
        ({"budgets": 0}, [], "unknown", None),
        ({"entries": False, "budgets": 0}, [], "unknown", None),
        ({"entries": "0", "budgets": 0}, [], "unknown", None),
        ({"entries": -1, "budgets": 0}, [], "unknown", None),
        ({"budgets": 0}, [{"id": "e1", "tags": ["1"]}], "used", 1),
    ],
)
async def test_invalid_entry_counter_keeps_usage_unverified(
    monkeypatch: pytest.MonkeyPatch,
    counts: dict[str, Any],
    entries: list[dict[str, Any]],
    expected_status: str,
    expected_count: int | None,
) -> None:
    async with _read_only_session(monkeypatch) as (session, api):
        api.get("/tags/1").respond(
            200, json={"id": "1", "name": "Coffee", "counts": counts}
        )
        _records(api, "/entries", records=entries)
        _records(api, "/budgets")
        (result,) = await _usage(session, "1")

    assert result["status"] == expected_status
    assert result["verified"] is False
    assert result["entries"] == {
        "count": expected_count,
        "verified": False,
        "reason": "Toshl did not provide an Entry usage counter.",
    }
    assert result["budgets"] == {"count": 0, "verified": True, "reason": None}


async def test_known_usage_preserves_failed_budget_coverage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _read_only_session(monkeypatch) as (session, api):
        counts = {"entries": 0, "budgets": 1}
        api.get("/tags/1").respond(
            200, json={"id": "1", "name": "Coffee", "counts": counts}
        )
        _records(api, "/entries")
        _records(
            api, "/budgets", links={"next": 1}, records=[{"id": "b1", "!tags": ["1"]}]
        )
        api.get("/budgets", params={"page": "1", "per_page": "200"}).respond(403)
        (result,) = await _usage(session, "1")

    assert result["status"] == "used"
    assert result["verified"] is False
    assert result["budgets"] == {
        "count": 1,
        "verified": False,
        "reason": "Toshl list request failed (HTTP 403).",
    }


async def test_category_usage_preserves_sorted_matching_ids() -> None:
    with respx.mock(base_url="https://api.toshl.com") as api:
        api.get("/categories/1").respond(
            200, json={"id": "1", "counts": {"entries": 2, "budgets": 1}}
        )
        _records(
            api,
            "/entries",
            records=[
                {"id": "entry-z", "category": "1"},
                {"id": "entry-a", "category": "1"},
                {"id": "other", "category": "2"},
            ],
        )
        _records(
            api,
            "/budgets",
            records=[{"id": "excluded", "!categories": ["1"], "tags": ["unrelated"]}],
        )

        async with ToshlClient(Settings(toshl_token="synthetic-token")) as client:
            result = await get_classification_usage(client, "categories", "1")

    assert result.verified
    assert result.entries.ids == ("entry-a", "entry-z")
    assert result.budgets.ids == ("excluded",)
