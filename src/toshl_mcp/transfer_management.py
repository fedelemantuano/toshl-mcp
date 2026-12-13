import hmac
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, TypedDict, TypeGuard

import httpx
from pydantic import ValidationError

from toshl_mcp.client import ToshlClient, ToshlResponseError
from toshl_mcp.deletion_preview import sign_delete_preview
from toshl_mcp.models import (
    EntryDeleteDetails,
    TransferDeletePreview,
    TransferDeleteResult,
    TransferDeleteSide,
    TransferEntryState,
    TransferSide,
    TransferUpdate,
    TransferUpdateResult,
)
from toshl_mcp.tools import (
    current_entry_update_fields,
    require_entry_version,
    validate_entry_date,
    write_errors,
)
from toshl_mcp.transfers import (
    companion_id,
    converted_account_amount,
    destination_write_currency,
    points_to_companion,
)

_CONFLICTS = {httpx.codes.CONFLICT, httpx.codes.PRECONDITION_FAILED}
_AMBIGUOUS = {httpx.codes.REQUEST_TIMEOUT, httpx.codes.TOO_MANY_REQUESTS}


class _TransferChangedError(ValueError):
    """The referenced Entries no longer form a complete Transfer."""


class _PairIds(TypedDict):
    source_entry_id: str
    destination_entry_id: str


@dataclass(frozen=True)
class _Pair:
    source: dict[str, Any]
    destination: dict[str, Any]

    @property
    def ids(self) -> _PairIds:
        return {
            "source_entry_id": self.source["id"],
            "destination_entry_id": self.destination["id"],
        }

    @property
    def recurring(self) -> bool:
        return any(entry.get("repeat") is not None for entry in self.entries)

    @property
    def entries(self) -> tuple[dict[str, Any], dict[str, Any]]:
        return self.source, self.destination


def _valid_amount(value: object) -> TypeGuard[int | float]:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 < abs(value) < 10**15
    )


@dataclass(frozen=True)
class _AccountCurrency:
    code: str
    quantum: Decimal | None

    def amount(self, entry: dict[str, Any]) -> Decimal:
        amount = entry.get("amount")
        currency = entry.get("currency")
        if (
            not _valid_amount(amount)
            or not isinstance(currency, dict)
            or not isinstance(currency.get("code"), str)
        ):
            raise ToshlResponseError("Toshl returned an invalid Transfer amount")
        rate = currency.get("rate", 1)
        if currency["code"] == self.code and type(rate) in (int, float) and rate == 1:
            return Decimal(str(amount))
        if currency["code"] != self.code and self.quantum is not None:
            converted = converted_account_amount(
                amount, currency.get("rate"), self.quantum
            )
            if converted is not None:
                return converted
        raise ToshlResponseError("Toshl did not return a usable Transfer exchange rate")


async def _read_pair(client: ToshlClient, entry_id: str) -> _Pair:
    entry = await client.get_entry_if_present(entry_id)
    if entry is None:
        raise _TransferChangedError("The selected Entry no longer exists in Toshl.")
    linked_id = companion_id(entry)
    if linked_id is None or linked_id == entry_id:
        raise _TransferChangedError(
            "The selected Entry has no linked Transfer companion."
        )
    linked = await client.get_entry_if_present(linked_id)
    if linked is None:
        raise _TransferChangedError("The linked Entry no longer exists in Toshl.")
    if not _linked_pair(entry, linked):
        raise _TransferChangedError(
            "The two Entries no longer form a reciprocal Transfer."
        )

    for side in (entry, linked):
        require_entry_version(side)
        EntryDeleteDetails.model_validate(side)
    if entry["amount"] < 0:
        return _Pair(entry, linked)
    return _Pair(linked, entry)


def _linked_pair(first: dict[str, Any], second: dict[str, Any]) -> bool:
    first_amount = first.get("amount")
    second_amount = second.get("amount")
    return (
        _valid_amount(first_amount)
        and _valid_amount(second_amount)
        and (first_amount < 0) != (second_amount < 0)
        and all(
            isinstance(side.get("account"), str) and side["account"]
            for side in (first, second)
        )
        and first["account"] != second["account"]
        and points_to_companion(first, second)
        and points_to_companion(second, first)
    )


