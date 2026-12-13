import json
from copy import deepcopy
from typing import Any

import httpx
import pytest
import respx
from mcp import ClientSession

from tests.unittests.toshl_mcp.test_create_transfer import (
    SessionFactory,
    _accounts,
    _error,
    _result,
)
from tests.unittests.toshl_mcp.test_create_transfer import api as transfer_api
from tests.unittests.toshl_mcp.test_create_transfer import connect as transfer_connect

api = transfer_api
connect = transfer_connect

_BASE_DATE = "2026-12-10"
_NEW_DATE = "2026-12-11"
_VERSION = "2026-12-12T10:00:00Z"
_NEW_VERSION = "2026-12-12T10:01:00Z"
_SOURCE = "/entries/21"
_DESTINATION = "/entries/22"
_TOOL_NAMES = {"update_transfer", "preview_delete_transfer", "delete_transfer"}


def _entry_pair(
    currency: str, *, recurring: bool = False
) -> tuple[dict[str, Any], dict[str, Any]]:
    base_currency = {"code": "EUR", "rate": 1, "fixed": False}
    credited = dict(base_currency)
    if currency == "USD":
        credited.update(rate=0.8, fixed=True)
    source = {
        "id": "21",
        "account": "10",
        "amount": -1,
        "currency": base_currency,
        "date": _BASE_DATE,
        "desc": "Savings",
        "modified": _VERSION,
        "tags": ["5"],
        "extra": {"opaque": "provider data"},
        "images": [{"id": "attachment", "path": "https://example.test/receipt"}],
        "import": {"connection": "provider-owned"},
        "transaction": {
            "id": "22",
            "account": "11",
            "amount": 1,
            "currency": credited,
        },
    }
    destination = {
        "id": "22",
        "account": "11",
        "amount": 1,
        "currency": credited,
        "date": _BASE_DATE,
        "desc": "Savings",
        "extra": {"retained": "companion data"},
        "modified": _VERSION,
        "transaction": {
            "id": "21",
            "account": "10",
            "amount": -1,
            "currency": base_currency,
        },
    }
    if recurring:
        for index, entry in enumerate((source, destination), start=1):
            entry["repeat"] = {
                "id": str(index),
                "frequency": "monthly",
                "interval": 1,
                "start": _BASE_DATE,
                "iteration": 1,
            }
    return source, destination


def _reads(
    api: respx.MockRouter, source: dict[str, Any], destination: dict[str, Any]
) -> tuple[respx.Route, respx.Route]:
    def response(entry: dict[str, Any]) -> httpx.Response:
        if not entry:
            return httpx.Response(404)
        return httpx.Response(200, json=entry)

    return (
        api.get(_SOURCE).mock(side_effect=lambda request: response(source)),
        api.get(_DESTINATION).mock(side_effect=lambda request: response(destination)),
    )


async def _preview(session: ClientSession, entry_id: str = "22") -> dict[str, Any]:
    result = await session.call_tool("preview_delete_transfer", {"entry_id": entry_id})
    assert not result.isError, result.content
    assert result.structuredContent is not None
    return result.structuredContent


async def test_transfer_management_requires_opt_in(
    connect: SessionFactory, api: respx.MockRouter
) -> None:
    async with connect(enable_writes=False) as session:
        tools = {tool.name for tool in (await session.list_tools()).tools}
        assert not tools.intersection(_TOOL_NAMES)
        for tool in _TOOL_NAMES:
            assert tool in _error(await session.call_tool(tool, {"entry_id": "21"}))
    assert not api.calls


