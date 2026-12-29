# -*- coding: utf-8 -*-
"""Install hooks for Rent & Agreements."""
import logging

_logger = logging.getLogger(__name__)


def post_init_hook(env):
    """Fetch the location list right after install.

    The same one-way fetch also runs from a daily cron, whenever a new
    agreement/licence form opens, and from the Refresh button — so any new
    clinic or warehouse is picked up automatically without re-entering it.
    Never blocks the install: a broken source is skipped with a log warning.
    """
    try:
        env["rent.location"].sudo()._sync_from_sources()
    except Exception:
        _logger.exception(
            "Rent & Agreements: initial location fetch failed (non-blocking)."
        )
