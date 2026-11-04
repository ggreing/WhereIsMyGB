# Built-in rule catalog

Declarative YAML rules shipped with each signed release, one file per area
(`windows.yaml`, `browser.yaml`, `apps.yaml`, `dev.yaml`, `ml.yaml`, `downloads.yaml`,
`korea.yaml`, `generic.yaml`). The format, validation steps and review policy are
specified in [DESIGN §6.3](../../../../docs/DESIGN.md); decisions taken while implementing
them are in DESIGN §6.6.

- Every rule needs `references` or `verified_on`, an English and Korean `name` and
  `regeneration_note`.
- `native_cleanup` is an id from `rules/native.py`; command text never lives here.
- Rules whose paths are not verified on a real machine stay `review` and `enabled: false`.
- Changing a rule changes the selectable/default-selected snapshot in
  `tests/test_rules_engine.py`; update it on purpose.

Rules are never downloaded at runtime (ADR-0007).