async def _account_currencies(
    client: ToshlClient, pair: _Pair
) -> tuple[_AccountCurrency, _AccountCurrency]:
    accounts = {
        account.id: account.currency.code for account in await client.get_accounts()
    }
    source_code = accounts.get(pair.source["account"])
    destination_code = accounts.get(pair.destination["account"])
    if not source_code or not destination_code:
        raise ToshlResponseError("Toshl did not return both Transfer Accounts")
    source_quantum = None
    if pair.source["currency"]["code"] != source_code:
        source_quantum = Decimal(1).scaleb(
            -await client.get_currency_precision(source_code)
        )
    destination_quantum = None
    if (
        source_code != destination_code
        or pair.destination["currency"]["code"] != destination_code
    ):
        precision = await client.get_currency_precision(destination_code)
        destination_quantum = Decimal(1).scaleb(-precision)
    return (
        _AccountCurrency(source_code, source_quantum),
        _AccountCurrency(destination_code, destination_quantum),
    )


def _validate_changes(changes: TransferUpdate) -> None:
    amounts = (
        changes.source_amount,
        changes.source_currency,
        changes.destination_amount,
        changes.destination_currency,
    )
    if any(value is not None for value in amounts) and any(
        value is None for value in amounts
    ):
        raise ValueError(
            "Supply both amounts and both currencies to change Transfer amounts."
        )
    if changes.date is not None:
        validate_entry_date(changes.date)
    elif changes.description is None and changes.source_amount is None:
        raise ValueError("Supply at least one Transfer change.")


def _amount_intent(
    changes: TransferUpdate, pair: _Pair
) -> tuple[TransferSide, TransferSide] | None:
    if changes.source_amount is None:
        return None
    assert changes.source_currency is not None
    assert changes.destination_amount is not None
    assert changes.destination_currency is not None
    return (
        TransferSide(
            account_id=pair.source["account"],
            amount=changes.source_amount,
            currency=changes.source_currency,
        ),
        TransferSide(
            account_id=pair.destination["account"],
            amount=changes.destination_amount,
            currency=changes.destination_currency,
        ),
    )


def _put_payload(
    pair: _Pair,
    expected: _Pair,
) -> dict[str, Any]:
    source = current_entry_update_fields(expected.source)
    destination = current_entry_update_fields(expected.destination)
    transaction = {
        "id": pair.destination["id"],
        "account": pair.destination["account"],
        "currency": destination["currency"],
    }
    if -source["amount"] != destination["amount"]:
        raise ValueError(
            "Toshl may overwrite the companion amount when the stored nominal "
            "amounts differ."
        )
    if (
        -pair.source["amount"] != pair.destination["amount"]
        and source["date"] != destination["date"]
    ):
        raise ValueError(
            "Toshl may overwrite the companion date when revaluing a Transfer "
            "with different stored nominal amounts. Supply a date only if both "
            "Entries should use that date."
        )
    return source | {"transaction": transaction}


def _expected_pair(
    pair: _Pair,
    currencies: tuple[_AccountCurrency, _AccountCurrency],
    changes: TransferUpdate,
) -> _Pair:
    source, destination = (side.copy() for side in pair.entries)
    for side in (source, destination):
        if changes.date is not None:
            side["date"] = changes.date
        if changes.description is not None:
            side["desc"] = changes.description
    current_amounts = tuple(
        currency.amount(side)
        for side, currency in zip(pair.entries, currencies, strict=True)
    )
    intent = _amount_intent(changes, pair)
    if intent is None:
        return _Pair(source, destination)

    debit, credit = intent
    if (debit.currency, credit.currency) != tuple(
        currency.code for currency in currencies
    ):
        raise ValueError(
            "The supplied currencies must match the respective Transfer Accounts."
        )
    if debit.currency == credit.currency and debit.amount != credit.amount:
        raise ValueError(
            "Same-currency transfers require equal source and destination amounts."
        )
    if current_amounts == (-Decimal(str(debit.amount)), Decimal(str(credit.amount))):
        return _Pair(source, destination)

    source.update(amount=-debit.amount)
    if source["currency"]["code"] != debit.currency:
        source["currency"] = {"code": debit.currency}
    destination.update(
        amount=debit.amount,
        currency=destination_write_currency(
            debit,
            credit,
            currencies[1].quantum if debit.currency != credit.currency else None,
        ),
    )
    return _Pair(source, destination)


