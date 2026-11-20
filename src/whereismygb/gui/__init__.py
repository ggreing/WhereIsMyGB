"""Desktop GUI of WhereIsMyGB (Qt via PySide6; optional extra ``gui``, ADR-0010).

Layers (DESIGN §10.5):

* :mod:`.backend` and :mod:`.presenter`: plain Python (no Qt). The backend calls the
  UI-neutral services the CLI uses (``scan.service``, ``session``); the presenter turns
  their results into view models and holds every rule about what may be checked.
* :mod:`.aiservice` and :mod:`.aiview`: the AI labeller's seam and texts (no Qt);
  :mod:`.aicontrol` and :mod:`.aiwidgets`: the settings page, the consent dialogs and the
  results page's AI line (DESIGN §10.5 〔AI GUI 결정〕).
* :mod:`.tasks` and :mod:`.window`: thin Qt widgets and ``QThread`` workers.
* :mod:`.app`: the entry point (``whereismygb-gui``, ``whereismygb gui``, ``python -m
  whereismygb.gui``). It imports Qt only when it runs.

Importing ``whereismygb`` or its CLI never imports Qt.
"""
