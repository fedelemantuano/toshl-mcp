import hmac
from typing import Any, Literal

import httpx
from pydantic import BaseModel

from toshl_mcp.classification import (
    ClassificationCollection,
    ClassificationRecord,
    ClassificationSnapshot,
)
from toshl_mcp.client import ToshlClient, ToshlResponseError, resource_path
from toshl_mcp.deletion_preview import DeletePreviewToken, sign_delete_preview
from toshl_mcp.tools import write_errors
from toshl_mcp.usage import (
    ClassificationUsage,
    ReferenceCount,
    get_classification_usage,
)

ClassificationDeleteScope = Literal["category", "tag"]
_UNAVAILABLE = frozenset({httpx.codes.NOT_FOUND, httpx.codes.GONE})


class ClassificationDeletePreview(BaseModel):
    """The target, proposed effect, and verified impact of a deletion."""

    id: str
    scope: ClassificationDeleteScope
    target: ClassificationSnapshot
    entries: ReferenceCount
    budgets: ReferenceCount
    blockers: list[str]
    effect: str
    preview_token: DeletePreviewToken


class ClassificationDeleteResult(BaseModel):
    """A deletion acknowledgement, a blocked or stale preview, or uncertainty."""

    status: Literal["deleted", "blocked", "stale_preview", "unknown"]
    id: str
    preview: ClassificationDeletePreview | None = None
    message: str | None = None


async def _read_target(
    client: ToshlClient, path: str, resource_id: str
) -> dict[str, Any] | None:
    try:
        target = await client.get_resource(path)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in _UNAVAILABLE:
            return None
        raise
    if target.get("id") != resource_id:
        raise ToshlResponseError("The Toshl classification response has a different ID")
    return None if target.get("deleted") in (True, 1) else target


def _get_blockers(
    scope: ClassificationDeleteScope, target_type: str, impact: ClassificationUsage
) -> list[str]:
    blockers = []
    if target_type not in {"expense", "income"}:
        blockers.append("Only Expense and Income classifications can be deleted.")
    if not impact.verified:
        blockers.append(
            "Entry and Budget usage must be verified before deletion. "
            "Check the scan details and the entries:r and budgets:r scopes."
        )
    if impact.budgets.ids:
        blockers.append("Remove all Budget filter references before deletion.")
    if scope == "category" and impact.entries.ids:
        blockers.append(
            "Reclassify the affected Entries before deleting this Category."
        )
    return blockers


async def _build_preview(
    client: ToshlClient,
    collection: ClassificationCollection,
    resource_id: str,
    target: dict[str, Any],
) -> ClassificationDeletePreview:
    record = ClassificationRecord.model_validate(target)
    impact = await get_classification_usage(
        client, collection, resource_id, target=target
    )
    scope: ClassificationDeleteScope = (
        "category" if collection == "categories" else "tag"
    )
    effect = (
        "Delete the Category."
        if scope == "category"
        else "Delete the Tag and detach it from any affected Entries."
    )
    return ClassificationDeletePreview(
        id=resource_id,
        scope=scope,
        target=record.snapshot(),
        entries=impact.entries.summary(),
        budgets=impact.budgets.summary(),
        blockers=_get_blockers(scope, record.type, impact),
        effect=effect,
        preview_token=sign_delete_preview(
            "delete_classification",
            scope,
            resource_id,
            target,
            (impact.entries.ids, impact.entries.reason),
            (impact.budgets.ids, impact.budgets.reason),
        ),
    )


async def preview_delete_classification(
    client: ToshlClient, collection: ClassificationCollection, resource_id: str
) -> ClassificationDeletePreview:
    """Check the target and its references without making a write."""
    client.require_writes()
    path = resource_path(f"/{collection}", resource_id)
    with write_errors():
        target = await _read_target(client, path, resource_id)
        if target is None:
            raise ValueError("The Category or Tag no longer exists in Toshl.")
        return await _build_preview(client, collection, resource_id, target)


def _stale_preview(
    resource_id: str, preview: ClassificationDeletePreview | None = None
) -> ClassificationDeleteResult:
    return ClassificationDeleteResult(
        status="stale_preview",
        id=resource_id,
        preview=preview,
        message=(
            "The Category or Tag no longer exists in Toshl."
            if preview is None
            else "Review the current preview with the user before deleting."
        ),
    )


async def _submit_delete(
    client: ToshlClient, path: str, resource_id: str
) -> ClassificationDeleteResult:
    try:
        await client.delete_resource(path)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in _UNAVAILABLE:
            return _stale_preview(resource_id)
        raise
    except ToshlResponseError:
        return ClassificationDeleteResult(
            status="unknown",
            id=resource_id,
            message=(
                "Toshl may have deleted the Category or Tag. "
                "Check Toshl before retrying."
            ),
        )
    return ClassificationDeleteResult(status="deleted", id=resource_id)


async def delete_classification(
    client: ToshlClient,
    collection: ClassificationCollection,
    resource_id: str,
    preview_token: str,
) -> ClassificationDeleteResult:
    """Submit one deletion only when the reviewed target and impact match."""
    client.require_writes()
    path = resource_path(f"/{collection}", resource_id)
    with write_errors():
        target = await _read_target(client, path, resource_id)
        if target is None:
            return _stale_preview(resource_id)

        preview = await _build_preview(client, collection, resource_id, target)
        if not hmac.compare_digest(preview.preview_token, preview_token):
            return _stale_preview(resource_id, preview)
        if preview.blockers:
            return ClassificationDeleteResult(
                status="blocked", id=resource_id, preview=preview
            )

        latest = await _read_target(client, path, resource_id)
        if latest is None:
            return _stale_preview(resource_id)
        if latest != target:
            refreshed = await _build_preview(client, collection, resource_id, latest)
            return _stale_preview(resource_id, refreshed)

        return await _submit_delete(client, path, resource_id)
