from collections.abc import Generator
from datetime import date
from importlib import reload
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import respx
from mcp.shared.memory import create_connected_server_and_client_session

import toshl_mcp.server as server_module
from toshl_mcp.models import Account, Budget, Category, Currency, Entry, Summary, Tag
from toshl_mcp.server import mcp


def _currency() -> Currency:
    return Currency(code="EUR")


class TestToolRegistration:
    def test_all_tools_registered(self) -> None:
        tool_names = {t.name for t in mcp._tool_manager.list_tools()}
        expected = {
            "get_accounts",
            "get_entries",
            "get_categories",
            "get_tags",
            "get_budgets",
            "get_summary",
        }
        assert expected.issubset(tool_names)

    def test_tool_count(self) -> None:
        tools = mcp._tool_manager.list_tools()
        assert len(tools) >= 6


class TestGetClient:
    def test_raises_when_not_initialized(self) -> None:
        original = server_module._client
        try:
            server_module._client = None
            try:
                server_module._get_client()
                raise AssertionError("Should have raised")
            except RuntimeError as exc:
                assert "not initialized" in str(exc)
        finally:
            server_module._client = original

    def test_returns_client_when_set(self) -> None:
        mock_client = MagicMock()
        original = server_module._client
        try:
            server_module._client = mock_client
            result = server_module._get_client()
            assert result is mock_client
        finally:
            server_module._client = original


class TestLifespan:
    async def test_sets_and_clears_client(self) -> None:
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)

        original = server_module._client
        try:
            with (
                patch("toshl_mcp.server.get_settings", return_value=MagicMock()),
                patch("toshl_mcp.server.ToshlClient", return_value=mock_client),
            ):
                async with server_module._lifespan(MagicMock()):
                    assert server_module._client is mock_client
            assert server_module._client is None
        finally:
            server_module._client = original


class TestServerTools:
    @pytest.fixture(autouse=True)
    def _set_client(self) -> Generator[MagicMock]:
        mock = MagicMock()
        original = server_module._client
        server_module._client = mock
        yield mock
        server_module._client = original

    async def test_get_accounts(self) -> None:
        accounts = [Account(id="1", name="Wallet", balance=100.0, currency=_currency())]
        with patch(
            "toshl_mcp.server.tools.get_accounts", new=AsyncMock(return_value=accounts)
        ):
            result = await server_module.get_accounts()
        assert result == [a.model_dump(mode="json") for a in accounts]

    async def test_get_entries(self) -> None:
        entries = [
            Entry(
                id="1",
                amount=-10.0,
                currency=_currency(),
                date=date(2024, 1, 15),
                account="acc1",
            )
        ]
        with patch(
            "toshl_mcp.server.tools.get_entries", new=AsyncMock(return_value=entries)
        ):
            result = await server_module.get_entries(
                "2024-01-01", "2024-01-31", category="1", tags="2"
            )
        assert result == [e.model_dump(mode="json") for e in entries]

    async def test_get_categories(self) -> None:
        cats = [Category(id="1", name="Food", type="expense")]
        with patch(
            "toshl_mcp.server.tools.get_categories", new=AsyncMock(return_value=cats)
        ):
            result = await server_module.get_categories(type="expense")
        assert result == [c.model_dump(mode="json") for c in cats]

    async def test_get_tags(self) -> None:
        tags = [Tag(id="1", name="Work", type="expense")]
        with patch("toshl_mcp.server.tools.get_tags", new=AsyncMock(return_value=tags)):
            result = await server_module.get_tags()
        assert result == [t.model_dump(mode="json") for t in tags]

    async def test_get_budgets(self) -> None:
        budgets = [
            Budget.model_validate(
                {
                    "id": "1",
                    "name": "Food",
                    "limit": 300.0,
                    "currency": {"code": "EUR", "fixed": False},
                    "from": "2024-01-01",
                    "to": "2024-01-31",
                }
            )
        ]
        with patch(
            "toshl_mcp.server.tools.get_budgets", new=AsyncMock(return_value=budgets)
        ):
            result = await server_module.get_budgets()
        assert result == [b.model_dump(mode="json") for b in budgets]

    async def test_get_summary(self) -> None:
        summary = Summary(
            from_date="2024-01-01",
            to_date="2024-01-31",
            total_expenses=50.0,
            total_income=100.0,
            net=50.0,
            entry_count=2,
            period_days=31,
            avg_daily_expense=1.61,
        )
        mock_get_summary = AsyncMock(return_value=summary)
        with patch("toshl_mcp.server.tools.get_summary", new=mock_get_summary):
            result = await server_module.get_summary(
                "2024-01-01", "2024-01-31", currency="USD"
            )
        assert result == summary.model_dump(mode="json")
        mock_get_summary.assert_awaited_once_with(
            server_module._client,
            "2024-01-01",
            "2024-01-31",
            currency="USD",
        )