@pytest.mark.parametrize(("currency", "credit"), [("EUR", 2), ("USD", 2.50)])
async def test_update_transfer_sends_one_versioned_put_and_reads_both_entries(
    connect: SessionFactory,
    api: respx.MockRouter,
    currency: str,
    credit: float,
) -> None:
    _accounts(api, currency)
    source, destination = _entry_pair(currency)
    if currency == "USD":
        destination["currency"]["rate"] = 0.7299270073
    source_read, destination_read = _reads(api, source, destination)

    def update(request: httpx.Request) -> httpx.Response:
        values = json.loads(request.content)
        source.update(
            modified=_NEW_VERSION,
            amount=values["amount"],
            desc=values["desc"],
            date=values["date"],
        )
        destination.update(
            modified=_NEW_VERSION,
            amount=-values["amount"],
            desc=values["desc"],
            date=values["date"],
            currency=values["transaction"]["currency"],
        )
        return httpx.Response(200, json=source)

    request = api.put(_SOURCE).mock(side_effect=update)
    async with connect() as session:
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
        assert tools["update_transfer"].inputSchema["required"] == [
            "entry_id",
            "changes",
        ]
        result = _result(
            await session.call_tool(
                "update_transfer",
                {
                    "entry_id": "22",
                    "changes": {
                        "description": "Moved savings",
                        "date": _NEW_DATE,
                        "source_amount": 2,
                        "source_currency": "EUR",
                        "destination_amount": credit,
                        "destination_currency": currency,
                    },
                },
            ),
            "updated",
        )

    assert result["source_entry_id"] == "21"
    assert result["destination_entry_id"] == "22"
    assert result["source"]["id"] == "21"
    assert result["destination"]["id"] == "22"
    assert request.call_count == 1
    assert source_read.call_count == destination_read.call_count == 2
    assert not request.calls.last.request.url.params
    expected_currency: dict[str, Any] = {"code": "EUR"}
    if currency == "USD":
        expected_currency.update(rate=0.8, fixed=True)
    assert json.loads(request.calls.last.request.content) == {
        "account": "10",
        "amount": -2,
        "currency": {"code": "EUR", "rate": 1, "fixed": False},
        "date": _NEW_DATE,
        "desc": "Moved savings",
        "extra": {"opaque": "provider data"},
        "images": [{"id": "attachment"}],
        "modified": _VERSION,
        "tags": ["5"],
        "transaction": {
            "id": "22",
            "account": "11",
            "currency": expected_currency,
        },
    }


@pytest.mark.parametrize(
    ("mode", "status"),
    [
        ("interrupted", "updated"),
        ("interrupted_without_change", "unknown"),
        ("conflict", "conflict"),
        ("one_side", "partial"),
        ("wrong_rate", "partial"),
        ("unreadable_side", "unknown"),
        ("lost_metadata", "partial"),
    ],
)
async def test_update_transfer_verifies_partial_and_uncertain_outcomes(
    connect: SessionFactory, api: respx.MockRouter, mode: str, status: str
) -> None:
    _accounts(api)
    source, destination = _entry_pair("USD")
    _, destination_read = _reads(api, source, destination)

    def update(request: httpx.Request) -> httpx.Response:
        if mode == "conflict":
            source.update(desc="Someone edited it", modified=_NEW_VERSION)
            return httpx.Response(409)
        if mode != "interrupted_without_change":
            source["desc"] = "New description"
            if mode != "one_side":
                destination["desc"] = "New description"
        if mode == "wrong_rate":
            destination["currency"] = {"code": "EUR", "rate": 0.9, "fixed": True}
        if mode == "unreadable_side":
            destination_read.respond(403)
        if mode == "lost_metadata":
            destination.pop("extra")
        if mode.startswith("interrupted"):
            raise httpx.ReadTimeout("response lost", request=request)
        return httpx.Response(200, json=source)

    put = api.put(_SOURCE).mock(side_effect=update)
    async with connect() as session:
        result = _result(
            await session.call_tool(
                "update_transfer",
                {"entry_id": "21", "changes": {"description": "New description"}},
            ),
            status,
        )

    assert result["source_entry_id"] == "21"
    assert result["destination_entry_id"] == "22"
    assert put.call_count == 1
    if mode == "conflict":
        assert result["source"]["desc"] == "Someone edited it"


