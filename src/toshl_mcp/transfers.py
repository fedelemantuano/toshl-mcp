from decimal import ROUND_HALF_UP, Context, Decimal, InvalidOperation, localcontext
from typing import Any

import httpx

from toshl_mcp.client import ToshlClient
from toshl_mcp.models import CreateResult, TransferCreateResult, TransferSide
from toshl_mcp.tools import require_active_account, validate_entry_date, write_errors

# Leave room for 15 integer places, currency precision, and intermediate rates.
_DECIMAL_CONTEXT = Context(prec=50)


def companion_id(entry: dict[str, Any]) -> str | None:
    transaction = entry.get("transaction")
    if not isinstance(transaction, dict):
        return None
    companion = transaction.get("id")
    return companion if isinstance(companion, str) and companion else None


def points_to_companion(entry: dict[str, Any], companion: dict[str, Any]) -> bool:
    transaction = entry.get("transaction")
    return (
        isinstance(transaction, dict)
        and transaction.get("id") == companion.get("id")
        and transaction.get("account", companion.get("account"))
        == companion.get("account")
    )


def _matches_entry(
    entry: dict[str, Any],
    side: TransferSide,
    amount: float,
    currency_code: str,
    entry_date: str,
) -> bool:
    currency = entry.get("currency")
    observed_amount = entry.get("amount")
    if not (
        entry.get("deleted", False) is False
        and entry.get("account") == side.account_id
        and entry.get("date") == entry_date
        and type(observed_amount) in (float, int)
        and observed_amount == amount
        and isinstance(currency, dict)
        and currency.get("code") == currency_code
    ):
        return False
    rate = currency.get("rate", 1)
    return currency_code != side.currency or (type(rate) in (float, int) and rate == 1)


def converted_account_amount(
    nominal_amount: float, rate: object, quantum: Decimal
) -> Decimal | None:
    """Compute an Account amount at its currency's Toshl precision."""
    if type(rate) not in (int, float):
        return None
    rate = Decimal(str(rate))
    if not rate.is_finite() or rate <= 0:
        return None
    # Toshl stores the rate as source currency per destination currency.
    try:
        with localcontext(_DECIMAL_CONTEXT):
            return (Decimal(str(nominal_amount)) / rate).quantize(
                quantum, rounding=ROUND_HALF_UP
            )
    except InvalidOperation:
        return None


def _credit_matches(
    nominal_amount: float, rate: object, credit: float, quantum: Decimal
) -> bool:
    return converted_account_amount(nominal_amount, rate, quantum) == Decimal(
        str(credit)
    )


def destination_write_currency(
    source: TransferSide, destination: TransferSide, quantum: Decimal | None
) -> dict[str, Any]:
    """Build the nominal source currency and fixed companion exchange rate."""
    currency: dict[str, Any] = {"code": source.currency}
    if quantum is None:
        return currency

    nominal = Decimal(str(source.amount))
    credit = Decimal(str(destination.amount))
    with localcontext(_DECIMAL_CONTEXT):
        if credit != credit.quantize(quantum):
            raise ValueError("destination.amount exceeds its Toshl currency precision")
        rate = float(nominal / credit)
    if not _credit_matches(source.amount, rate, destination.amount, quantum):
        raise ValueError("The transfer amounts cannot be expressed as a Toshl rate")
    return currency | {"rate": rate, "fixed": True}


async def _read_created_entry(
    client: ToshlClient, entry_id: str
) -> dict[str, Any] | None:
    try:
        return await client.get_entry(entry_id)
    except (httpx.HTTPError, ValueError):
        return None


async def _verify_transfer(  # noqa: PLR0913
    client: ToshlClient,
    attempt: CreateResult,
    source: TransferSide,
    destination: TransferSide,
    entry_date: str,
    quantum: Decimal | None,
    *,
    description: str | None,
) -> TransferCreateResult:
    result = TransferCreateResult(
        status="unknown",
        operation_id=attempt.operation_id,
        source_entry_id=attempt.id,
        reconciled=attempt.reconciled,
        message="The transfer could not be verified. Check Toshl before retrying.",
    )
    if attempt.id is None:
        return result
    source_entry = await _read_created_entry(client, attempt.id)
    if source_entry is None:
        return result

    result.status = "partial"
    result.message = (
        "Toshl returned an entry but the linked transfer did not match or could "
        "not be read in full. Review both accounts in Toshl before retrying."
    )
    companion = companion_id(source_entry)
    if companion is None or companion == attempt.id:
        return result
    result.destination_entry_id = companion
    destination_entry = await _read_created_entry(client, companion)
    if (
        destination_entry is None
        or not points_to_companion(source_entry, destination_entry)
        or not points_to_companion(destination_entry, source_entry)
        or not _matches_entry(
            source_entry, source, -source.amount, source.currency, entry_date
        )
        or not _matches_entry(
            destination_entry,
            destination,
            source.amount,
            source.currency,
            entry_date,
        )
    ):
        return result
    if quantum is not None:
        currency = destination_entry["currency"]
        if currency.get("fixed") is not True or not _credit_matches(
            source.amount, currency.get("rate"), destination.amount, quantum
        ):
            return result
    confirmed_description = source_entry.get("desc")
    if description is not None and description != (
        "" if confirmed_description is None else confirmed_description
    ):
        result.message = (
            "Toshl did not confirm the requested source description. "
            "Review both accounts in Toshl before retrying."
        )
    else:
        result.status = "created"
        result.message = None
    return result


async def create_transfer(
    client: ToshlClient,
    source: TransferSide,
    destination: TransferSide,
    entry_date: str,
    *,
    description: str | None = None,
) -> TransferCreateResult:
    """Create one Toshl Transfer and verify its two linked Entries."""
    client.require_writes()
    validate_entry_date(entry_date)
    if source.account_id == destination.account_id:
        raise ValueError("The source and destination must be different Toshl accounts")
    if source.currency == destination.currency and source.amount != destination.amount:
        raise ValueError(
            "Same-currency transfers require equal source and destination amounts"
        )

    with write_errors():
        accounts = await client.get_accounts()
        for name, side in (("source", source), ("destination", destination)):
            account = require_active_account(
                accounts, side.account_id, parameter=f"{name}.account_id"
            )
            if account.currency.code != side.currency:
                raise ValueError(f"{name}.currency must match its account currency")

        quantum = None
        if source.currency != destination.currency:
            precision = await client.get_currency_precision(destination.currency)
            quantum = Decimal(1).scaleb(-precision)
        currency = destination_write_currency(source, destination, quantum)
        payload: dict[str, Any] = {
            "account": source.account_id,
            "amount": -source.amount,
            "currency": {"code": source.currency},
            "date": entry_date,
            "transaction": {
                "account": destination.account_id,
                "currency": currency,
            },
        }
        if description is not None:
            payload["desc"] = description
        attempt = await client.create_resource(
            "/entries",
            payload,
            lookup_params={
                "from": entry_date,
                "to": entry_date,
                "accounts": source.account_id,
            },
        )
    return await _verify_transfer(
        client,
        attempt,
        source,
        destination,
        entry_date,
        quantum,
        description=description,
    )
