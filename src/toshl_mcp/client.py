import logging
import re
from collections.abc import AsyncIterator
from datetime import date
from typing import Any, Literal
from urllib.parse import quote
from uuid import uuid4

import httpx
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)
from tenacity.wait import wait_base

from toshl_mcp.config import Settings
from toshl_mcp.models import (
    Account,
    Budget,
    Category,
    CreateResult,
    Entry,
    Tag,
    ToshlSummary,
)

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
_PER_PAGE = 200
_MAX_CURRENCY_PRECISION = 9
_CREATE_MARKER = "toshl_mcp_create_operation"
_SAFE_METHODS = frozenset({"GET", "HEAD"})


class ToshlResponseError(ValueError):
    """Toshl returned a response with an unexpected shape."""


def _is_retryable(exc: BaseException) -> bool:
    """Return True for transient server errors and rate limits worth retrying."""
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in _RETRYABLE_STATUS
    return isinstance(exc, httpx.TransportError)


def resource_path(collection: str, resource_id: str) -> str:
    """Place a Toshl ID in a single URL path segment."""
    if resource_id in {"", ".", ".."} or re.search(r"[/\\\s]", resource_id):
        raise ValueError("Invalid Toshl resource ID")
    return f"{collection}/{quote(resource_id, safe='')}"


def _entry_path(entry_id: str) -> str:
    return resource_path("/entries", entry_id)


def _resource_id(value: object) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"[^/\s]+", value):
        return value
    return None


def _created_id(response: httpx.Response, path: str) -> str | None:
    if response.status_code != httpx.codes.CREATED:
        return None

    location = response.headers.get("Location")
    if location:
        try:
            location_path = httpx.URL(location).path
        except httpx.InvalidURL:
            location_path = ""
        if location_path.startswith(f"{path}/"):
            resource_id = _resource_id(location_path.removeprefix(f"{path}/"))
            if resource_id is not None:
                return resource_id

    try:
        body = response.json()
    except ValueError:
        return None
    return _resource_id(body.get("id")) if isinstance(body, dict) else None


def _reference_page_link(
    response: httpx.Response, relation: str
) -> tuple[httpx.URL, int] | None:
    link = response.links.get(relation)
    if link is None:
        return None

    url = response.url.join(link["url"])
    params = url.params
    page = params.get("page", "")
    if (
        url.copy_with(query=None) != response.url.copy_with(query=None)
        or not re.fullmatch(r"[0-9]+", page)
        or params.get("per_page", str(_PER_PAGE)) != str(_PER_PAGE)
        or set(params) - {"page", "per_page", "expand", "include_deleted"}
        or params.get("expand", "false") != "false"
        or params.get("include_deleted", "false") != "false"
        or len(params.multi_items()) != len(params)
    ):
        raise ToshlResponseError("Toshl pagination changed the reference scan scope")
    return url, int(page)


def _reference_next_page(
    response: httpx.Response, page: int, last_page: int, page_size: int
) -> tuple[str | None, int]:
    last_link = _reference_page_link(response, "last")
    if last_link is not None:
        last_page = max(last_page, last_link[1])

    next_link = _reference_page_link(response, "next")
    if next_link is not None:
        url, next_page = next_link
        if next_page != page + 1:
            raise ToshlResponseError("Toshl pagination did not advance one page")
        return str(url), last_page

    if page < last_page or page_size >= _PER_PAGE:
        raise ToshlResponseError("Toshl pagination ended before coverage was proven")
    return None, last_page


