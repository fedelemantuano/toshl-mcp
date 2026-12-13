import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from json import JSONDecodeError
from typing import Any

import httpx
from pydantic import ValidationError

from toshl_mcp.client import ToshlClient, ToshlResponseError
from toshl_mcp.models import (
    Account,
    Budget,
    Category,
    CreateResult,
    Entry,
    EntryCreate,
    EntryKind,
    EntryUpdate,
    EntryUpdateResult,
    Summary,
    Tag,
)

logger = logging.getLogger(__name__)

_ENTRY_UPDATE_FIELDS = {
    "account",
    "amount",
    "category",
    "completed",
    "currency",
    "date",
    "desc",
    "extra",
    "images",
    "location",
    "modified",
    "reminders",
    "repeat",
    "tags",
    "time",
}
_ENTRY_UPDATE_MEMBERS = {
    "currency": {"code", "rate", "main_rate", "fixed"},
    "location": {"id", "venue_id", "latitude", "longitude"},
    "repeat": {
        "id",
        "start",
        "end",
        "frequency",
        "interval",
        "count",
        "byday",
        "bymonthday",
        "bysetpos",
        "iteration",
    },
}
_ENTRY_UPDATE_LIST_MEMBERS = {
    "images": {"id"},
    "reminders": {"period", "number", "at"},
}


async def get_accounts(client: ToshlClient) -> list[Account]:
    """Return all accounts including their current balances."""
    logger.info("Tool: get_accounts")
    result = await client.get_accounts()
    logger.info("Tool: get_accounts returned %d accounts", len(result))
    return result


async def get_entries(  # noqa: PLR0913
    client: ToshlClient,
    from_date: str,
    to_date: str,
    *,
    category: str | None = None,
    tags: str | None = None,
    has_tags: bool | None = None,
) -> list[Entry]:
    """Return transactions in the given date range with optional filters.

    Args:
        client: Authenticated Toshl API client.
        from_date: Start date in YYYY-MM-DD format (inclusive).
        to_date: End date in YYYY-MM-DD format (inclusive).
        category: Filter by category ID.
        tags: Filter by tag IDs, comma-separated.
        has_tags: Select expenses and income with or without tags.
    """
    logger.info(
        "Tool: get_entries from=%s to=%s category=%s tags=%s",
        from_date,
        to_date,
        category,
        tags,
    )
    result = await client.get_entries(
        from_date, to_date, category=category, tags=tags, has_tags=has_tags
    )
    logger.info("Tool: get_entries returned %d entries", len(result))
    return result


@contextmanager
def write_errors() -> Iterator[None]:
    """Explain API errors without exposing provider response bodies."""
    try:
        yield
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        resource = exc.request.url.path.strip("/").split("/", 1)[0]
        if status == httpx.codes.UNAUTHORIZED:
            raise ValueError(
                "Toshl rejected authentication. Check TOSHL_TOKEN."
            ) from None
        if status == httpx.codes.FORBIDDEN:
            scope = "entries" if resource == "currencies" else resource
            access = "r" if exc.request.method == "GET" else "rw"
            raise ValueError(
                "Toshl denied access. Check that the personal token grants "
                f"{scope}:{access}."
            ) from None
        raise ValueError(
            f"Toshl rejected the {resource} request (HTTP {status})."
        ) from None
    except httpx.TransportError:
        raise ValueError("Could not reach Toshl to validate the write.") from None
    except (JSONDecodeError, UnicodeError, ValidationError, ToshlResponseError):
        raise ValueError(
            "Toshl returned an invalid response while validating the write."
        ) from None


def require_active_account(
    accounts: list[Account], account_id: str, *, parameter: str = "account_id"
) -> Account:
    account = next((item for item in accounts if item.id == account_id), None)
    if account is None or account.status != "active":
        raise ValueError(f"{parameter} must identify an active Toshl account")
    return account


async def validate_entry_account(
    client: ToshlClient,
    account_id: str,
    currency: str,
    *,
    accounts: list[Account] | None = None,
) -> Account:
    if accounts is None:
        accounts = await client.get_accounts()
    account = require_active_account(accounts, account_id)
    if account.currency.code != currency and not await client.supports_currency(
        currency
    ):
        raise ValueError("currency must be a code supported by Toshl")
    return account


