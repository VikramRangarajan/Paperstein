"""Public runtime configuration route.

``GET /api/config`` needs no authentication so the login page can use it. It tells
the frontend whether this deployment accepts new reproductions. The hosted demo
(free tier, no Kiro CLI) turns them off with ``PAPERSTEIN_SUBMISSIONS_ENABLED=false``.
"""

import os

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(tags=["config"])

SUBMISSIONS_ENABLED_ENV = "PAPERSTEIN_SUBMISSIONS_ENABLED"
SUBMISSIONS_DISABLED_MESSAGE = (
    "New reproductions can't run on this hosted demo. The Kiro agent needs more memory and "
    "disk than the free tier provides, so this site only shows finished reproductions. "
    "Browse them on Home."
)
_TRUTHY = frozenset({"1", "true", "yes"})
_FALSY = frozenset({"0", "false", "no"})


def submissions_enabled() -> bool:
    """Return whether new project submissions are accepted (``PAPERSTEIN_SUBMISSIONS_ENABLED``).

    Enabled by default (unset or empty), so local development and the real agent path are
    unchanged. ``1``/``true``/``yes`` enable and ``0``/``false``/``no`` disable
    (case-insensitive, surrounding whitespace ignored).

    Raises:
        RuntimeError: for any other value, so a typo fails at startup instead of silently
            leaving submissions on.
    """
    raw = os.environ.get(SUBMISSIONS_ENABLED_ENV, "").strip().lower()
    if raw == "" or raw in _TRUTHY:
        return True
    if raw in _FALSY:
        return False
    raise RuntimeError(
        f"Invalid {SUBMISSIONS_ENABLED_ENV}={raw!r}; expected one of 1/true/yes or 0/false/no"
    )


class ConfigResponse(BaseModel):
    """Whether submissions are on, and the user-facing reason when they are off."""

    submissions_enabled: bool
    submissions_disabled_reason: str | None


@router.get("/config")
async def get_config() -> ConfigResponse:
    """Return the public runtime configuration (no authentication required)."""
    enabled = submissions_enabled()
    return ConfigResponse(
        submissions_enabled=enabled,
        submissions_disabled_reason=None if enabled else SUBMISSIONS_DISABLED_MESSAGE,
    )
