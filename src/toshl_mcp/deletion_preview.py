import hmac
import json
from secrets import token_bytes
from typing import Annotated, Any

from pydantic import Field

DeletePreviewToken = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]

_PREVIEW_KEY = token_bytes(32)


def sign_delete_preview(*snapshot: Any) -> str:
    """Bind a deletion preview to its operation and current provider evidence."""
    payload = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
    return hmac.digest(_PREVIEW_KEY, payload.encode(), "sha256").hex()
