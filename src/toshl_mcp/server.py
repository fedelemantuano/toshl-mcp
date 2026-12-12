import logging
from contextlib import asynccontextmanager
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from toshl_mcp import (
    classification,
    classification_deletion,
    entry_deletion,
    tools,
    transfer_management,
    transfers,
    usage,
)
from toshl_mcp.classification import (
    CategoryChanges,
    ClassificationId,
    ClassificationName,
    ClassificationUpdateResult,
    TagChanges,
)
from toshl_mcp.classification_deletion import (
    ClassificationDeletePreview,
    ClassificationDeleteResult,
)
from toshl_mcp.client import ToshlClient
from toshl_mcp.config import get_settings, writes_enabled
from toshl_mcp.deletion_preview import DeletePreviewToken
from toshl_mcp.logging_utils import logging_context
from toshl_mcp.models import (
    CreateResult,
    CurrencyCode,
    EntryAmount,
    EntryCreate,
    EntryDate,
    EntryDeletePreview,
    EntryDeleteResult,
    EntryDescription,
    EntryKind,
    EntryUpdate,
    EntryUpdateResult,
    ToshlId,
    TransferCreateResult,
    TransferDeletePreview,
    TransferDeleteResult,
    TransferSide,
    TransferUpdate,
    TransferUpdateResult,
)
from toshl_mcp.usage import TagUsage

logger = logging.getLogger(__name__)

# Module-level client set during lifespan, used by all tools.
_client: ToshlClient | None = None


def _get_client() -> ToshlClient:
    """Return the active client or raise if the server has not started yet."""
    if _client is None:
        raise RuntimeError("ToshlClient not initialized — server not started")
    return _client


@asynccontextmanager
async def _lifespan(_server: FastMCP):  # type: ignore[type-arg]
    """Create and tear down the shared ToshlClient for the server session."""
    global _client  # noqa: PLW0603
    settings = get_settings()
    logger.info("Starting Toshl MCP server (base_url=%s)", settings.base_url)
    async with ToshlClient(settings) as client:
        _client = client
        try:
            yield
        finally:
            _client = None
    logger.info("Toshl MCP server stopped")


mcp = FastMCP("Toshl Finance", lifespan=_lifespan)


@mcp.tool()
async def get_accounts() -> list[dict[str, Any]]:
    """List all Toshl accounts with their current balances and currency."""
    logger.info("MCP tool: get_accounts called")
    result = await tools.get_accounts(_get_client())
    return [a.model_dump(mode="json") for a in result]


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_entries(
    from_date: str,
    to_date: str,
    category: str | None = None,
    tags: str | None = None,
    has_tags: Annotated[
        bool | None,
        Field(
            description=(
                "Set false for expenses and income without tags, or true for "
                "expenses and income with tags. Both values exclude transfers."
            ),
        ),
    ] = None,
) -> list[dict[str, Any]]:
    """List transactions with optional filters.

    Args:
        from_date: Start date in YYYY-MM-DD format (required).
        to_date: End date in YYYY-MM-DD format (required).
        category: Filter by category ID (optional).
        tags: Filter by tag IDs, comma-separated (optional).
        has_tags: Select expenses and income with or without tags (optional).
    """
    logger.info("MCP tool: get_entries from=%s to=%s", from_date, to_date)
    result = await tools.get_entries(
        _get_client(),
        from_date,
        to_date,
        category=category,
        tags=tags,
        has_tags=has_tags,
    )
    return [e.model_dump(mode="json") for e in result]


@mcp.tool()
async def get_categories(type: str | None = None) -> list[dict[str, Any]]:
    """List expense/income categories.

    Args:
        type: Filter by type — 'expense' or 'income' (optional, returns all if omitted).
    """
    logger.info("MCP tool: get_categories type=%s", type)
    result = await tools.get_categories(_get_client(), type=type)
    return [c.model_dump(mode="json") for c in result]


@mcp.tool()
async def get_tags() -> list[dict[str, Any]]:
    """List all Toshl tags."""
    logger.info("MCP tool: get_tags called")
    result = await tools.get_tags(_get_client())
    return [t.model_dump(mode="json") for t in result]


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_tag_usage(tag_id: ClassificationId | None = None) -> list[TagUsage]:
    """Check usage in Entries and Budget filters for one Tag or every Tag."""
    logger.info("MCP tool: get_tag_usage called")
    return await usage.get_tag_usage(_get_client(), tag_id)


