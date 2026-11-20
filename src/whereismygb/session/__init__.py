"""UI-neutral orchestration shared by the CLI and the GUI (DESIGN §10.5).

Nothing in this package prints, prompts or imports a UI toolkit: the CLI (``cli/``) and
the desktop GUI (``gui/``) are thin presentation layers over it, so both go through the
very same plan, gates and executor.

* :mod:`.clean`: one ``clean`` run (data-folder lock, rules, plan, limits, execution,
  summary and exit status) on top of ``trash.service``.
* :mod:`.plan`: the execution plan of ``whereismygb report --plan`` (Recycle Bin groups and
  text-only commands) with its system probes passed in.
* :mod:`.findings`: risk labels, handles, native-command steps and per-risk totals.
* :mod:`.history`: Storage Sense wording shared by ``history``, ``doctor`` and the GUI.
* :mod:`.drives`: the drive picker of the whole-drive flow (ADR-0011).
* :mod:`.space`: the space view over one or more scans (biggest items, grades, totals
  without double counting, drill-down); :mod:`.explain`: its texts and the three display
  grades. ``clean.CleanSession.run_confirmed`` moves a selection spanning several scans.
"""
