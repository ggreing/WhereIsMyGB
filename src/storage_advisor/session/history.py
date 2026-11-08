"""Storage Sense wording shared by ``stadv history``, ``stadv doctor`` and the GUI.

Only formats an already-read :class:`~storage_advisor.platform.recycle.StorageSense`;
callers own the (read-only, HKCU/HKLM) probe so tests can replace it.
"""

from __future__ import annotations

from storage_advisor.locales import tr
from storage_advisor.platform.recycle import StorageSense

__all__ = ["storage_sense_state", "storage_sense_text"]


def storage_sense_state(ss: StorageSense, lang: str) -> str:
    """Human text for the Storage Sense state ("on, empties the Recycle Bin after N days")."""
    if ss.enabled is None:
        state = tr(lang, "history_ss_unknown")
    elif not ss.enabled:
        state = tr(lang, "history_ss_off")
    elif ss.recycle_bin_days is None:
        state = tr(lang, "history_ss_on")
    elif ss.recycle_bin_days == 0:
        state = tr(lang, "history_ss_never")
    else:
        state = tr(lang, "history_ss_days", days=ss.recycle_bin_days)
    return state


def storage_sense_text(ss: StorageSense, lang: str) -> str:
    """``Storage Sense: <state>``."""
    return tr(lang, "history_storage_sense", state=storage_sense_state(ss, lang))