class ToshlClient:
    """Async HTTP client for the Toshl Finance REST API.

    Must be used as an async context manager to manage the underlying
    httpx connection pool. Retries transient read failures via tenacity
    and paginates list endpoints transparently.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        retry_wait: wait_base | None = None,
        retry_stop: Any = None,
    ) -> None:
        """Initialise client with optional retry overrides (useful in tests).

        Args:
            settings: Server configuration including the Toshl token.
            retry_wait: Tenacity wait strategy; defaults to exponential back-off.
            retry_stop: Tenacity stop strategy; defaults to 4 attempts.
        """
        self._settings = settings
        self._retry_wait: wait_base = retry_wait or wait_exponential(
            multiplier=1, min=1, max=30
        )
        self._retry_stop = retry_stop or stop_after_attempt(4)
        self._http: httpx.AsyncClient | None = None

    async def __aenter__(self) -> "ToshlClient":
        """Open the underlying httpx connection pool."""
        self._http = httpx.AsyncClient(
            base_url=self._settings.base_url,
            auth=httpx.BasicAuth(username=self._settings.toshl_token, password=""),
            headers={"Accept": "application/json"},
            timeout=30.0,
        )
        logger.debug("ToshlClient HTTP session opened")
        return self

    async def __aexit__(self, *args: object) -> None:
        """Close the underlying httpx connection pool."""
        if self._http is not None:
            await self._http.aclose()
            logger.debug("ToshlClient HTTP session closed")

    def require_writes(self) -> None:
        """Check startup authorization before attempting a mutation."""
        if not self._settings.enable_writes:
            raise PermissionError("Toshl writes require TOSHL_ENABLE_WRITES=true")

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Send a request, retrying transient failures for reads only."""
        read_only = method in _SAFE_METHODS
        if not read_only:
            self.require_writes()
        if self._http is None:
            raise RuntimeError("ToshlClient must be used as async context manager")
        async for attempt in AsyncRetrying(
            retry=retry_if_exception(_is_retryable),
            wait=self._retry_wait,
            stop=self._retry_stop if read_only else stop_after_attempt(1),
            reraise=True,
        ):
            with attempt:
                logger.debug("%s %s params=%s", method, path, kwargs.get("params"))
                response = await self._http.request(method, path, **kwargs)
                response.raise_for_status()
                return response
        raise RuntimeError("Request failed after all retries")  # pragma: no cover

    async def _get_all_pages(
        self, path: str, params: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """Fetch all pages of a paginated endpoint sequentially.

        Sequential (not concurrent) to avoid burning the rate-limit budget.
        Follows the RFC 5988 ``Link`` header ``rel="next"`` until it is
        absent. Toshl lists ``X-Total-Count`` in its exposed headers but
        never actually sends it, so it cannot drive the loop.
        """
        return [item async for page in self._get_pages(path, params) for item in page]

    async def _get_pages(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        verify_coverage: bool = False,
    ) -> AsyncIterator[list[dict[str, Any]]]:
        request_params: dict[str, Any] | None = {
            **(params or {}),
            "per_page": _PER_PAGE,
            "page": 0,
        }
        url = path
        page = last_page = 0

        while True:
            response = await self._request("GET", url, params=request_params)
            data = response.json()
            if not isinstance(data, list) or not all(
                isinstance(item, dict) for item in data
            ):
                raise ToshlResponseError("Toshl returned an invalid list response")
            logger.debug("GET %s fetched %d items", url, len(data))
            yield data

            if verify_coverage:
                next_url, last_page = _reference_next_page(
                    response, page, last_page, len(data)
                )
                if next_url is None:
                    return
            else:
                next_link = response.links.get("next")
                if next_link is None:
                    if len(data) == _PER_PAGE:
                        logger.warning(
                            "GET %s returned a full page (%d items) without a "
                            "'next' link; results may be truncated",
                            url,
                            _PER_PAGE,
                        )
                    return
                next_url = next_link["url"]

            # Follow the provider's pagination URL, including its query string.
            url = next_url
            request_params = None
            page += 1

    async def iter_usage_records(
        self, collection: Literal["entries", "budgets", "tags"]
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield records across all dates with usage coverage checks."""
        params = None if collection == "tags" else {"expand": False}
        async for page in self._get_pages(
            f"/{collection}", params, verify_coverage=True
        ):
            for item in page:
                yield item

    async def get_resource(self, path: str) -> dict[str, Any]:
        """Read a single Toshl resource, preserving the provider payload."""
        response = await self._request("GET", path)
        data = response.json()
        if not isinstance(data, dict):
            raise ToshlResponseError("Toshl returned an invalid resource response")
        return data

    async def delete_resource(
        self, path: str, *, params: dict[str, Any] | None = None
    ) -> None:
        """Send one DELETE and require Toshl's documented acknowledgement."""
        try:
            response = await self._request("DELETE", path, params=params)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if not httpx.codes.is_server_error(status) and status not in {
                httpx.codes.REQUEST_TIMEOUT,
                httpx.codes.TOO_MANY_REQUESTS,
            }:
                raise
        except httpx.RequestError:
            pass
        else:
            if response.status_code == httpx.codes.NO_CONTENT:
                return
        raise ToshlResponseError("Toshl did not acknowledge the deletion")

    async def update_resource(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send one versioned PUT and return Toshl's resource representation."""
        response = await self._request("PUT", path, json=payload, params=params)
        data = response.json()
        if not isinstance(data, dict):
            raise ToshlResponseError("Toshl returned an invalid update response")
        return data

    async def get_entry(self, entry_id: str) -> dict[str, Any]:
        """Fetch one Entry with its provider version and metadata intact."""
        entry = await self.get_resource(_entry_path(entry_id))
        if entry.get("id") != entry_id:
            raise ToshlResponseError("Toshl returned an unexpected Entry ID")
        return entry

    async def get_entry_if_present(self, entry_id: str) -> dict[str, Any] | None:
        """Distinguish a missing or deleted Entry from a failed read."""
        try:
            entry = await self.get_entry(entry_id)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {httpx.codes.NOT_FOUND, httpx.codes.GONE}:
                return None
            raise
        deleted = entry.get("deleted", False)
        if not isinstance(deleted, bool):
            raise ToshlResponseError("Toshl returned an invalid Entry deletion flag")
        return None if deleted else entry

    async def update_entry(
        self, entry_id: str, payload: dict[str, Any], *, recurring: bool
    ) -> dict[str, Any]:
        """Update one Entry or one Occurrence in a Recurring series."""
        entry = await self.update_resource(
            _entry_path(entry_id),
            payload,
            params={"update": "one"} if recurring else None,
        )
        if entry.get("id") != entry_id:
            raise ToshlResponseError("Toshl returned an unexpected Entry ID")
        return entry

    async def create_resource(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        lookup_params: dict[str, Any] | None = None,
    ) -> CreateResult:
        """Submit one POST and reconcile ambiguity using its Toshl extra field."""
        operation_id = str(uuid4())
        extra = {**payload.get("extra", {}), _CREATE_MARKER: operation_id}
        try:
            response = await self._request(
                "POST", path, json={**payload, "extra": extra}
            )
        except httpx.RequestError:
            resource_id = None
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if httpx.codes.is_client_error(status) and status not in {
                httpx.codes.REQUEST_TIMEOUT,
                httpx.codes.TOO_MANY_REQUESTS,
            }:
                raise
            resource_id = None
        else:
            resource_id = _created_id(response, path)

        if resource_id is not None:
            return CreateResult(
                status="created", id=resource_id, operation_id=operation_id
            )

        try:
            candidates = await self._get_all_pages(path, lookup_params)
        except (httpx.HTTPError, ValueError):
            candidates = []

        matching_ids = set()
        for candidate in candidates:
            metadata = candidate.get("extra")
            if (
                isinstance(metadata, dict)
                and metadata.get(_CREATE_MARKER) == operation_id
            ):
                resource_id = _resource_id(candidate.get("id"))
                if resource_id is not None:
                    matching_ids.add(resource_id)
        if len(matching_ids) == 1:
            return CreateResult(
                status="created",
                id=matching_ids.pop(),
                operation_id=operation_id,
                reconciled=True,
            )

        return CreateResult(
            status="unknown",
            operation_id=operation_id,
            message="Toshl may have created the resource. Check Toshl before retrying.",
        )

    async def _get_currencies(self, code: str) -> dict[str, Any]:
        response = await self._request(
            "GET", "/currencies", params={"currencies": code}
        )
        currencies = response.json()
        if not isinstance(currencies, dict):
            raise ToshlResponseError("Toshl returned an invalid currencies response")
        return currencies

    async def supports_currency(self, code: str) -> bool:
        """Return whether Toshl lists the given currency code."""
        return code in await self._get_currencies(code)

    async def get_currency_precision(self, code: str) -> int:
        """Read the number of decimal places Toshl uses for a currency."""
        currency = (await self._get_currencies(code)).get(code)
        precision = currency.get("precision") if isinstance(currency, dict) else None
        if type(precision) is not int or not 0 <= precision <= _MAX_CURRENCY_PRECISION:
            raise ToshlResponseError("Toshl did not return valid currency precision")
        return precision

    async def get_accounts(self) -> list[Account]:
        """Return all accounts including archived ones."""
        logger.info("Fetching accounts")
        data = await self._get_all_pages("/accounts")
        accounts = [Account.model_validate(item) for item in data]
        logger.info("Fetched %d accounts", len(accounts))
        return accounts

    async def delete_entry(self, entry_id: str, *, single_occurrence: bool) -> None:
        """Submit one deletion and require Toshl's documented acknowledgement."""
        params = {"delete": "one"} if single_occurrence else None
        await self.delete_resource(_entry_path(entry_id), params=params)

    async def get_entries(  # noqa: PLR0913
        self,
        from_date: str,
        to_date: str,
        *,
        category: str | None = None,
        tags: str | None = None,
        account: str | None = None,
        has_tags: bool | None = None,
    ) -> list[Entry]:
        """Return transactions in the given date range with optional filters.

        Args:
            from_date: Start date in YYYY-MM-DD format (inclusive).
            to_date: End date in YYYY-MM-DD format (inclusive).
            category: Filter by category ID.
            tags: Filter by tag IDs, comma-separated.
            account: Filter by account ID.
            has_tags: Select expenses and income with or without tags.
        """
        logger.info("Fetching entries from=%s to=%s", from_date, to_date)
        params: dict[str, Any] = {"from": from_date, "to": to_date}
        if category is not None:
            params["category"] = category
        if tags is not None:
            params["tags"] = tags
        if account is not None:
            params["account"] = account
        data = await self._get_all_pages("/entries", params)
        if has_tags is not None:
            data = [
                item
                for item in data
                if item.get("transaction") is None
                and bool(item.get("tags")) is has_tags
            ]
        entries = [Entry.model_validate(item) for item in data]
        logger.info("Fetched %d entries", len(entries))
        return entries

    async def get_summary(
        self,
        from_date: str,
        to_date: str,
        *,
        currency: str | None = None,
    ) -> ToshlSummary:
        """Return Toshl's expense and income summary for a date range.

        Args:
            from_date: Start date in YYYY-MM-DD format (inclusive).
            to_date: End date in YYYY-MM-DD format (inclusive).
            currency: Output currency; omit to use the user's main currency.

        Raises:
            ValueError: If either date is invalid or the range is reversed.
        """
        from_dt = date.fromisoformat(from_date)
        to_dt = date.fromisoformat(to_date)
        if from_dt > to_dt:
            raise ValueError("from_date must be on or before to_date")
        params: dict[str, Any] = {"from": from_date, "to": to_date}
        if currency is not None:
            params["currency"] = currency
        response = await self._request("GET", "/me/summary", params=params)
        return ToshlSummary.model_validate(response.json())

    async def get_categories(self, *, type: str | None = None) -> list[Category]:
        """Return all categories, optionally filtered to 'expense' or 'income'."""
        logger.info("Fetching categories type=%s", type)
        params: dict[str, Any] = {}
        if type is not None:
            params["type"] = type
        data = await self._get_all_pages("/categories", params or None)
        categories = [
            Category.model_validate(item)
            for item in data
            if item.get("type") != "system"
        ]
        logger.info("Fetched %d categories", len(categories))
        return categories

    async def get_tags(self) -> list[Tag]:
        """Return all user-defined tags."""
        logger.info("Fetching tags")
        data = await self._get_all_pages("/tags")
        tags = [Tag.model_validate(item) for item in data]
        logger.info("Fetched %d tags", len(tags))
        return tags

    async def get_budgets(self) -> list[Budget]:
        """Return all budgets with current period spending included."""
        logger.info("Fetching budgets")
        data = await self._get_all_pages("/budgets")
        budgets = [Budget.model_validate(item) for item in data]
        logger.info("Fetched %d budgets", len(budgets))
        return budgets
