"""One ``clean`` run, UI-neutral (DESIGN §7.3, §7.6, §10.5).

``stadv clean`` and the GUI both drive a run through :class:`CleanSession`, so every
gate of ``trash.service`` applies identically: the scan gate (current scan, age), the
identity re-checks, the running-application and sync-root exclusions, the Recycle Bin
capacity budget per volume, the refusal of elevated tokens and non-Windows platforms,
and the ``audit.jsonl`` records before and after every item. Nothing here prints,
prompts or decides a verdict; the caller supplies the selection (finding ids of the
plan's pool) and, for changed items, the reconfirmation callback.

Typical use::

    with clean_session(request, runtime) as session:   # data-folder lock held
        plan = session.open()                          # rules + trash.service.build_plan
        items = session.items_for(selected)            # pool order
        session.capacity(items)                        # preview of step 5
        summary = session.execute(items, confirm_changed=..., on_result=...)
        summary.exit_code                              # core.errors.ExitCode

Exit status of a run (``CleanSummary.exit_code``): OK when every item was recycled,
PARTIAL when some were refused or skipped or when an explicitly requested handle could
not be used (:attr:`CleanSession.floor`), ERROR for a permanent-delete alarm, a timeout
or an interrupted item.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from storage_advisor.core.appdirs import AppDirs, ensure_dirs, resolve_dirs
from storage_advisor.core.errors import ExitCode
from storage_advisor.core.lock import DataDirLock
from storage_advisor.rules.context import JudgeContext, gather_context
from storage_advisor.rules.loader import load_rules
from storage_advisor.rules.model import Rule
from storage_advisor.store.schema import SCAN_DB_NAME, open_scan_db
from storage_advisor.trash.audit import AuditLog
from storage_advisor.trash.guard import Verdict
from storage_advisor.trash.model import (
    BIG_BATCH_BYTES,
    BIG_BATCH_ITEMS,
    Item,
    ItemResult,
    Outcome,
    Reason,
)
from storage_advisor.trash.service import (
    CleanRequest,
    CleanRuntime,
    Plan,
    VolumePlan,
    build_plan,
    capacity_plan,
    execute,
    scan_gate_for,
)

__all__ = [
    "CleanSession",
    "CleanSummary",
    "clean_session",
    "exceeds",
    "exit_code_for",
    "is_alarm",
    "is_big_batch",
    "is_unfinished",
    "never_confirm",
    "total_size",
]

_FAILED = (Outcome.PERMANENT, Outcome.TIMEOUT, Outcome.INTERRUPTED)
_UNFINISHED = (Outcome.INTERRUPTED, Outcome.TIMEOUT)


def is_unfinished(r: ItemResult) -> bool:
    """The shell operation did not finish (interrupted or timed out) and the target is not
    known to be still in place: it may have left its folder, check the Recycle Bin. This
    is never reported as a permanent delete (the item may well be in the bin)."""
    return r.outcome in _UNFINISHED and r.target_present is not True


def is_alarm(r: ItemResult) -> bool:
    """A permanent delete was detected for ``r`` (and it is not an unfinished item, which
    :func:`is_unfinished` reports instead). Same order of checks as ``stadv clean``."""
    if is_unfinished(r):
        return False
    return r.alarm or r.reason is Reason.PERMANENT_DELETE


def never_confirm(_item: Item, _verdict: Verdict) -> bool:
    """``confirm_changed`` that skips every changed item (``--yes`` and the GUI)."""
    return False


def exit_code_for(results: Sequence[ItemResult]) -> ExitCode:
    """ERROR for an alarm, a timeout or an interruption; OK when every item was recycled
    (also for an empty run); PARTIAL otherwise."""
    if any(r.outcome in _FAILED for r in results):
        return ExitCode.ERROR
    if all(r.outcome is Outcome.RECYCLED for r in results):
        return ExitCode.OK
    return ExitCode.PARTIAL


def total_size(items: Iterable[Item]) -> int:
    """Bytes ``items`` add to the Recycle Bin."""
    return sum(i.size for i in items)


def is_big_batch(
    items: Sequence[Item], *, max_bytes: int = BIG_BATCH_BYTES, max_items: int = BIG_BATCH_ITEMS
) -> bool:
    """Above 10 GB or 1,000 items: the confirmation needs an explicit extra step."""
    return total_size(items) > max_bytes or len(items) > max_items


def exceeds(items: Sequence[Item], *, max_items: int | None, max_bytes: int | None) -> bool:
    """The selection is over a hard limit (``--max-items`` / ``--max-bytes``; None: none)."""
    return (max_items is not None and len(items) > max_items) or (
        max_bytes is not None and total_size(items) > max_bytes
    )


@dataclass(frozen=True, slots=True)
class CleanSummary:
    """The results of one executed batch."""

    results: tuple[ItemResult, ...]
    floor: ExitCode = ExitCode.OK
    """PARTIAL when an explicitly requested handle could not be used."""

    def count(self, outcome: Outcome) -> int:
        return sum(1 for r in self.results if r.outcome is outcome)

    @property
    def recycled(self) -> int:
        return self.count(Outcome.RECYCLED)

    @property
    def errors(self) -> int:
        """Errors, permanent deletes and timeouts (the ``errors`` of the summary line)."""
        return (
            self.count(Outcome.ERROR) + self.count(Outcome.PERMANENT) + self.count(Outcome.TIMEOUT)
        )

    @property
    def moved_bytes(self) -> int:
        return sum(r.item.size for r in self.results if r.outcome is Outcome.RECYCLED)

    @property
    def alarm(self) -> bool:
        """A permanent delete was detected (see :func:`is_alarm`)."""
        return any(is_alarm(r) for r in self.results)

    @property
    def unfinished(self) -> bool:
        """An item may have left its folder without a known outcome (see
        :func:`is_unfinished`): check the Recycle Bin."""
        return any(is_unfinished(r) for r in self.results)

    @property
    def exit_code(self) -> ExitCode:
        code = exit_code_for(self.results)
        return self.floor if code is ExitCode.OK else code


class CleanSession:
    """One ``clean`` run over the current scan (see module docstring).

    Create it through :func:`clean_session` so the data-folder lock is held for the whole
    run, as ``stadv clean`` does.
    """

    def __init__(
        self,
        request: CleanRequest,
        *,
        data_dir: Path,
        db_path: Path,
        runtime: CleanRuntime,
        gather: Callable[[], JudgeContext],
    ) -> None:
        self.request = request
        self.data_dir = data_dir
        self.db_path = db_path
        self.runtime = runtime
        self._gather = gather
        self.rules: dict[str, Rule] = {}
        self._plan: Plan | None = None

    @property
    def plan(self) -> Plan:
        if self._plan is None:
            raise RuntimeError("CleanSession.open() has not been called")
        return self._plan

    def open(self) -> Plan:
        """Load the rules and build the preview plan (read-only ``scan.db``).

        Raises:
            trash.service.CleanRefusedError: no usable scan, or it is not current / too old.
            trash.service.CleanUsageError: an unusable ``--exclude`` handle.
        """
        self.rules = load_rules(self.data_dir).by_id
        conn = open_scan_db(self.db_path, readonly=True)
        try:
            self._plan = build_plan(
                conn, self.request, rules=self.rules, processes=self.runtime.processes
            )
        finally:
            conn.close()
        return self._plan

    @property
    def floor(self) -> ExitCode:
        """PARTIAL when an explicitly requested (``select``) handle cannot be used."""
        requested = set(self.request.select)
        unusable = any(e.handle in requested for e in self.plan.excluded)
        return ExitCode.PARTIAL if unusable else ExitCode.OK

    def items_for(self, selected: Iterable[int]) -> list[Item]:
        """The pool items of the finding ids ``selected``, in pool order (ids outside the
        pool are ignored: nothing outside the plan can ever be executed)."""
        return self.plan.items_for(selected)

    def capacity(self, items: Sequence[Item]) -> list[VolumePlan]:
        """The Recycle Bin capacity preview for ``items`` (no file is touched)."""
        return capacity_plan(items, self.runtime.volume)

    def context(self) -> JudgeContext:
        """The system values the executor re-checks rules with (known folders, TEMP...)."""
        return self._gather()

    def execute(
        self,
        items: Sequence[Item],
        *,
        confirm_changed: Callable[[Item, Verdict], bool] = never_confirm,
        on_result: Callable[[ItemResult], None] | None = None,
        ctx: JudgeContext | None = None,
    ) -> CleanSummary:
        """Run ``trash.service.execute`` for ``items`` with this run's gates.

        Raises:
            trash.service.CleanRefusedError: non-Windows platform or elevated token.
            StadvError: the executor cannot start.
            KeyboardInterrupt: propagated after the item in progress was recorded.
        """
        results = execute(
            items,
            ctx=ctx if ctx is not None else self.context(),
            rules=self.rules,
            audit=AuditLog(self.data_dir),
            scan_gate=scan_gate_for(self.db_path, self.request.max_scan_age_s),
            runtime=self.runtime,
            confirm_changed=confirm_changed,
            allow_sync_root=self.request.allow_sync_root,
            on_result=on_result,
        )
        return CleanSummary(tuple(results), floor=self.floor)


@contextmanager
def clean_session(
    request: CleanRequest, runtime: CleanRuntime, *, dirs: AppDirs | None = None
) -> Iterator[CleanSession]:
    """A :class:`CleanSession` with the data folders created and their lock held.

    Raises:
        LockBusyError: another stadv process holds the data-folder lock.
        StadvError, OSError: the data folders cannot be resolved or created.
    """
    resolved = ensure_dirs(dirs if dirs is not None else resolve_dirs())
    with DataDirLock(resolved.data):
        yield CleanSession(
            request,
            data_dir=resolved.data,
            db_path=resolved.cache / SCAN_DB_NAME,
            runtime=runtime,
            gather=lambda: gather_context(dirs=resolved),
        )