async def validate_category(
    client: ToshlClient, category_id: str, kind: EntryKind
) -> None:
    categories = await client.get_categories()
    category = next((item for item in categories if item.id == category_id), None)
    if category is None or category.deleted:
        raise ValueError("category_id must identify an existing Toshl category")
    if category.type != kind:
        raise ValueError(f"category_id must identify an {kind} category")


async def validate_tags(
    client: ToshlClient, tag_ids: list[str], kind: EntryKind
) -> None:
    tags = {tag.id: tag for tag in await client.get_tags() if not tag.deleted}
    for tag_id in tag_ids:
        tag = tags.get(tag_id)
        if tag is None:
            raise ValueError(f"Tag {tag_id} does not identify an existing Toshl tag")
        if tag.type != kind:
            raise ValueError(f"Tag {tag_id} must be an {kind} tag")


def validate_entry_date(entry_date: str) -> None:
    try:
        date.fromisoformat(entry_date)
    except ValueError:
        raise ValueError(
            "date must be a valid calendar date in YYYY-MM-DD format"
        ) from None


async def create_entry(client: ToshlClient, entry: EntryCreate) -> CreateResult:
    """Validate references and submit a single Toshl Expense or Income."""
    client.require_writes()
    validate_entry_date(entry.date)

    with write_errors():
        await validate_entry_account(client, entry.account_id, entry.currency)
        await validate_category(client, entry.category_id, entry.kind)
        if entry.tag_ids:
            await validate_tags(client, entry.tag_ids, entry.kind)

        payload: dict[str, Any] = {
            "amount": -entry.amount if entry.kind == "expense" else entry.amount,
            "currency": {"code": entry.currency},
            "date": entry.date,
            "account": entry.account_id,
            "category": entry.category_id,
        }
        if entry.tag_ids is not None:
            payload["tags"] = entry.tag_ids
        if entry.description is not None:
            payload["desc"] = entry.description
        return await client.create_resource(
            "/entries",
            payload,
            lookup_params={
                "from": entry.date,
                "to": entry.date,
                "accounts": entry.account_id,
                "type": entry.kind,
            },
        )


def _validate_update_intent(changes: EntryUpdate) -> None:
    if changes.date is not None:
        validate_entry_date(changes.date)
    if not changes.model_dump(exclude_none=True, exclude_defaults=True):
        raise ValueError("Supply at least one Entry change")
    if changes.clear_tags and (changes.add_tag_ids or changes.remove_tag_ids):
        raise ValueError("clear_tags must be used on its own for tag changes")
    if set(changes.add_tag_ids or ()).intersection(changes.remove_tag_ids or ()):
        raise ValueError("A tag cannot be added and removed in the same update")


def _entry_patch(entry: Entry, changes: EntryUpdate) -> dict[str, Any]:
    patch: dict[str, Any] = {
        key: value
        for key, value in {
            "date": changes.date,
            "desc": changes.description,
            "account": changes.account_id,
            "category": changes.category_id,
        }.items()
        if value is not None
    }
    if changes.amount is not None:
        patch["amount"] = -changes.amount if entry.amount < 0 else changes.amount
    if changes.currency is not None and changes.currency != entry.currency.code:
        patch["currency"] = {"code": changes.currency}
    if changes.clear_tags and entry.tags:
        patch["tags"] = []
    elif changes.add_tag_ids or changes.remove_tag_ids:
        remove = set(changes.remove_tag_ids or ())
        retained = [tag for tag in entry.tags if tag not in remove]
        tags = list(dict.fromkeys(retained + (changes.add_tag_ids or [])))
        if tags != entry.tags:
            patch["tags"] = tags
    return patch


def _project_object(data: Any, keys: set[str]) -> dict[str, Any] | None:
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ToshlResponseError("Toshl returned an invalid Entry object")
    return {key: value for key, value in data.items() if key in keys}


