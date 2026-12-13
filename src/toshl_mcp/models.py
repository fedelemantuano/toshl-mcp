from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from toshl_mcp.deletion_preview import DeletePreviewToken

EntryKind = Literal["expense", "income"]
EntryAmount = Annotated[float, Field(strict=True, gt=0, lt=10**15)]
EntryDate = Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
CurrencyCode = Annotated[str, Field(pattern=r"^[A-Z0-9_]{2,10}$")]
ToshlId = Annotated[str, Field(pattern=r"^\S+$")]
EntryDescription = Annotated[str, Field(max_length=255)]


class Currency(BaseModel):
    """Monetary currency with optional exchange rate metadata."""

    code: str
    rate: float | None = None
    main_rate: float | None = None
    fixed: bool = False


class Account(BaseModel):
    """Toshl account with current balance."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str
    balance: float
    initial_balance: float = 0.0
    currency: Currency
    type: str = "regular"
    status: str = "active"


class Entry(BaseModel):
    """Single financial transaction — negative amount = expense, positive = income."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    amount: float
    currency: Currency
    date: date
    desc: str | None = None
    account: str
    category: str | None = None
    tags: list[str] = Field(default_factory=list)


class EntryCreate(BaseModel):
    """A single Expense or Income requested by the caller."""

    kind: EntryKind
    amount: EntryAmount
    date: EntryDate
    account_id: ToshlId
    currency: CurrencyCode
    category_id: ToshlId
    tag_ids: list[ToshlId] | None = None
    description: EntryDescription | None = None


class CreateResult(BaseModel):
    """The identified Toshl resource or an unresolved create attempt."""

    status: Literal["created", "unknown"]
    operation_id: str
    id: str | None = None
    reconciled: bool = False
    message: str | None = None


class TransferSide(BaseModel):
    """The actual amount moved into or out of one Account."""

    model_config = ConfigDict(extra="forbid")

    account_id: ToshlId
    amount: EntryAmount
    currency: CurrencyCode


class TransferCreateResult(BaseModel):
    """A verified Transfer or the evidence available after its create attempt."""

    status: Literal["created", "partial", "unknown"]
    operation_id: str
    source_entry_id: str | None = None
    destination_entry_id: str | None = None
    reconciled: bool = False
    message: str | None = None


class TransferUpdate(BaseModel):
    """The date, description or actual amounts requested for a Transfer."""

    model_config = ConfigDict(extra="forbid")

    date: EntryDate | None = None
    description: EntryDescription | None = None
    source_amount: EntryAmount | None = None
    source_currency: CurrencyCode | None = None
    destination_amount: EntryAmount | None = None
    destination_currency: CurrencyCode | None = None


class EntryUpdate(BaseModel):
    """The fields and tag edits requested for one Expense or Income."""

    model_config = ConfigDict(extra="forbid")

    amount: EntryAmount | None = None
    date: EntryDate | None = None
    account_id: ToshlId | None = None
    currency: CurrencyCode | None = None
    category_id: ToshlId | None = None
    description: EntryDescription | None = None
    add_tag_ids: list[ToshlId] | None = None
    remove_tag_ids: list[ToshlId] | None = None
    clear_tags: bool = Field(default=False, strict=True)


class EntryUpdateResult(BaseModel):
    """An update outcome and field comparisons when Toshl detects a conflict."""

    status: Literal["updated", "unchanged", "conflict", "unknown"]
    id: str
    changes: dict[str, dict[str, Any]] | None = None
    message: str | None = None


class EntryDeleteOccurrence(BaseModel):
    """The Recurring series and position of an Occurrence."""

    id: str | None = None
    iteration: int | None = None
    frequency: str | None = None


class EntryDeleteTransfer(BaseModel):
    """The companion Entry and Account of a Transfer."""

    id: str | None = None
    account: str | None = None


class EntryDeleteDetails(Entry):
    """Entry details relevant to a deletion review."""

    modified: str | None = None
    repeat: EntryDeleteOccurrence | None = None
    transaction: EntryDeleteTransfer | None = None


class TransferUpdateResult(BaseModel):
    """The result of verifying an update against both linked Entries."""

    status: Literal["updated", "unchanged", "conflict", "partial", "unknown"]
    source_entry_id: str
    destination_entry_id: str
    source: EntryDeleteDetails | None = None
    destination: EntryDeleteDetails | None = None
    message: str | None = None


class TransferDeleteSide(EntryDeleteDetails):
    """The Entry and signed amount posted in its Account currency."""

    account_amount: float
    account_currency: str


class TransferDeletePreview(BaseModel):
    """The two exact Entries and the effects to review before deleting."""

    scope: Literal["transfer", "occurrence"]
    source: TransferDeleteSide
    destination: TransferDeleteSide
    preview_token: DeletePreviewToken


TransferEntryState = Literal["absent", "present", "unknown"]


class TransferDeleteResult(BaseModel):
    """The deletion outcome and which of the two Entries could be read."""

    status: Literal["deleted", "stale_preview", "conflict", "partial", "unknown"]
    source_entry_id: str | None = None
    destination_entry_id: str | None = None
    source_state: TransferEntryState | None = None
    destination_state: TransferEntryState | None = None
    preview: TransferDeletePreview | None = None
    message: str | None = None


class EntryDeletePreview(BaseModel):
    """The current Toshl Entry and the scope the client presents for review."""

    id: str
    scope: Literal["entry", "occurrence"]
    entry: EntryDeleteDetails
    preview_token: DeletePreviewToken


class EntryDeleteResult(BaseModel):
    """A deletion acknowledgement, stale preview, or unresolved attempt."""

    status: Literal["deleted", "stale_preview", "unknown"]
    id: str
    preview: EntryDeletePreview | None = None
    current_entry: EntryDeleteDetails | None = None
    message: str | None = None


class Category(BaseModel):
    """Expense or income category used to classify entries."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str
    type: Literal["expense", "income"]
    deleted: bool = False


class Tag(BaseModel):
    """User-defined label for cross-cutting classification of entries."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str
    type: Literal["expense", "income"]
    deleted: bool = Field(default=False, exclude=True)


class Budget(BaseModel):
    """Spending limit for a time period with current consumption tracked by Toshl."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str
    limit: float
    spent: float = 0.0
    currency: Currency
    from_date: date = Field(alias="from")
    to_date: date = Field(alias="to")


class SummaryAmount(BaseModel):
    """Aggregate amount and entry count returned by Toshl."""

    sum: float
    count: int


class ToshlSummary(BaseModel):
    """Expense and income aggregates returned by ``GET /me/summary``."""

    expenses: SummaryAmount
    incomes: SummaryAmount


class Summary(BaseModel):
    """Date-range statistics derived from Toshl's summary aggregates."""

    from_date: str
    to_date: str
    total_expenses: float
    total_income: float
    net: float
    avg_daily_expense: float
    period_days: int
    entry_count: int
