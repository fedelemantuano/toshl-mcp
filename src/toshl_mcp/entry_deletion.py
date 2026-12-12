import hmac
from typing import Any, Literal

import httpx

from toshl_mcp.client import ToshlClient, ToshlResponseError
from toshl_mcp.deletion_preview import sign_delete_preview
from toshl_mcp.models import (
    EntryDeleteDetails,
    EntryDeletePreview,
    EntryDeleteResult,
)
from toshl_mcp.tools import write_errors

_ENTRY_UNAVAILABLE = frozenset({httpx.codes.NOT_FOUND, httpx.codes.GONE})
_TRANSFER_MESSAGE = "This entry is part of a transfer. Use the transfer deletion tools."


def _build_preview(entry_id: str, entry: dict[str, Any]) -> EntryDeletePreview:
    details = EntryDeleteDetails.model_validate(entry)
    scope: Literal["entry", "occurrence"] = (
        "entry" if details.repeat is None else "occurrence"
    )
    # Sign the full provider representation, including fields omitted by get_entries.
    return EntryDeletePreview(
        id=entry_id,
        scope=scope,
        entry=details,
        preview_token=sign_delete_preview("delete_entry", entry_id, scope, entry),
    )


async def preview_delete_entry(
    client: ToshlClient, entry_id: str
) -> EntryDeletePreview:
    """Read the exact Entry and identify the scope of a proposed deletion."""
    client.require_writes()
    with write_errors():
        entry = await client.get_entry_if_present(entry_id)
        if entry is None:
            raise ValueError("The entry no longer exists in Toshl.")
        if entry.get("transaction") is not None:
            raise ValueError(_TRANSFER_MESSAGE)
        return _build_preview(entry_id, entry)


def _unavailable_result(entry_id: str) -> EntryDeleteResult:
    return EntryDeleteResult(
        status="stale_preview",
        id=entry_id,
        message="The entry no longer exists in Toshl.",
    )


async def delete_entry(
    client: ToshlClient, entry_id: str, preview_token: str
) -> EntryDeleteResult:
    """Recheck a reviewed deletion and submit it once if the impact matches."""
    client.require_writes()
    with write_errors():
        entry = await client.get_entry_if_present(entry_id)
        if entry is None:
            return _unavailable_result(entry_id)
        if entry.get("transaction") is not None:
            return EntryDeleteResult(
                status="stale_preview",
                id=entry_id,
                current_entry=EntryDeleteDetails.model_validate(entry),
                message=_TRANSFER_MESSAGE,
            )

        preview = _build_preview(entry_id, entry)
        if not hmac.compare_digest(preview.preview_token, preview_token):
            return EntryDeleteResult(
                status="stale_preview",
                id=entry_id,
                preview=preview,
                message="Review and confirm the current preview before deleting.",
            )

        try:
            await client.delete_entry(
                entry_id, single_occurrence=preview.scope == "occurrence"
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in _ENTRY_UNAVAILABLE:
                return _unavailable_result(entry_id)
            raise
        except ToshlResponseError:
            pass
        else:
            return EntryDeleteResult(status="deleted", id=entry_id)

        return EntryDeleteResult(
            status="unknown",
            id=entry_id,
            message="Toshl may have deleted the entry. Check Toshl before retrying.",
        )