def _retained_fields(entry: dict[str, Any]) -> dict[str, Any]:
    payload = current_entry_update_fields(entry)
    for key in ("modified", "amount", "currency"):
        payload.pop(key, None)
    if payload.get("desc") in (None, ""):
        payload.pop("desc", None)
    for key in ("tags", "images", "reminders"):
        if payload.get(key) in (None, []):
            payload.pop(key, None)
    return payload


def _side_matches(
    actual: dict[str, Any],
    expected: dict[str, Any],
    currency: _AccountCurrency,
    *,
    preserve_rate: bool,
) -> bool:
    actual_currency = actual["currency"]
    expected_currency = expected["currency"]
    return (
        actual.get("amount") == expected["amount"]
        and actual_currency.get("code") == expected_currency["code"]
        and bool(actual_currency.get("fixed")) == bool(expected_currency.get("fixed"))
        and (
            not preserve_rate
            or actual_currency.get("rate", 1) == expected_currency.get("rate", 1)
        )
        and currency.amount(actual) == currency.amount(expected)
        and _retained_fields(actual) == _retained_fields(expected)
    )


def _details(entry: dict[str, Any] | None) -> EntryDeleteDetails | None:
    if entry is None:
        return None
    try:
        return EntryDeleteDetails.model_validate(entry)
    except ValidationError:
        return None


async def _entry_evidence(
    client: ToshlClient, entry_id: str
) -> tuple[TransferEntryState, dict[str, Any] | None]:
    try:
        entry = await client.get_entry_if_present(entry_id)
    except (httpx.HTTPError, ValueError):
        return "unknown", None
    return ("present", entry) if entry is not None else ("absent", None)


async def _review_update(
    client: ToshlClient,
    before: _Pair,
    expected: _Pair,
    currencies: tuple[_AccountCurrency, _AccountCurrency],
    submission: Literal["acknowledged", "conflict", "uncertain"],
) -> TransferUpdateResult:
    source_state, source = await _entry_evidence(client, before.source["id"])
    destination_state, destination = await _entry_evidence(
        client, before.destination["id"]
    )
    result = TransferUpdateResult(
        status="unknown",
        **before.ids,
        source=_details(source),
        destination=_details(destination),
        message="The update could not be verified. Check both Entries before retrying.",
    )
    if submission == "conflict":
        result.status = "conflict"
        result.message = (
            "Toshl found a concurrent change. Review both Entries before retrying."
        )
        return result
    if "unknown" in (source_state, destination_state):
        return result
    if (source is not None and result.source is None) or (
        destination is not None and result.destination is None
    ):
        return result

    try:
        matched = (
            source is not None
            and destination is not None
            and _linked_pair(source, destination)
            and _side_matches(
                source,
                expected.source,
                currencies[0],
                preserve_rate=expected.source["currency"] == before.source["currency"],
            )
            and _side_matches(
                destination,
                expected.destination,
                currencies[1],
                preserve_rate=(
                    expected.destination["currency"] == before.destination["currency"]
                ),
            )
        )
    except (KeyError, TypeError, ToshlResponseError):
        return result
    if matched:
        result.status = "updated"
        result.message = None
    elif submission == "acknowledged" or (source, destination) != before.entries:
        result.status = "partial"
        result.message = (
            "The Entries differ from the expected update. Review both before retrying."
        )
    return result


async def _submit_update(
    client: ToshlClient, pair: _Pair, payload: dict[str, Any]
) -> Literal["acknowledged", "conflict", "uncertain"]:
    try:
        await client.update_entry(pair.source["id"], payload, recurring=pair.recurring)
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in _CONFLICTS | {httpx.codes.NOT_FOUND, httpx.codes.GONE}:
            return "conflict"
        if httpx.codes.is_client_error(status) and status not in _AMBIGUOUS:
            raise
    except (httpx.RequestError, ValueError):
        pass
    else:
        return "acknowledged"
    return "uncertain"


