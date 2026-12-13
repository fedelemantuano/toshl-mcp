from dataclasses import dataclass
from json import JSONDecodeError
from typing import Any, Literal

import httpx
from pydantic import BaseModel

from toshl_mcp.classification import ClassificationCollection
from toshl_mcp.client import ToshlClient, ToshlResponseError, resource_path

ReferenceCollection = Literal["entries", "budgets"]
UsageStatus = Literal["used", "unused", "unknown"]


class ReferenceCount(BaseModel):
    """Count of matching records and whether coverage was verified."""

    count: int | None
    verified: bool
    reason: str | None


class TagUsage(BaseModel):
    """Evidence about one Tag's use in Entries and Budgets."""

    tag_id: str
    tag_name: str
    status: UsageStatus
    verified: bool
    entries: ReferenceCount
    budgets: ReferenceCount


@dataclass(frozen=True)
class ReferenceEvidence:
    ids: tuple[str, ...]
    reason: str | None

    @property
    def verified(self) -> bool:
        return self.reason is None

    def summary(self) -> ReferenceCount:
        return ReferenceCount(
            count=len(self.ids) if self.ids or self.verified else None,
            verified=self.verified,
            reason=self.reason,
        )


@dataclass(frozen=True)
class ClassificationUsage:
    entries: ReferenceEvidence
    budgets: ReferenceEvidence

    @property
    def verified(self) -> bool:
        return self.entries.verified and self.budgets.verified

    @property
    def status(self) -> UsageStatus:
        if self.entries.ids or self.budgets.ids:
            return "used"
        return "unused" if self.verified else "unknown"


@dataclass(frozen=True)
class _ReferenceScan:
    matches: dict[str, set[str]]
    reason: str | None

    def evidence(
        self,
        scope: ReferenceCollection,
        record: dict[str, Any],
    ) -> ReferenceEvidence:
        ids = tuple(sorted(self.matches.get(record["id"], ())))
        expected_count = _counter(record, scope)
        reason = self.reason
        if reason is None:
            if expected_count is None:
                reference = "an Entry" if scope == "entries" else "a Budget"
                reason = f"Toshl did not provide {reference} usage counter."
            elif expected_count != len(ids):
                reason = "Toshl's usage counter differs from the references found."
        return ReferenceEvidence(ids, reason)


def _counter(record: dict[str, Any], scope: ReferenceCollection) -> int | None:
    counts = record.get("counts")
    if not isinstance(counts, dict):
        return None
    count = counts.get(scope)
    return count if type(count) is int and count >= 0 else None


def _references(
    record: dict[str, Any],
    scope: ReferenceCollection,
    collection: ClassificationCollection,
) -> tuple[set[str], bool]:
    if scope == "entries" and collection == "categories":
        category = record.get("category")
        if isinstance(category, str) and category:
            return {category}, True
        return set(), category is None

    keys = (collection, f"!{collection}") if scope == "budgets" else (collection,)
    ids: set[str] = set()
    valid = True
    for key in keys:
        values = record.get(key, [])
        if not isinstance(values, list):
            valid = False
            continue
        for value in values:
            if isinstance(value, str) and value:
                ids.add(value)
            else:
                valid = False
    return ids, valid


async def _scan_references(
    client: ToshlClient,
    scope: ReferenceCollection,
    collection: ClassificationCollection,
    resource_ids: set[str],
) -> _ReferenceScan:
    seen: set[str] = set()
    matches: dict[str, set[str]] = {}
    reason = None
    try:
        async for item in client.iter_usage_records(scope):
            if item.get("deleted") in (True, 1):
                continue
            item_id = item.get("id")
            if not isinstance(item_id, str) or not item_id:
                reason = "Toshl returned a record without an ID."
                continue
            if item_id in seen:
                reason = "Toshl returned a repeated record ID."
            seen.add(item_id)

            references, valid = _references(item, scope, collection)
            if not valid:
                reason = "Toshl returned a malformed classification reference."
            for resource_id in references & resource_ids:
                matches.setdefault(resource_id, set()).add(item_id)
    except httpx.HTTPStatusError as exc:
        reason = f"Toshl list request failed (HTTP {exc.response.status_code})."
    except httpx.RequestError:
        reason = "A Toshl list page could not be retrieved."
    except (ToshlResponseError, httpx.InvalidURL, JSONDecodeError, UnicodeError):
        reason = "Toshl returned a list page whose coverage could not be verified."

    return _ReferenceScan(matches, reason)


async def _usage_for_records(
    client: ToshlClient,
    collection: ClassificationCollection,
    records: list[dict[str, Any]],
) -> list[ClassificationUsage]:
    if not records:
        return []
    resource_ids = {record["id"] for record in records}
    entries = await _scan_references(client, "entries", collection, resource_ids)
    budgets = await _scan_references(client, "budgets", collection, resource_ids)
    return [
        ClassificationUsage(
            entries.evidence("entries", record), budgets.evidence("budgets", record)
        )
        for record in records
    ]


async def _get_target(
    client: ToshlClient, collection: ClassificationCollection, resource_id: str
) -> dict[str, Any]:
    resource = await client.get_resource(resource_path(f"/{collection}", resource_id))
    if resource.get("id") != resource_id or resource.get("deleted") in (True, 1):
        raise ToshlResponseError("Toshl did not return the requested active record")
    return resource


async def get_classification_usage(
    client: ToshlClient,
    collection: ClassificationCollection,
    resource_id: str,
    *,
    target: dict[str, Any] | None = None,
) -> ClassificationUsage:
    """Check reference counts against the target used to build the preview."""
    if target is None:
        target = await _get_target(client, collection, resource_id)
    (usage,) = await _usage_for_records(client, collection, [target])
    return usage


async def get_tag_usage(
    client: ToshlClient, tag_id: str | None = None
) -> list[TagUsage]:
    """Return usage for one Tag or every Tag without exposing reference IDs."""
    if tag_id is None:
        records = [
            record
            async for record in client.iter_usage_records("tags")
            if record.get("deleted") not in (True, 1)
        ]
    else:
        records = [await _get_target(client, "tags", tag_id)]

    tag_ids: set[str] = set()
    for record in records:
        record_id = record.get("id")
        if (
            not isinstance(record_id, str)
            or not record_id
            or record_id in tag_ids
            or not isinstance(record.get("name"), str)
        ):
            raise ToshlResponseError("Toshl returned an invalid Tag record")
        tag_ids.add(record_id)

    evidence = await _usage_for_records(client, "tags", records)
    return [
        TagUsage(
            tag_id=record["id"],
            tag_name=record["name"],
            status=usage.status,
            verified=usage.verified,
            entries=usage.entries.summary(),
            budgets=usage.budgets.summary(),
        )
        for record, usage in zip(records, evidence, strict=True)
    ]
