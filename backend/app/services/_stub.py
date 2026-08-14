"""Walking-skeleton service stub.

Each long-running service starts as this idle loop so the full compose stack
runs end-to-end from day one; every stub is replaced by its real
implementation in its own story (SAC-12/13/16/17 …). A stub says so in its
logs every minute — it never pretends to work.
"""

from __future__ import annotations

import time

from app.core.logging import configure_logging
from app.core.settings import load_settings


def run_stub(service: str, replaced_by: str) -> None:
    log = configure_logging(service)
    load_settings()  # fail loudly at startup if the config is broken
    log.info("service_started", implemented=False, replaced_by=replaced_by)
    while True:
        log.info("stub_idle", implemented=False, replaced_by=replaced_by)
        time.sleep(60)
