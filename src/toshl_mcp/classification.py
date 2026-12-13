from typing import Annotated, Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from toshl_mcp.client import ToshlClient, ToshlResponseError
from toshl_mcp.models import CreateResult, EntryKind
from toshl_mcp.tools import write_errors

ClassificationId = Annotated[
    str, Field(pattern=r"^[A-Za-z0-9_~-]+(?:\.[A-Za-z0-9_~-]+)*$")
]
ClassificationName = Annotated[str, Field(max_length=255, pattern=r"\S")]
ClassificationCollection = Literal["categories", "tags"]


class CategoryChanges(BaseModel):
    """Editable Category fields."""

    model_config = ConfigDict(extra="forbid")

    name: ClassificationName


class TagChanges(BaseModel):
    """Editable Tag fields. Omitted values preserve current values."""

    model_config = ConfigDict(extra="forbid")

    name: ClassificationName | None = None
    category_id: ClassificationId | None = None


class ClassificationReference(BaseModel):
    """Fields needed to validate a classification ID."""

    id: str
    type: str
    deleted: bool = False


class ClassificationSnapshot(ClassificationReference):
    """Classification values the caller can review after a write."""

    name: str
    modified: str
    category: str | None = None


class ClassificationRecord(ClassificationSnapshot):
    """Provider fields needed to preserve data across a classification PUT."""

    modified: Annotated[str, Field(pattern=r"\S")]
    name_override: bool | None = None
    extra: dict[str, Any] | None = None

    def snapshot(self) -> ClassificationSnapshot:
        return ClassificationSnapshot.model_validate(self, from_attributes=True)


class ClassificationUpdateResult(BaseModel):
    """The outcome of one versioned Category or Tag update."""

    status: Literal["updated", "conflict", "unknown"]
    id: str
    current: ClassificationSnapshot | None = None
    requested: dict[str, str] | None = None
    message: str | None = None


async def create_category(
    client: ToshlClient, kind: EntryKind, name: str
) -> CreateResult:
    """Create one Category with an operation marker for reconciliation."""
    with write_errors():
        return await client.create_resource(
            "/categories", {"name": name, "type": kind}, lookup_params={"type": kind}
        )


async def _read_classification(
    client: ToshlClient, path: str, resource_id: str
) -> dict[str, Any]:
    record = await client.get_resource(path)
    if record.get("id") != resource_id:
        raise ToshlResponseError("The Toshl classification response has a different ID")
    return record


async def _validate_tag_category(
    client: ToshlClient, category_id: str, kind: str
) -> None:
    try:
        category = ClassificationReference.model_validate(
            await _read_classification(
                client, f"/categories/{category_id}", category_id
            )
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == httpx.codes.NOT_FOUND:
            raise ValueError(
                "category_id must identify an existing Toshl category"
            ) from None
        raise
    if category.deleted:
        raise ValueError("category_id must identify an existing Toshl category")
    if category.type != kind:
        raise ValueError(f"category_id must identify an {kind} category")


async def create_tag(
    client: ToshlClient, kind: EntryKind, name: str, category_id: str | None
) -> CreateResult:
    """Create one Tag with an optional primary Category of the same kind."""
    client.require_writes()
    payload = {"name": name, "type": kind}
    with write_errors():
        if category_id is not None:
            await _validate_tag_category(client, category_id, kind)
            payload["category"] = category_id
        return await client.create_resource(
            "/tags", payload, lookup_params={"type": kind}
        )


async def _conflict_result(
    client: ToshlClient, path: str, resource_id: str, requested: dict[str, str]
) -> ClassificationUpdateResult:
    try:
        latest = ClassificationSnapshot.model_validate(
            await _read_classification(client, path, resource_id)
        )
    except (httpx.HTTPError, ValueError):
        latest = None
    return ClassificationUpdateResult(
        status="conflict",
        id=resource_id,
        current=latest,
        requested=requested,
        message=(
            "Toshl reported a concurrent change. "
            "Review the current values before retrying."
        ),
    )


def _unknown_result(
    resource_id: str, requested: dict[str, str]
) -> ClassificationUpdateResult:
    return ClassificationUpdateResult(
        status="unknown",
        id=resource_id,
        requested=requested,
        message="Toshl may have applied the update. Check Toshl before retrying.",
    )


async def update_classification(
    client: ToshlClient,
    collection: ClassificationCollection,
    resource_id: str,
    changes: CategoryChanges | TagChanges,
) -> ClassificationUpdateResult:
    """Merge the requested fields into Toshl's current writable fields."""
    client.require_writes()
    requested = changes.model_dump(exclude_none=True)
    if not requested:
        raise ValueError("changes must include a name or category_id")

    path = f"/{collection}/{resource_id}"
    with write_errors():
        current = ClassificationRecord.model_validate(
            await _read_classification(client, path, resource_id)
        )
        if current.deleted or current.type not in {"expense", "income"}:
            raise ValueError(
                "The ID must identify an active expense or income classification"
            )
        excluded_fields = {"id", "deleted"}
        if collection == "categories":
            excluded_fields.add("category")
        payload = current.model_dump(exclude_none=True, exclude=excluded_fields)
        if "name" in requested:
            payload["name"] = requested["name"]
        if "category_id" in requested:
            category_id = requested["category_id"]
            await _validate_tag_category(client, category_id, current.type)
            payload["category"] = category_id

        try:
            updated = ClassificationRecord.model_validate(
                await client.update_resource(path, payload)
            )
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == httpx.codes.CONFLICT:
                return await _conflict_result(client, path, resource_id, requested)
            if httpx.codes.is_server_error(status) or status in {
                httpx.codes.REQUEST_TIMEOUT,
                httpx.codes.TOO_MANY_REQUESTS,
            }:
                return _unknown_result(resource_id, requested)
            raise
        except (httpx.RequestError, ValueError):
            return _unknown_result(resource_id, requested)

    if (
        updated.id != resource_id
        or updated.type != current.type
        or updated.deleted
        or updated.name != payload["name"]
        or updated.category != payload.get("category")
    ):
        return _unknown_result(resource_id, requested)
    return ClassificationUpdateResult(
        status="updated", id=resource_id, current=updated.snapshot()
    )
