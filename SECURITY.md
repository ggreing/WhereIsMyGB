# Security Policy

## Supported versions

The project is pre-alpha. Only the latest commit on `main` and the latest release (once one
exists) receive fixes.

## Reporting a vulnerability

Please report privately through **GitHub private vulnerability reporting**: open this
repository's **Security** tab and choose **Report a vulnerability**. Do not open a public issue,
pull request or discussion for a security problem.

Include, where possible:

- the version (`whereismygb --version`) and the output of `whereismygb doctor`;
- the exact command you ran and what happened;
- the affected path pattern (you may anonymize user names), file system and drive type.

We aim to acknowledge reports within 7 days and will keep you informed while we work on a fix.
Credit is given in the release notes unless you prefer otherwise.

## What counts as a security issue

This tool moves files, so **unsafe cleanup suggestions are security issues**, not ordinary bugs.
Please report these privately:

- A rule, verdict or the AI analysis marks something as selectable or `safe` / `likely safe`
  that holds user data, credentials, certificates (for example NPKI), keys, wallets, virtual
  disks, mail stores or system files.
- Anything that can be **permanently deleted** instead of moved to the recycle bin, or a
  location where the fail-closed checks do not refuse (network drives, FAT/exFAT,
  `NukeOnDelete`, over-capacity, SUBST, folder mounts, long paths, elevated runs).
- Path confusion: junctions, symlinks, 8.3 names, case changes or race conditions (TOCTOU)
  that make the executor act on a different item than the one shown.
- Anything that sends data off the machine without consent, or sends unmasked paths or file
  contents to a remote AI provider.
- API keys appearing in logs, configuration files or diagnostic bundles.
- Tampered release artifacts: files that fail the `SHA256SUMS` or build-provenance check
  (the v0.0.x previews are not code-signed yet, and that alone is not a vulnerability).

Low-impact misclassifications that cannot cause data loss may use the public
"Dangerous suggestion" issue form instead.