@mcp.tool()
async def get_budgets() -> list[dict[str, Any]]:
    """List all budgets with their limits and current spending status."""
    logger.info("MCP tool: get_budgets called")
    result = await tools.get_budgets(_get_client())
    return [b.model_dump(mode="json") for b in result]


@mcp.tool()
async def get_summary(
    from_date: str,
    to_date: str,
    currency: str | None = None,
) -> dict[str, Any]:
    """Get aggregated spending/income statistics for a date range.

    Args:
        from_date: Start date in YYYY-MM-DD format.
        to_date: End date in YYYY-MM-DD format.
        currency: Output currency. Omit to use the user's Toshl main currency.
    """
    logger.info(
        "MCP tool: get_summary from=%s to=%s currency=%s",
        from_date,
        to_date,
        currency,
    )
    result = await tools.get_summary(
        _get_client(), from_date, to_date, currency=currency
    )
    return result.model_dump(mode="json")


async def create_entry(  # noqa: PLR0913
    kind: EntryKind,
    amount: EntryAmount,
    date: EntryDate,
    currency: CurrencyCode,
    account_id: ToshlId,
    category_id: ToshlId,
    tag_ids: list[ToshlId] | None = None,
    description: EntryDescription | None = None,
) -> CreateResult:
    """Create one expense or income in Toshl.

    Use a positive amount and a date in YYYY-MM-DD format. Toshl records
    expenses with a negative sign. Resolve the account, category, and tags
    to Toshl IDs first. Use an uppercase Toshl currency code.

    If status is unknown, check Toshl before making another create call.
    """
    logger.info("MCP tool: create_entry called")
    return await tools.create_entry(
        _get_client(),
        EntryCreate(
            kind=kind,
            amount=amount,
            date=date,
            currency=currency,
            account_id=account_id,
            category_id=category_id,
            tag_ids=tag_ids,
            description=description,
        ),
    )


async def create_transfer(
    source: TransferSide,
    destination: TransferSide,
    date: EntryDate,
    description: EntryDescription | None = None,
) -> TransferCreateResult:
    """Record one transfer between two different active Toshl accounts.

    Supply each account ID, the positive amount debited or credited, and its
    account currency. Same-currency amounts must agree. Use YYYY-MM-DD.
    A successful result contains both verified entry IDs. For partial or
    unknown outcomes, check Toshl before making another create call.
    """
    return await transfers.create_transfer(
        _get_client(), source, destination, date, description=description
    )


async def update_transfer(
    entry_id: ToshlId, changes: TransferUpdate
) -> TransferUpdateResult:
    """Update a linked Transfer by either Entry ID, verifying both Entries.

    Set date or description, or supply both actual amounts and both Account
    currencies to revalue the Transfer. An empty description clears it.
    Review both Entries in Toshl after a conflict, partial or unknown result.
    """
    return await transfer_management.update_transfer(_get_client(), entry_id, changes)


async def preview_delete_transfer(entry_id: ToshlId) -> TransferDeletePreview:
    """Preview removal of both linked Entries using either side's ID.

    Present both sides and their Account amounts before asking for confirmation.
    """
    return await transfer_management.preview_delete_transfer(_get_client(), entry_id)


async def delete_transfer(
    entry_id: ToshlId, preview_token: DeletePreviewToken
) -> TransferDeleteResult:
    """Delete one Transfer after the user confirms its current impact preview.

    Pass the token from preview_delete_transfer for this pair. Review and
    confirm a fresh preview if the result is stale.
    """
    return await transfer_management.delete_transfer(
        _get_client(), entry_id, preview_token
    )


async def update_entry(entry_id: ToshlId, changes: EntryUpdate) -> EntryUpdateResult:
    """Update selected fields of one expense or income by Toshl entry ID.

    Omit values to preserve them. Use a positive amount and YYYY-MM-DD date.
    Use an empty description to clear it. Add or remove specific tag IDs, or
    set clear_tags to true to remove all tags. Transfer edits use the dedicated
    transfer workflow. A recurring entry update affects only that occurrence.

    If status is conflict or unknown, review the result before retrying.
    """
    logger.info("MCP tool: update_entry called")
    return await tools.update_entry(_get_client(), entry_id, changes)


async def preview_delete_entry(entry_id: ToshlId) -> EntryDeletePreview:
    """Preview deletion of an expense, income, or one recurring occurrence.

    Present the exact entry and scope to the user for confirmation before
    calling delete_entry. Use the transfer workflow for a linked transfer.
    """
    return await entry_deletion.preview_delete_entry(_get_client(), entry_id)


