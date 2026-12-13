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
_DATE = "2026-12-10"
_MARKER = "toshl_mcp_create_operation"
_SOURCE = {"account_id": "10", "amount": 10.12, "currency": "EUR"}
_DESTINATION = {"account_id": "11", "amount": 12.34, "currency": "USD"}

SessionFactory = Callable[..., AbstractAsyncContextManager[ClientSession]]


@pytest.fixture
def connect(monkeypatch: pytest.MonkeyPatch) -> SessionFactory:
    @asynccontextmanager
    async def session(*, enable_writes: bool = True) -> AsyncIterator[ClientSession]:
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
                ) as client:
                    yield client
        finally:
            reload(server)

    return session


@pytest.fixture
def api() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=_BASE_URL, assert_all_called=False) as api:
        yield api


@pytest.fixture
def arguments() -> dict[str, Any]:
    return {
        "source": dict(_SOURCE),
        "destination": dict(_DESTINATION),
        "date": _DATE,
        "description": "Move savings",
    }


def _account(account_id: str, currency: str, status: str = "active") -> dict:
    return {
        "id": account_id,
        "name": f"Account {account_id}",
        "balance": 100,
        "currency": {"code": currency},
        "status": status,
    }


def _accounts(api: respx.MockRouter, destination_currency: str = "USD") -> None:
    api.get("/accounts").respond(
        200,
        json=[
            _account("10", "EUR"),
            _account("11", destination_currency),
            _account("12", "USD", "archived"),
        ],
    )
    precision = {"JPY": 0, "XCR": 9}.get(destination_currency, 2)
    api.get("/currencies", params={"currencies": destination_currency}).respond(
        200, json={destination_currency: {"precision": precision}}
    )


