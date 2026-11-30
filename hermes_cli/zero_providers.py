"""Providers the Zero distribution keeps out of its user-facing lists.

Zero is an independent build: the hosted Nous Portal subscription is not offered. The
provider itself stays registered (``PROVIDER_REGISTRY["nous"]``, the canonical table, auth
code and stored credentials) so an old config that names ``nous`` still loads instead of
erroring; only the lists a person browses — OAuth accounts, model pickers, provider
inventory — omit it.

Keep this one set as the single source of truth. A future reconnect only needs this file
changed, not every list builder.
"""

from __future__ import annotations

HIDDEN_PROVIDER_SLUGS: frozenset[str] = frozenset({"nous"})


def is_hidden_provider(slug: object) -> bool:
    """True for a provider slug the Zero UI must not list (case/space insensitive)."""
    return str(slug or "").strip().lower() in HIDDEN_PROVIDER_SLUGS


def filter_hidden_providers(rows: list[dict]) -> list[dict]:
    """Drop list rows whose ``slug`` or ``provider_id`` is hidden. Pure: returns a new list."""
    return [
        row for row in rows
        if not is_hidden_provider(row.get("slug"))
        and not is_hidden_provider(row.get("provider_id"))
        and not is_hidden_provider(row.get("id"))
    ]