async def test_metadata_update_reads_exchange_rate_from_destination_entry(
    connect: SessionFactory, api: respx.MockRouter
) -> None:
    _accounts(api)
    source, destination = _entry_pair("USD")
    destination["currency"] = {**destination["currency"], "rate": 0.75}
    _reads(api, source, destination)

    def update(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        source.update(desc=payload["desc"], modified=_NEW_VERSION)
        destination.update(
            desc=payload["desc"],
            currency=payload["transaction"]["currency"],
            modified=_NEW_VERSION,
        )
        return httpx.Response(200, json=source)

    put = api.put(_SOURCE).mock(side_effect=update)
    async with connect() as session:
        result = _result(
            await session.call_tool(
                "update_transfer",
                {"entry_id": "21", "changes": {"description": "New description"}},
            ),
            "updated",
        )

    assert put.call_count == 1
    assert source["transaction"]["currency"]["rate"] == 0.8
    assert result["destination"]["currency"]["rate"] == 0.75


async def test_transfer_occurrence_preserves_existing_fixed_rate_and_uses_one(
    connect: SessionFactory, api: respx.MockRouter
) -> None:
    _accounts(api)
    source, destination = _entry_pair("USD", recurring=True)
    _reads(api, source, destination)
    for entry in (source, destination):
        entry["currency"] = {**entry["currency"], "code": "CAD", "rate": 2.0}
    source["transaction"]["currency"] = deepcopy(destination["currency"])
    destination["transaction"]["currency"] = deepcopy(source["currency"])
    api.get("/currencies", params={"currencies": "EUR"}).respond(
        200, json={"EUR": {"precision": 2}}
    )

    def update(_request: httpx.Request) -> httpx.Response:
        for entry in (source, destination):
            entry.update(desc="", modified=_NEW_VERSION)
        return httpx.Response(200, json=source)

    put = api.put(_SOURCE, params={"update": "one"}).mock(side_effect=update)
    async with connect() as session:
        _result(
            await session.call_tool(
                "update_transfer",
                {"entry_id": "22", "changes": {"description": ""}},
            ),
            "updated",
        )
    payload = json.loads(put.calls.last.request.content)
    assert payload["transaction"]["currency"] == destination["currency"]
    assert payload["currency"] == source["currency"]
    assert payload["repeat"]["iteration"] == 1


@pytest.mark.parametrize(
    ("intent", "message"),
    [
        ({}, "at least one"),
        ({"source_amount": 2}, "both amounts and both currencies"),
        ({"date": "2026-02-30"}, "calendar date"),
        ({"account_id": "13"}, "Extra inputs"),
    ],
)
async def test_invalid_transfer_update_intent_cannot_write(
    connect: SessionFactory,
    api: respx.MockRouter,
    intent: dict[str, Any],
    message: str,
) -> None:
    async with connect() as session:
        result = await session.call_tool(
            "update_transfer", {"entry_id": "21", "changes": intent}
        )
    assert message in _error(result)
    assert not api.calls


async def test_same_description_skips_put(
    connect: SessionFactory, api: respx.MockRouter
) -> None:
    _accounts(api)
    source, destination = _entry_pair("USD")
    _reads(api, source, destination)
    async with connect() as session:
        result = _result(
            await session.call_tool(
                "update_transfer",
                {"entry_id": "21", "changes": {"description": "Savings"}},
            ),
            "unchanged",
        )
    assert result["source_entry_id"] == "21"
    assert result["destination_entry_id"] == "22"
    assert all(call.request.method == "GET" for call in api.calls)


async def test_unequal_nominals_preview_but_do_not_send_metadata_only_put(
    connect: SessionFactory, api: respx.MockRouter
) -> None:
    api.get("/accounts").respond(
        200,
        json=[
            {
                "id": "10",
                "name": "Old",
                "status": "archived",
                "balance": 0,
                "currency": {"code": "EUR"},
            },
            {"id": "11", "name": "New", "balance": 1.25, "currency": {"code": "USD"}},
        ],
    )
    api.get("/currencies", params={"currencies": "USD"}).respond(
        200, json={"USD": {"precision": 2}}
    )
    source, destination = _entry_pair("USD")
    destination.update(amount=1.25, currency={"code": "USD", "rate": 1})
    source["transaction"].update(amount=1.25, currency=destination["currency"])
    _reads(api, source, destination)
    async with connect() as session:
        preview = await _preview(session)
        result = await session.call_tool(
            "update_transfer",
            {"entry_id": "21", "changes": {"description": "New description"}},
        )
    assert preview["source"]["account_amount"] == -1
    assert preview["destination"]["account_amount"] == 1.25
    assert "stored nominal amounts differ" in _error(result)
    assert all(call.request.method == "GET" for call in api.calls)


async def test_native_revaluation_does_not_replace_an_untouched_companion_date(
    connect: SessionFactory, api: respx.MockRouter
) -> None:
    _accounts(api)
    source, destination = _entry_pair("USD")
    destination.update(amount=1.08, currency={"code": "USD", "rate": 1})
    destination["date"] = _NEW_DATE
    _reads(api, source, destination)
    put = api.put(_SOURCE).respond(200, json=source)

    async with connect() as session:
        result = await session.call_tool(
            "update_transfer",
            {
                "entry_id": "21",
                "changes": {
                    "source_amount": 2,
                    "source_currency": "EUR",
                    "destination_amount": 2.5,
                    "destination_currency": "USD",
                },
            },
        )

    assert "companion date" in _error(result)
    assert not put.called


@pytest.mark.parametrize(("currency", "recurring"), [("EUR", True), ("USD", False)])
async def test_preview_then_delete_both_original_linked_entries(
    connect: SessionFactory, api: respx.MockRouter, currency: str, recurring: bool
) -> None:
    _accounts(api, currency)
    source, destination = _entry_pair(currency, recurring=recurring)
    source_read, destination_read = _reads(api, source, destination)

    def remove(_request: httpx.Request) -> httpx.Response:
        source.clear()
        destination["deleted"] = True
        return httpx.Response(204)

    delete = api.delete(_SOURCE).mock(side_effect=remove)
    async with connect() as session:
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
        preview_annotation = tools["preview_delete_transfer"].annotations
        delete_annotation = tools["delete_transfer"].annotations
        assert preview_annotation and preview_annotation.readOnlyHint
        assert delete_annotation and delete_annotation.destructiveHint
        preview = await _preview(session, "22")
        assert not delete.called
        result = _result(
            await session.call_tool(
                "delete_transfer",
                {"entry_id": "21", "preview_token": preview["preview_token"]},
            ),
            "deleted",
        )

    assert preview["scope"] == ("occurrence" if recurring else "transfer")
    assert preview["source"]["account_amount"] == -1
    assert preview["destination"]["account_amount"] == (
        1 if currency == "EUR" else 1.25
    )
    assert preview["destination"]["account_currency"] == currency
    assert result["source_entry_id"] == preview["source"]["id"] == "21"
    assert result["destination_entry_id"] == preview["destination"]["id"] == "22"
    assert result["source_state"] == result["destination_state"] == "absent"
    assert source_read.call_count == destination_read.call_count == 3
    assert delete.call_count == 1
    assert dict(delete.calls.last.request.url.params) == (
        {"delete": "one"} if recurring else {}
    )


@pytest.mark.parametrize("change", ["version", "impact", "relinked", "missing"])
async def test_stale_transfer_preview_requires_fresh_review(
    connect: SessionFactory, api: respx.MockRouter, change: str
) -> None:
    _accounts(api)
    source, destination = _entry_pair("USD")
    _reads(api, source, destination)
    async with connect() as session:
        preview = await _preview(session, "21")
        if change == "version":
            destination["modified"] = _NEW_VERSION
        elif change == "impact":
            destination["currency"] = {"code": "EUR", "rate": 0.5, "fixed": True}
        elif change == "relinked":
            source["transaction"]["id"] = "23"
            api.get("/entries/23").respond(200, json={**destination, "id": "23"})
        else:
            destination.clear()
        result = _result(
            await session.call_tool(
                "delete_transfer",
                {"entry_id": "21", "preview_token": preview["preview_token"]},
            ),
            "stale_preview",
        )

    if change == "missing":
        assert result["preview"] is None
    else:
        latest = result["preview"]
        assert latest["preview_token"] != preview["preview_token"]
        if change == "relinked":
            assert latest["destination"]["id"] == "23"
        if change == "impact":
            assert latest["destination"]["account_amount"] == 2
    assert all(call.request.method == "GET" for call in api.calls)


@pytest.mark.parametrize(
    ("mode", "status", "states"),
    [
        ("partial", "partial", ("absent", "present")),
        ("lost", "deleted", ("absent", "absent")),
        ("unreadable", "unknown", ("absent", "unknown")),
        ("conflict", "conflict", ("present", "present")),
        ("untouched", "unknown", ("present", "present")),
    ],
)
async def test_transfer_delete_evidence_and_no_replay(
    connect: SessionFactory,
    api: respx.MockRouter,
    mode: str,
    status: str,
    states: tuple[str, str],
) -> None:
    _accounts(api)
    source, destination = _entry_pair("USD")
    _, destination_read = _reads(api, source, destination)

    def remove(request: httpx.Request) -> httpx.Response:
        if mode == "conflict":
            return httpx.Response(409)
        if mode != "untouched":
            source.clear()
        if mode == "unreadable":
            destination_read.respond(403)
        if mode == "lost":
            destination.clear()
            raise httpx.ReadTimeout("response lost", request=request)
        return httpx.Response(204)

    delete = api.delete(_SOURCE).mock(side_effect=remove)
    async with connect() as session:
        preview = await _preview(session)
        result = _result(
            await session.call_tool(
                "delete_transfer",
                {"entry_id": "22", "preview_token": preview["preview_token"]},
            ),
            status,
        )
    assert (result["source_state"], result["destination_state"]) == states
    assert delete.call_count == 1
    assert [
        call.request.url.path for call in api.calls if call.request.method == "DELETE"
    ] == [_SOURCE]