async def delete_entry(
    entry_id: ToshlId, preview_token: DeletePreviewToken
) -> EntryDeleteResult:
    """Delete one expense or income after the user confirms its preview.

    Pass the ID and token from preview_delete_entry. If the result is
    stale_preview, review any new preview with the user before proceeding.
    If the outcome is unknown, check Toshl before retrying.
    """
    return await entry_deletion.delete_entry(_get_client(), entry_id, preview_token)


async def create_category(kind: EntryKind, name: ClassificationName) -> CreateResult:
    """Create one expense or income category. Check Toshl if the outcome is unknown."""
    return await classification.create_category(_get_client(), kind, name)


async def create_tag(
    kind: EntryKind,
    name: ClassificationName,
    category_id: ClassificationId | None = None,
) -> CreateResult:
    """Create one expense or income tag with an optional primary category.

    Use a category ID of the same kind as the tag. Check Toshl if the
    outcome is unknown.
    """
    return await classification.create_tag(_get_client(), kind, name, category_id)


async def update_category(
    category_id: ClassificationId, changes: CategoryChanges
) -> ClassificationUpdateResult:
    """Rename an existing category in place. Review any returned conflict."""
    return await classification.update_classification(
        _get_client(), "categories", category_id, changes
    )


async def update_tag(
    tag_id: ClassificationId, changes: TagChanges
) -> ClassificationUpdateResult:
    """Rename a tag or change its primary category to one of the same kind.

    Omit fields you want to preserve. Review any returned conflict.
    """
    return await classification.update_classification(
        _get_client(), "tags", tag_id, changes
    )


async def preview_delete_category(
    category_id: ClassificationId,
) -> ClassificationDeletePreview:
    """Preview a Category deletion and show affected Entries and Budgets.

    Check blockers and present the preview to the user before deleting.
    """
    return await classification_deletion.preview_delete_classification(
        _get_client(), "categories", category_id
    )


async def delete_category(
    category_id: ClassificationId, preview_token: DeletePreviewToken
) -> ClassificationDeleteResult:
    """Delete a Category after the user confirms its current impact preview.

    Reclassify its Entries and remove any Budget references first. Review a
    stale preview with the user again. Check Toshl if the outcome is unknown.
    """
    return await classification_deletion.delete_classification(
        _get_client(), "categories", category_id, preview_token
    )


async def preview_delete_tag(tag_id: ClassificationId) -> ClassificationDeletePreview:
    """Preview a Tag deletion and show affected Entries and Budgets.

    Check blockers and present the preview to the user before deleting.
    """
    return await classification_deletion.preview_delete_classification(
        _get_client(), "tags", tag_id
    )


async def delete_tag(
    tag_id: ClassificationId, preview_token: DeletePreviewToken
) -> ClassificationDeleteResult:
    """Delete a Tag after the user confirms its current impact preview.

    Remove any Budget references first. Review a stale preview with the user
    again. Check Toshl if the outcome is unknown.
    """
    return await classification_deletion.delete_classification(
        _get_client(), "tags", tag_id, preview_token
    )


if writes_enabled():
    mcp.add_tool(create_entry)
    mcp.add_tool(create_transfer)
    mcp.add_tool(update_transfer)
    mcp.add_tool(
        preview_delete_transfer, annotations=ToolAnnotations(readOnlyHint=True)
    )
    mcp.add_tool(delete_transfer, annotations=ToolAnnotations(destructiveHint=True))
    mcp.add_tool(update_entry)
    mcp.add_tool(preview_delete_entry, annotations=ToolAnnotations(readOnlyHint=True))
    mcp.add_tool(delete_entry, annotations=ToolAnnotations(destructiveHint=True))
    mcp.add_tool(create_category)
    mcp.add_tool(create_tag)
    mcp.add_tool(update_category)
    mcp.add_tool(update_tag)
    mcp.add_tool(
        preview_delete_category, annotations=ToolAnnotations(readOnlyHint=True)
    )
    mcp.add_tool(delete_category, annotations=ToolAnnotations(destructiveHint=True))
    mcp.add_tool(preview_delete_tag, annotations=ToolAnnotations(readOnlyHint=True))
    mcp.add_tool(delete_tag, annotations=ToolAnnotations(destructiveHint=True))


def main() -> None:
    """Start the MCP server on stdio transport with async-safe logging to stderr."""
    root_logger = logging.getLogger()
    with logging_context(root_logger, verbose=0):
        mcp.run(transport="stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
