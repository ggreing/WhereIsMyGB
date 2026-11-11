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
  Exception: `explain_only` rules that only recognise something (for example the game
  installs in `games.yaml`) may ship enabled while unverified. They can never make
  anything selectable, and a wrong match only adds an explanation (folded into a `trash`
  target it can only make that verdict stricter). Write the verdict a disabled rule is
  meant to get after verification in a comment next to it.
- `games.yaml` (ADR-0011): games installed by launchers are `review` + `explain_only`
  (Storage Advisor never moves a game; the note says how to uninstall it in its
  launcher). Where a launcher keeps games in its own folder the rule anchors on that
  folder with `unit: child_dirs` (one item per game: `steamapps/common`, `Riot Games`,
  `Ubisoft Game Launcher/games`, `GOG Galaxy/Games`, `GOG Games`, `XboxGames`); where the
  location is free it uses `kind: marker_dir` and the marker the launcher writes into every
  game folder (`.egstore`, `.build.info` / `.product.db`, `__Installer`). `marker_dir` is
  only accepted for `explain_only` / `native_command` rules below `never`. The shader and
  download caches (Steam, NVIDIA, AMD) move files and therefore ship disabled until checked
  on a real machine. Shader caches are rebuilt by the driver or Steam (the next game start
  may stutter). The NVIDIA and AMD caches (`cache.nvidia_dx`, `cache.amd_dx`) are matched
  as `contents` with a 24-hour window, so files in use or written lately are left alone;
  intended verdict: safe, not default-selected. The Steam folders are whole `dir` targets
  that need Steam closed (`requires_closed: steam.exe`): `game.steam_shadercache` is meant
  to become likely_safe, `game.steam_downloading` stays review (paused downloads restart
  from zero).
- `unit: child_dirs` on a `project_artifact` rule with `risk: never` keeps the matched
  folder itself as the target, so everything in it stays covered. In user files,
  `cachedir_tag` + `unit: child_dirs` is accepted with its old meaning (the tagged folder
  is one item) and reported as `user_rule_adjusted`; the built-in catalog refuses it.
- Changing a rule changes the selectable/default-selected snapshot in
  `tests/test_rules_engine.py`; update it on purpose.

Rules are never downloaded at runtime (ADR-0007).
