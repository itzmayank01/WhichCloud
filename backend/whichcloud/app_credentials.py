"""Credentials this deployment was handed by another service, kept sealed.

So far one: the GitHub App, created through GitHub's manifest flow (see
`/api/github/app/manifest` in api.py). In that flow GitHub hands the new
App's private key, client secret and webhook secret straight to this
server -- nobody copies them out of a browser into a dashboard, where they
end up in clipboards, chat logs and screenshots. They are sealed with
WHICHCLOUD_SECRETS_KEY (see secrets.py) before they touch the database.
"""

from __future__ import annotations

import json
from typing import Optional

from . import secrets as secret_store
from .pricing import store

_SCHEMA = """
CREATE TABLE IF NOT EXISTS app_credentials (
    name        TEXT PRIMARY KEY,
    sealed      BYTEA NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


def save(name: str, values: dict) -> None:
    """Seal and store `values` under `name`, replacing any earlier set."""
    sealed = secret_store.seal(json.dumps(values))
    with store.connect() as conn:
        conn.execute(_SCHEMA)
        conn.execute(
            """
            INSERT INTO app_credentials (name, sealed) VALUES (%s, %s)
            ON CONFLICT (name) DO UPDATE SET sealed = EXCLUDED.sealed, created_at = now()
            """,
            (name, sealed),
        )


def load(name: str) -> Optional[dict]:
    """The stored set, or None if there is none or it cannot be read.

    None rather than an exception: callers fall back to "not configured",
    which already explains itself, and a missing database or key must not
    take down routes that do not need these at all.
    """
    try:
        with store.connect() as conn:
            conn.execute(_SCHEMA)
            row = conn.execute(
                "SELECT sealed FROM app_credentials WHERE name = %s", (name,)
            ).fetchone()
        if not row:
            return None
        sealed = row["sealed"] if isinstance(row, dict) else row[0]
        return json.loads(secret_store.open_sealed(sealed))
    except Exception:
        return None
