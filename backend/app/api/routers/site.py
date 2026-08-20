"""The site's own settings — one row, read and written (SAC-66, FS-710, contract §3).

FS-710's reading and writing half; the one-row rule itself is the CHECK constraint on
`tables.SiteSettings`. The three clauses this module owes that id are the ones below: only
the fields a request carried are written, the answer is read back off the stored row rather
than echoed from the request, and a missing row is a 503 naming the migration instead of a
set of invented defaults.

Deliberately not part of `/api/system/settings` or of `system_state`. `system_state` is
recovery bookkeeping written on the startup path, and what somebody typed on the Settings
screen must not be reachable by a key collision from it — see the docstring on
`tables.SiteSettings`, which is where that argument is recorded in full.

The row is created by the migration, so every reader can rely on it existing. This module
still handles its absence, because a database restored from a backup taken before SAC-65,
or one somebody has deleted a row out of, must produce a 503 that says what is missing
rather than a 500 or — far worse — a set of invented defaults that look like settings
somebody chose.
"""

from __future__ import annotations

import structlog
from fastapi import APIRouter, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import DbSession
from app.models import SiteSettings
from app.schemas.api import SiteSettingsIn, SiteSettingsOut

log = structlog.get_logger("site-api")

router = APIRouter(prefix="/api/site", tags=["site"])

#: The one row's primary key, pinned by a CHECK in the database. Named rather than
#: inlined so a reader can see that "the row" is a single, fixed identity and not
#: whichever row a query happened to return first.
SITE_SETTINGS_ID = 1


def _row_or_503(db: Session) -> SiteSettings:
    row = db.get(SiteSettings, SITE_SETTINGS_ID)
    if row is None:
        # 503, not a set of defaults. The defaults live in one place — the column
        # definitions, applied by the migration that creates the row — and inventing a
        # second copy of them here would mean a site whose row went missing showed a
        # retention window nobody had chosen and would silently sweep clips by it.
        raise HTTPException(
            status_code=503,
            detail=(
                "the site settings row is missing — it is created by the "
                "f1b3d76c8e59 migration; run `alembic upgrade head`"
            ),
        )
    return row


@router.get("", response_model=SiteSettingsOut)
def get_site(db: Session = DbSession) -> SiteSettingsOut:
    return SiteSettingsOut.model_validate(_row_or_503(db))


@router.put("", response_model=SiteSettingsOut)
def put_site(body: SiteSettingsIn, db: Session = DbSession) -> SiteSettingsOut:
    """Write any subset of the settings.

    **Only the fields the request actually carried are written**, decided by
    `model_fields_set` rather than by testing each value against `None`. The difference
    matters on the third field: the Settings screen saves the site name from one control
    and the retention window from another, and a PUT of `{"site_name": "..."}` that also
    reset `clip_retention_days` to a default would delete footage nobody asked to delete.
    `None` is not a legal value for any of these, so absent and null mean the same thing
    here and there is nothing a client loses by it.

    The response is read back off the stored row rather than echoed from the request, so
    it reports what the database now holds — including `updated_at`'s `onupdate` having
    fired — instead of confirming the caller's own input to it.
    """
    row = _row_or_503(db)
    sent = {
        name: value
        for name, value in body.model_dump(exclude_unset=True).items()
        if value is not None
    }
    if not sent:
        # Not an error: a PUT with nothing in it changes nothing, and refusing it would
        # make a client that diffs a form before saving handle an error for the case where
        # the operator changed their mind. The stored row is still what is returned.
        return SiteSettingsOut.model_validate(row)
    for name, value in sent.items():
        setattr(row, name, value)
    db.commit()
    db.refresh(row)
    log.info("site_settings_updated", fields=sorted(sent))
    return SiteSettingsOut.model_validate(row)
