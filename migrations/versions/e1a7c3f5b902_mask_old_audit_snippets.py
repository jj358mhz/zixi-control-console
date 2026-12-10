"""mask secrets in audit entries written before v0.0.14

Before v0.0.14, enable, disable, mute, assign, refresh and router takes stored
ZEN Master's reply as-is, which can hold the object's password and its
zixi:// play token. This masks them in place, the same way new entries are
masked, then (on SQLite) VACUUMs so the old values don't linger in free pages.

The masking rules are frozen here rather than imported, so this migration
keeps doing the same thing whatever the app's code becomes. It can't be
undone: the original values are gone.

Revision ID: e1a7c3f5b902
Revises: d9f2b6a4c831
Create Date: 2026-12-09 17:00:00.000000

"""

import json
import re
from typing import Any, Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e1a7c3f5b902"
down_revision: Union[str, None] = "d9f2b6a4c831"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MASK = "••••••"
SECRET_WORDS = (
    "password",
    "passphrase",
    "secret",
    "token",
    "private_key",
    "rsa_private",
    "encryption_key",
    "api_key",
    "access_key",
)
PLAY_TOKEN_RE = re.compile(r"(__s:)[^@\s\"']+@")
SECRET_PAIR_RE = re.compile(
    r'("[^"\\]*(?:' + "|".join(SECRET_WORDS) + r')[^"\\]*"\s*:\s*")((?:[^"\\]|\\.)+)',
    re.IGNORECASE,
)


def _mask_deep(value: Any) -> Any:
    if isinstance(value, str):
        return PLAY_TOKEN_RE.sub(rf"\g<1>{MASK}@", value)
    if isinstance(value, dict):
        return {
            k: (
                MASK
                if any(w in k.lower() for w in SECRET_WORDS) and v not in (None, "")
                else _mask_deep(v)
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_mask_deep(v) for v in value]
    return value


def scrub(text: str) -> str | None:
    """The masked text, or None if masking changes nothing."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        out = PLAY_TOKEN_RE.sub(rf"\g<1>{MASK}@", text)
        out = SECRET_PAIR_RE.sub(rf"\g<1>{MASK}", out)
        return out if out != text else None
    masked = _mask_deep(data)
    if masked == data:
        return None
    return json.dumps(masked, sort_keys=True, ensure_ascii=False)


def scrub_table(conn: sa.engine.Connection) -> int:
    """Mask every audit_events.response_snippet in place; returns rows changed."""
    rows = conn.execute(
        sa.text("SELECT id, response_snippet FROM audit_events WHERE response_snippet IS NOT NULL")
    ).all()
    changed = 0
    for row_id, snippet in rows:
        new = scrub(snippet)
        if new is not None:
            conn.execute(
                sa.text("UPDATE audit_events SET response_snippet = :s WHERE id = :i"),
                {"s": new, "i": row_id},
            )
            changed += 1
    return changed


def upgrade() -> None:
    changed = scrub_table(op.get_bind())
    print(f"Masked secrets in {changed} audit entries.")
    if op.get_bind().dialect.name == "sqlite":
        with op.get_context().autocommit_block():
            op.execute("VACUUM")


def downgrade() -> None:
    # The original values are gone; nothing to restore.
    pass