def current_entry_update_fields(current: dict[str, Any]) -> dict[str, Any]:
    """Project the current Entry's writable data onto a PUT payload."""
    # Toshl clears omitted writable fields. Keep their provider values, and
    # leave import provenance and response-only fields under Toshl's control.
    payload = {
        key: value for key, value in current.items() if key in _ENTRY_UPDATE_FIELDS
    }
    for key, members in _ENTRY_UPDATE_MEMBERS.items():
        if key in payload:
            payload[key] = _project_object(payload[key], members)
    for key, members in _ENTRY_UPDATE_LIST_MEMBERS.items():
        if key in payload and payload[key] is not None:
            if not isinstance(payload[key], list):
                raise ToshlResponseError("Toshl returned an invalid Entry list")
            payload[key] = [_project_object(item, members) for item in payload[key]]
    return payload


def require_entry_version(current: dict[str, Any]) -> None:
    """Require the Toshl version used in an Entry write or impact preview."""
    modified = current.get("modified")
    if not isinstance(modified, str) or not modified.strip():
        raise ToshlResponseError("Toshl did not return an Entry version")


async def _entry_update_payload(
    client: ToshlClient, current: dict[str, Any], changes: EntryUpdate
) -> tuple[dict[str, Any], dict[str, Any]]:
    if current.get("transaction") is not None:
        raise ValueError("Use the dedicated transfer workflow to edit this Entry")
    if current.get("deleted"):
        raise ValueError("The Toshl Entry was deleted")
    require_entry_version(current)

    entry = Entry.model_validate(current)
    kind: EntryKind = "expense" if entry.amount < 0 else "income"
    patch = _entry_patch(entry, changes)
    if changes.category_id is not None:
        await validate_category(client, changes.category_id, kind)
    if changes.add_tag_ids:
        await validate_tags(client, changes.add_tag_ids, kind)
    if not (changes.category_id or entry.category):
        raise ValueError("Supply a category_id for this uncategorized Entry")

    payload = current_entry_update_fields(current)
    if changes.account_id is not None or changes.currency is not None:
        accounts = await client.get_accounts()
        account = await validate_entry_account(
            client,
            changes.account_id or entry.account,
            changes.currency or entry.currency.code,
            accounts=accounts,
        )
        source = next((item for item in accounts if item.id == entry.account), None)
        if (
            "currency" not in patch
            and account.id != entry.account
            and (source is None or account.currency.code != source.currency.code)
        ):
            # The stored account exchange rate is tied to the old currency pair.
            patch["currency"] = _project_object(
                payload["currency"], {"code", "main_rate"}
            )
    return payload | patch, patch


async def _entry_update_conflict(
    client: ToshlClient,
    entry_id: str,
    previous: dict[str, Any],
    patch: dict[str, Any],
) -> EntryUpdateResult:
    try:
        current = await client.get_entry(entry_id)
    except (httpx.HTTPError, ValueError):
        current = None

    changed_fields = set(patch)
    if current is not None:
        changed_fields.update(
            field
            for field in previous.keys() | current.keys()
            if previous.get(field) != current.get(field)
        )
    comparisons = {}
    for field in sorted(changed_fields):
        comparison = {
            "before": previous.get(field),
            "proposed": patch.get(field, previous.get(field)),
        }
        if current is not None:
            comparison["current"] = current.get(field)
        comparisons[field] = comparison
    message = "Toshl found a concurrent change. Review the differences before retrying."
    if current is None:
        message = "Toshl found a concurrent change. The latest Entry could not be read."
    return EntryUpdateResult(
        status="conflict", id=entry_id, changes=comparisons, message=message
    )


def _entry_update_matches(updated: dict[str, Any], patch: dict[str, Any]) -> bool:
    if updated.get("deleted") or updated.get("transaction") is not None:
        return False

    # Check the resource shape before interpreting omitted optional fields.
    entry = Entry.model_validate(updated)
    amount = updated["amount"]
    observed: dict[str, Any] = {
        "account": entry.account,
        "amount": entry.amount if type(amount) in (int, float) else None,
        "category": entry.category,
        "currency": entry.currency.code,
        "date": entry.date.isoformat(),
        "desc": entry.desc if entry.desc is not None else "",
        "tags": set(entry.tags),
    }
    expected = patch.copy()
    if "currency" in expected:
        expected["currency"] = expected["currency"]["code"]
    if "tags" in expected:
        expected["tags"] = set(expected["tags"])
    return all(observed[key] == value for key, value in expected.items())


