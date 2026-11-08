"""Desktop GUI of Storage Advisor (Qt via PySide6; optional extra ``gui``, ADR-0010).

Layers (DESIGN §10.5):

* :mod:`.backend` and :mod:`.presenter`: plain Python (no Qt). The backend calls the
  UI-neutral services the CLI uses (``scan.service``, ``session``); the presenter turns
  their results into view models and holds every rule about what may be checked.
* :mod:`.tasks` and :mod:`.window`: thin Qt widgets and ``QThread`` workers.
* :mod:`.app`: the entry point (``stadv-gui``, ``stadv gui``, ``python -m
  storage_advisor.gui``). It imports Qt only when it runs.

Importing ``storage_advisor`` or its CLI never imports Qt.
"""