class TestMain:
    def test_main_runs_mcp_stdio(self) -> None:
        with patch.object(server_module.mcp, "run") as mock_run:
            server_module.main()
        mock_run.assert_called_once_with(transport="stdio")


@pytest.mark.parametrize(
    ("has_tags", "expected_ids"),
    [
        (False, ["expense", "income"]),
        (True, ["tagged"]),
        (None, ["tagged", "source", "expense", "income", "destination"]),
    ],
)
async def test_get_entries_tag_presence_filter_through_mcp(
    monkeypatch: pytest.MonkeyPatch,
    has_tags: bool | None,
    expected_ids: list[str],
) -> None:
    arguments = {"from_date": "2026-12-01", "to_date": "2026-12-31", "category": "17"}
    params = {
        "from": arguments["from_date"],
        "to": arguments["to_date"],
        "category": "17",
    }
    first_query = httpx.QueryParams({**params, "page": "0", "per_page": "200"})
    next_query = httpx.QueryParams({**params, "page": "1", "per_page": "200"})
    next_url = f"https://api.toshl.com/entries?{next_query}"
    entry = {
        "amount": -5,
        "account": "42",
        "category": "17",
        "currency": {"code": "EUR"},
        "date": "2026-12-12",
    }
    try:
        with (
            monkeypatch.context() as environment,
            respx.mock(base_url="https://api.toshl.com") as api,
        ):
            environment.setenv("TOSHL_ENABLE_WRITES", "false")
            environment.setenv("TOSHL_TOKEN", "synthetic-token")
            reload(server_module)
            first = api.get("/entries", params=first_query).respond(
                200,
                headers={"Link": f'<{next_url}>; rel="next"'},
                json=[
                    {**entry, "id": "tagged", "tags": ["7"]},
                    {
                        **entry,
                        "id": "source",
                        "transaction": {"id": "destination", "account": "43"},
                    },
                ],
            )
            later = api.get("/entries", params=next_query).respond(
                200,
                json=[
                    {**entry, "id": "expense"},
                    {**entry, "id": "income", "amount": 5, "tags": []},
                    {
                        **entry,
                        "id": "destination",
                        "account": "43",
                        "amount": 5,
                        "tags": [],
                        "transaction": {"id": "source", "account": "42"},
                    },
                ],
            )
            async with create_connected_server_and_client_session(
                server_module.mcp
            ) as session:
                registered = {t.name: t for t in (await session.list_tools()).tools}
                tool = registered["get_entries"]
                assert "create_entry" not in registered
                assert tool.annotations is not None and tool.annotations.readOnlyHint
                assert set(tool.inputSchema["required"]) == {"from_date", "to_date"}
                schema = tool.inputSchema["properties"]["has_tags"]
                assert {"type": "boolean"} in schema["anyOf"]
                assert schema["default"] is None
                assert "transfers" in schema["description"]
                tool_args = (
                    arguments
                    if has_tags is None
                    else {**arguments, "has_tags": has_tags}
                )
                result = await session.call_tool("get_entries", tool_args)
            assert first.call_count == later.call_count == 1
            assert [call.request.url.params for call in api.calls] == [
                first_query,
                next_query,
            ]
    finally:
        reload(server_module)

    assert not result.isError and result.structuredContent is not None
    entries = result.structuredContent["result"]
    assert [entry["id"] for entry in entries] == expected_ids
    assert all("transaction" not in entry for entry in entries)
    assert [entry["tags"] for entry in entries] == [
        ["7"] if entry_id == "tagged" else [] for entry_id in expected_ids
    ]