async def _submit_entry_update(
    client: ToshlClient,
    entry_id: str,
    current: dict[str, Any],
    payload: dict[str, Any],
    patch: dict[str, Any],
) -> EntryUpdateResult:
    try:
        updated = await client.update_entry(
            entry_id, payload, recurring=current.get("repeat") is not None
        )
        if _entry_update_matches(updated, patch):
            return EntryUpdateResult(status="updated", id=entry_id)
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status == httpx.codes.CONFLICT:
            return await _entry_update_conflict(client, entry_id, current, patch)
        if httpx.codes.is_client_error(status) and status not in {
            httpx.codes.REQUEST_TIMEOUT,
            httpx.codes.TOO_MANY_REQUESTS,
        }:
            raise
    except (httpx.RequestError, ValueError):
        pass

    return EntryUpdateResult(
        status="unknown",
        id=entry_id,
        message="Toshl may have updated the Entry. Check Toshl before retrying.",
    )


async def update_entry(
    client: ToshlClient, entry_id: str, changes: EntryUpdate
) -> EntryUpdateResult:
    """Apply partial intent to the current Toshl Entry version in one PUT."""
    client.require_writes()
    _validate_update_intent(changes)
    with write_errors():
        current = await client.get_entry(entry_id)
        payload, patch = await _entry_update_payload(client, current, changes)
        if all(current.get(key) == value for key, value in patch.items()):
            return EntryUpdateResult(status="unchanged", id=entry_id)
        return await _submit_entry_update(client, entry_id, current, payload, patch)


async def get_categories(
    client: ToshlClient, *, type: str | None = None
) -> list[Category]:
    """Return all categories, optionally filtered to 'expense' or 'income'."""
    logger.info("Tool: get_categories type=%s", type)
    result = await client.get_categories(type=type)
    logger.info("Tool: get_categories returned %d categories", len(result))
    return result


async def get_tags(client: ToshlClient) -> list[Tag]:
    """Return all user-defined tags."""
    logger.info("Tool: get_tags")
    result = await client.get_tags()
    logger.info("Tool: get_tags returned %d tags", len(result))
    return result


async def get_budgets(client: ToshlClient) -> list[Budget]:
    """Return all budgets with current period spending status."""
    logger.info("Tool: get_budgets")
    result = await client.get_budgets()
    logger.info("Tool: get_budgets returned %d budgets", len(result))
    return result


async def get_summary(
    client: ToshlClient,
    from_date: str,
    to_date: str,
    *,
    currency: str | None = None,
) -> Summary:
    """Return Toshl's aggregated statistics for the given date range.

    Args:
        client: Authenticated Toshl API client.
        from_date: Start date in YYYY-MM-DD format.
        to_date: End date in YYYY-MM-DD format.
        currency: Output currency; omit to use the user's Toshl main currency.
    """
    logger.info("Tool: get_summary from=%s to=%s", from_date, to_date)
    from_dt = date.fromisoformat(from_date)
    to_dt = date.fromisoformat(to_date)
    if from_dt > to_dt:
        raise ValueError("from_date must be on or before to_date")
    period_days = (to_dt - from_dt).days + 1
    api_summary = await client.get_summary(from_date, to_date, currency=currency)
    total_expenses = api_summary.expenses.sum
    total_income = api_summary.incomes.sum

    summary = Summary(
        from_date=from_date,
        to_date=to_date,
        total_expenses=round(total_expenses, 2),
        total_income=round(total_income, 2),
        net=round(total_income - total_expenses, 2),
        avg_daily_expense=round(total_expenses / period_days, 2),
        period_days=period_days,
        entry_count=api_summary.expenses.count + api_summary.incomes.count,
    )
    logger.info(
        "Tool: get_summary expenses=%.2f income=%.2f net=%.2f entries=%d",
        summary.total_expenses,
        summary.total_income,
        summary.net,
        summary.entry_count,
    )
    return summary