def _pair(arguments: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    source = arguments["source"]
    destination = arguments["destination"]
    companion_currency = {"code": source["currency"], "rate": 1}
    if destination["currency"] != source["currency"]:
        companion_currency.update(
            rate=round(source["amount"] / destination["amount"], 10), fixed=True
        )
    source_entry = {
        "id": "21",
        "date": _DATE,
        "account": source["account_id"],
        "amount": -source["amount"],
        "currency": {"code": source["currency"], "rate": 1},
        "transaction": {"id": "22", "account": destination["account_id"]},
    }
    if "description" in arguments:
        source_entry["desc"] = arguments["description"]
    return (
        source_entry,
        {
            "id": "22",
            "date": _DATE,
            "account": destination["account_id"],
            "amount": source["amount"],
            "currency": companion_currency,
            "transaction": {"id": "21", "account": source["account_id"]},
        },
    )


def _result(result: CallToolResult, status: str) -> dict[str, Any]:
    assert not result.isError, result.content
    assert result.structuredContent is not None
    assert result.structuredContent["status"] == status
    return result.structuredContent


def _error(result: CallToolResult) -> str:
    assert result.isError
    return "\n".join(
        item.text for item in result.content if isinstance(item, TextContent)
    )


async def test_transfer_is_hidden_by_default(
    connect: SessionFactory, api: respx.MockRouter, arguments: dict[str, Any]
) -> None:
    async with connect(enable_writes=False) as session:
        assert "create_transfer" not in {
            tool.name for tool in (await session.list_tools()).tools
        }
        result = await session.call_tool("create_transfer", arguments)
    assert "create_transfer" in _error(result)
    assert not api.calls


@pytest.mark.parametrize(
    ("currency", "credit"), [("EUR", 10.12), ("USD", 12.34), ("JPY", 1370)]
)
async def test_transfer_creates_and_verifies_both_entries(
    connect: SessionFactory,
    api: respx.MockRouter,
    arguments: dict[str, Any],
    currency: str,
    credit: float,
) -> None:
    arguments["destination"].update(currency=currency, amount=credit)
    _accounts(api, currency)
    source, destination = _pair(arguments)
    api.get("/entries/21").respond(200, json=source)
    api.get("/entries/22").respond(200, json=destination)
    post = api.post("/entries").respond(201, headers={"Location": "/entries/21"})

    async with connect() as session:
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
        schema = tools["create_transfer"].inputSchema
        assert schema["required"] == ["source", "destination", "date"]
        assert schema["$defs"]["TransferSide"]["required"] == [
            "account_id",
            "amount",
            "currency",
        ]
        result = _result(
            await session.call_tool("create_transfer", arguments), "created"
        )

    assert result["source_entry_id"] == "21"
    assert result["destination_entry_id"] == "22"
    assert result["reconciled"] is False
    assert post.call_count == 1
    expected_currency: dict[str, Any] = {"code": source["currency"]["code"]}
    if currency != "EUR":
        expected_currency.update(
            rate=pytest.approx(-source["amount"] / credit), fixed=True
        )
    assert json.loads(post.calls.last.request.content) == {
        "account": source["account"],
        "amount": source["amount"],
        "currency": {"code": source["currency"]["code"]},
        "date": _DATE,
        "desc": "Move savings",
        "transaction": {
            "account": destination["account"],
            "currency": expected_currency,
        },
        "extra": {_MARKER: result["operation_id"]},
    }
    currency_reads = [("GET", "/currencies")] if currency != "EUR" else []
    assert [(c.request.method, c.request.url.path) for c in api.calls] == [
        ("GET", "/accounts"),
        *currency_reads,
        ("POST", "/entries"),
        ("GET", "/entries/21"),
        ("GET", "/entries/22"),
    ]


@pytest.mark.parametrize(
    ("side", "changes", "message", "reads_accounts"),
    [
        ("source", {"amount": 0}, "greater than 0", False),
        ("source", {"amount": -1}, "greater than 0", False),
        ("source", {"amount": "10"}, "valid number", False),
        ("destination", {"currency": "usd"}, "pattern", False),
        ("destination", {"account_id": "10"}, "different Toshl accounts", False),
        ("destination", {"currency": "EUR"}, "equal source", False),
        ("destination", {"account_id": "12"}, "active Toshl account", True),
        ("source", {"account_id": "99"}, "active Toshl account", True),
        ("source", {"currency": "GBP"}, "source.currency", True),
        ("destination", {"currency": "GBP"}, "destination.currency", True),
    ],
)
async def test_transfer_rejects_invalid_intent_before_post(  # noqa: PLR0913
    connect: SessionFactory,
    api: respx.MockRouter,
    arguments: dict[str, Any],
    side: str,
    changes: dict[str, Any],
    message: str,
    reads_accounts: bool,
) -> None:
    _accounts(api)
    arguments[side].update(changes)
    async with connect() as session:
        result = await session.call_tool("create_transfer", arguments)

    assert message in _error(result)
    assert [call.request.url.path for call in api.calls] == (
        ["/accounts"] if reads_accounts else []
    )


async def test_large_credit_can_be_verified_at_provider_precision(
    connect: SessionFactory, api: respx.MockRouter, arguments: dict[str, Any]
) -> None:
    amount = 100_000_000_000_000
    arguments["source"]["amount"] = amount
    arguments["destination"].update(currency="XCR", amount=amount)
    _accounts(api, "XCR")
    source, destination = _pair(arguments)
    post = api.post("/entries").respond(201, headers={"Location": "/entries/21"})
    api.get("/entries/21").respond(200, json=source)
    api.get("/entries/22").respond(200, json=destination)

    async with connect() as session:
        _result(await session.call_tool("create_transfer", arguments), "created")

    assert post.call_count == 1


async def test_credit_must_fit_the_destination_currency_precision(
    connect: SessionFactory, api: respx.MockRouter, arguments: dict[str, Any]
) -> None:
    arguments["destination"].update(currency="JPY", amount=12.34)
    _accounts(api, "JPY")
    async with connect() as session:
        result = await session.call_tool("create_transfer", arguments)

    assert "destination.amount exceeds" in _error(result)
    assert [call.request.url.path for call in api.calls] == ["/accounts", "/currencies"]


@pytest.mark.parametrize(
    ("changed_side", "changes"),
    [
        ("source", {"amount": 10.12}),
        ("source", {"account": "99"}),
        ("source", {"currency": {"code": "USD"}}),
        ("source", {"currency": {"code": "EUR", "rate": 2}}),
        ("source", {"transaction": {"id": "22", "account": "99"}}),
        ("source", {"desc": "Unexpected description"}),
        ("destination", {"amount": 10.11}),
        ("destination", {"currency": {"code": "USD", "rate": 1, "fixed": False}}),
        ("destination", {"currency": {"code": "EUR", "rate": 1, "fixed": True}}),
        ("destination", {"currency": {"code": "EUR", "rate": 0.8200972447}}),
        ("destination", {"currency": {"code": "EUR", "rate": 0, "fixed": True}}),
        ("destination", {"account": "99"}),
        ("destination", {"transaction": {"id": "99"}}),
        ("destination", {"transaction": {"id": "21", "account": "99"}}),
    ],
)
async def test_transfer_rejects_mismatched_entry_pair(
    connect: SessionFactory,
    api: respx.MockRouter,
    arguments: dict[str, Any],
    changed_side: str,
    changes: dict[str, Any],
) -> None:
    _accounts(api)
    source, destination = _pair(arguments)
    {"source": source, "destination": destination}[changed_side].update(changes)
    post = api.post("/entries").respond(201, headers={"Location": "/entries/21"})
    api.get("/entries/21").respond(200, json=source)
    api.get("/entries/22").respond(200, json=destination)

    async with connect() as session:
        result = _result(
            await session.call_tool("create_transfer", arguments), "partial"
        )

    assert result["source_entry_id"] == "21"
    assert result["destination_entry_id"] == "22"
    assert "before retrying" in result["message"]
    assert post.call_count == 1


@pytest.mark.parametrize(
    ("description", "status"),
    [(None, "created"), ("", "created"), ("Move savings", "partial")],
    ids=["omitted-intent", "explicit-empty", "missing-requested-description"],
)
async def test_transfer_handles_omitted_source_description(
    connect: SessionFactory,
    api: respx.MockRouter,
    arguments: dict[str, Any],
    description: str | None,
    status: str,
) -> None:
    if description is None:
        arguments.pop("description")
    else:
        arguments["description"] = description
    _accounts(api)
    source, destination = _pair(arguments)
    source.pop("desc", None)
    post = api.post("/entries").respond(201, headers={"Location": "/entries/21"})
    api.get("/entries/21").respond(200, json=source)
    companion = api.get("/entries/22").respond(200, json=destination)

    async with connect() as session:
        result = _result(await session.call_tool("create_transfer", arguments), status)

    assert result["source_entry_id"] == "21"
    assert result["destination_entry_id"] == "22"
    assert post.call_count == companion.call_count == 1


async def test_same_currency_credit_requires_unit_rate_when_reported(
    connect: SessionFactory, api: respx.MockRouter, arguments: dict[str, Any]
) -> None:
    arguments["destination"].update(currency="EUR", amount=_SOURCE["amount"])
    _accounts(api, "EUR")
    source, destination = _pair(arguments)
    destination["currency"]["rate"] = 1.37
    post = api.post("/entries").respond(201, headers={"Location": "/entries/21"})
    api.get("/entries/21").respond(200, json=source)
    api.get("/entries/22").respond(200, json=destination)

    async with connect() as session:
        _result(await session.call_tool("create_transfer", arguments), "partial")

    assert post.call_count == 1


@pytest.mark.parametrize("missing", ["link", "destination", "source"])
async def test_transfer_reports_incomplete_readback(
    connect: SessionFactory,
    api: respx.MockRouter,
    arguments: dict[str, Any],
    missing: str,
) -> None:
    _accounts(api)
    source, _destination = _pair(arguments)
    if missing == "link":
        source.pop("transaction")
    post = api.post("/entries").respond(201, headers={"Location": "/entries/21"})
    api.get("/entries/21").respond(404 if missing == "source" else 200, json=source)
    companion = api.get("/entries/22").respond(404)

    async with connect() as session:
        result = _result(
            await session.call_tool("create_transfer", arguments),
            "unknown" if missing == "source" else "partial",
        )

    assert result["source_entry_id"] == "21"
    assert result["destination_entry_id"] == (
        "22" if missing == "destination" else None
    )
    assert "before retrying" in result["message"]
    assert post.call_count == 1
    assert companion.call_count == int(missing == "destination")


@pytest.mark.parametrize("mode", ["pair", "single", "no_marker"])
async def test_lost_transfer_response_reconciles_exact_operation_only(
    connect: SessionFactory,
    api: respx.MockRouter,
    arguments: dict[str, Any],
    mode: str,
) -> None:
    _accounts(api)
    source, destination = _pair(arguments)
    marker: dict[str, Any] = {}

    def lose_response(request: httpx.Request) -> httpx.Response:
        marker.update(json.loads(request.content)["extra"])
        raise httpx.ReadTimeout("response lost", request=request)

    def lookup(_request: httpx.Request) -> httpx.Response:
        candidates = [{**source, "id": "20", "extra": {_MARKER: "other operation"}}]
        if mode != "no_marker":
            candidates.append({**source, "extra": marker})
        return httpx.Response(200, json=candidates)

    if mode == "single":
        source.pop("transaction")
    post = api.post("/entries").mock(side_effect=lose_response)
    first_page = api.get(
        "/entries",
        params={
            "from": _DATE,
            "to": _DATE,
            "accounts": "10",
            "page": "0",
            "per_page": "200",
        },
    ).respond(200, json=[], headers={"Link": '</entries?page=1>; rel="next"'})
    second_page = api.get("/entries", params={"page": "1"}).mock(side_effect=lookup)
    source_read = api.get("/entries/21").respond(200, json=source)
    companion_read = api.get("/entries/22").respond(200, json=destination)

    async with connect() as session:
        result = _result(
            await session.call_tool("create_transfer", arguments),
            {"pair": "created", "single": "partial", "no_marker": "unknown"}[mode],
        )

    assert result["operation_id"] == marker[_MARKER]
    assert result["reconciled"] == (mode != "no_marker")
    assert result["source_entry_id"] == (None if mode == "no_marker" else "21")
    assert result["destination_entry_id"] == ("22" if mode == "pair" else None)
    assert post.call_count == first_page.call_count == second_page.call_count == 1
    assert source_read.called == (mode != "no_marker")
    assert companion_read.called == (mode == "pair")


async def test_rejected_create_transfer_does_not_retry_or_reconcile(
    connect: SessionFactory, api: respx.MockRouter, arguments: dict[str, Any]
) -> None:
    _accounts(api)
    post = api.post("/entries").respond(400, json={"description": "private detail"})
    async with connect() as session:
        result = await session.call_tool("create_transfer", arguments)
    error = _error(result)
    assert "HTTP 400" in error
    assert "private detail" not in error
    assert post.call_count == 1
    assert len(api.calls) == 3