async def update_transfer(
    client: ToshlClient, entry_id: str, changes: TransferUpdate
) -> TransferUpdateResult:
    """Update through the source Entry and verify both Entries by ID."""
    client.require_writes()
    _validate_changes(changes)
    with write_errors():
        pair = await _read_pair(client, entry_id)
        currencies = await _account_currencies(client, pair)
        expected = _expected_pair(pair, currencies, changes)
        if all(
            _side_matches(current, proposed, currency, preserve_rate=True)
            for current, proposed, currency in zip(
                pair.entries, expected.entries, currencies, strict=True
            )
        ):
            return TransferUpdateResult(status="unchanged", **pair.ids)
        payload = _put_payload(pair, expected)
        submission = await _submit_update(client, pair, payload)
        return await _review_update(client, pair, expected, currencies, submission)


async def _build_preview(client: ToshlClient, pair: _Pair) -> TransferDeletePreview:
    currencies = await _account_currencies(client, pair)
    source, destination = (
        TransferDeleteSide.model_validate(
            entry
            | {
                "account_amount": float(currency.amount(entry)),
                "account_currency": currency.code,
            }
        )
        for entry, currency in zip(pair.entries, currencies, strict=True)
    )
    scope: Literal["transfer", "occurrence"] = (
        "occurrence" if pair.recurring else "transfer"
    )
    return TransferDeletePreview(
        scope=scope,
        source=source,
        destination=destination,
        preview_token=sign_delete_preview(
            "delete_transfer",
            scope,
            pair.entries,
            [source.model_dump(mode="json"), destination.model_dump(mode="json")],
        ),
    )


async def preview_delete_transfer(
    client: ToshlClient, entry_id: str
) -> TransferDeletePreview:
    """Read both Entries and their actual Account amounts for confirmation."""
    client.require_writes()
    with write_errors():
        return await _build_preview(client, await _read_pair(client, entry_id))


async def _submit_delete(client: ToshlClient, pair: _Pair) -> bool:
    """Return whether Toshl reported a conflict, allowing exact-ID readback."""
    try:
        await client.delete_entry(pair.source["id"], single_occurrence=pair.recurring)
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in _CONFLICTS:
            return True
        if status not in {httpx.codes.NOT_FOUND, httpx.codes.GONE}:
            raise
    except ToshlResponseError:
        pass
    return False


async def _review_delete(
    client: ToshlClient, pair: _Pair, *, conflict: bool
) -> TransferDeleteResult:
    source_state, _ = await _entry_evidence(client, pair.source["id"])
    destination_state, _ = await _entry_evidence(client, pair.destination["id"])
    states = (source_state, destination_state)
    result = TransferDeleteResult(
        status="unknown",
        **pair.ids,
        source_state=source_state,
        destination_state=destination_state,
        message=(
            "The deletion could not be verified. Check both Entries before retrying."
        ),
    )
    if states == ("absent", "absent"):
        result.status = "deleted"
        result.message = None
    elif "unknown" not in states and "absent" in states:
        result.status = "partial"
        result.message = (
            "One Entry disappeared and the other remains. Check Toshl before retrying."
        )
    elif conflict and states == ("present", "present"):
        result.status = "conflict"
        result.message = (
            "Toshl found a concurrent change. Request and review a new preview."
        )
    return result


async def delete_transfer(
    client: ToshlClient, entry_id: str, preview_token: str
) -> TransferDeleteResult:
    """Recheck the reviewed pair, delete once and verify both exact IDs."""
    client.require_writes()
    with write_errors():
        try:
            pair = await _read_pair(client, entry_id)
            preview = await _build_preview(client, pair)
        except _TransferChangedError as exc:
            return TransferDeleteResult(status="stale_preview", message=str(exc))
        if not hmac.compare_digest(preview.preview_token, preview_token):
            return TransferDeleteResult(
                status="stale_preview",
                **pair.ids,
                preview=preview,
                message="Review and confirm the current Transfer preview.",
            )
        conflict = await _submit_delete(client, pair)
        return await _review_delete(client, pair, conflict=conflict)
