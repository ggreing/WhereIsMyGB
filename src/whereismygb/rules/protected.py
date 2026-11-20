r"""Layer [1]: the protected list (DESIGN §6.2, §6.6).

A protected folder protects its whole subtree; a protected file protects itself. Both make
every ancestor non-selectable (``rules.engine`` computes that in one bottom-up pass). The
list, built from the judge context (known folders, profile, whereismygb folders) and from every
profile root found in the tree:

* system: ``%WINDIR%``, ``Program Files*`` (any drive root child), ``ProgramData\Package
  Cache``, ``System Volume Information``, ``$Recycle.Bin``, ``pagefile.sys`` /
  ``hiberfil.sys`` / ``swapfile.sys`` at a drive root;
* credentials and security: ``%APPDATA%\Microsoft\{Protect,Credentials,Crypto,
  SystemCertificates}``, ``%LOCALAPPDATA%\Microsoft\{Credentials,Vault}``, ``~\.ssh``,
  ``~\.gnupg``, ``%APPDATA%\gnupg``, ``~\.aws``, ``~\.azure``, ``~\.kube``, every folder
  named ``NPKI``, ``GPKI`` or ``EPKI`` (Korean public-key certificates, wherever they are),
  password-manager data (KeePass, KeePassXC, Bitwarden, 1Password folders, ``*.opvault``
  folders, ``*.kdbx``, ``*.kdb``, ``*.psafe3``, ``*.enpassdb``), private keys anywhere
  (``*.ppk``, ``*.pem``, ``*.key``), cryptocurrency wallets (Bitcoin, Electrum, Ethereum,
  Exodus, atomic folders and ``wallet.dat``);
* virtual disks ``*.vhd``, ``*.vhdx``, ``*.avhd``, ``*.avhdx``, ``*.vmdk``, ``*.vdi``,
  ``*.qcow2`` (also ancestor protection markers);
* Outlook data ``*.pst``, ``*.ost``, and the Office folders inside INetCache
  (``Content.Outlook``: opened attachments, often the only edited copy; ``Content.Word``:
  recovery files; ``Content.MSO``);
* tools: ``~\.cargo\bin``, whereismygb's own data/cache/log folders and the folders whereismygb runs
  from (``sys.prefix``, ``sys.base_prefix``, the package folder; ``rules.context``).

Everything beyond DESIGN §6.2's excerpt only makes the verdict stricter.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Iterable
from dataclasses import dataclass

from whereismygb.rules import keys
from whereismygb.rules.context import JudgeContext
from whereismygb.rules.tree import TreeView

__all__ = [
    "PACKAGE_SOFT_EXTS",
    "ProtectedSpec",
    "build_protected",
    "dir_protection",
    "file_protection",
    "in_package_tree",
]

# Reason codes, stored in ``finding.block_reason`` of protected findings.
SYSTEM = "protected:system"
CREDENTIALS = "protected:credentials"
VIRTUAL_DISK = "protected:virtual_disk"
MAIL_DATA = "protected:mail_data"
OFFICE_DATA = "protected:office_data"
TOOL = "protected:tool"
WALLET = "protected:wallet"
PAGING = "protected:paging_file"
HIBERNATION = "protected:hibernation_file"

#: Reason -> native command id shown as guidance for big protected items.
GUIDANCE: dict[str, str] = {
    VIRTUAL_DISK: "docker_prune_compact",
    HIBERNATION: "powercfg_hibernate_off",
}

_Entries = tuple[tuple[tuple[str, ...], str], ...]

_ROAMING: _Entries = (
    (("Microsoft", "Protect"), CREDENTIALS),
    (("Microsoft", "Credentials"), CREDENTIALS),
    (("Microsoft", "Crypto"), CREDENTIALS),
    (("Microsoft", "SystemCertificates"), CREDENTIALS),
    (("gnupg",), CREDENTIALS),
    (("KeePass",), CREDENTIALS),
    (("KeePassXC",), CREDENTIALS),
    (("Bitwarden",), CREDENTIALS),
    (("1Password",), CREDENTIALS),
    (("Bitcoin",), WALLET),
    (("Electrum",), WALLET),
    (("Ethereum",), WALLET),
    (("Exodus",), WALLET),
    (("atomic",), WALLET),
)
_LOCAL: _Entries = (
    (("Microsoft", "Credentials"), CREDENTIALS),
    (("Microsoft", "Vault"), CREDENTIALS),
    (("1Password",), CREDENTIALS),
    (("Microsoft", "Windows", "INetCache", "Content.Outlook"), OFFICE_DATA),
    (("Microsoft", "Windows", "INetCache", "Content.Word"), OFFICE_DATA),
    (("Microsoft", "Windows", "INetCache", "Content.MSO"), OFFICE_DATA),
)
_LOCAL_LOW: _Entries = ((("NPKI",), CREDENTIALS),)
_PROFILE: _Entries = (
    ((".ssh",), CREDENTIALS),
    ((".gnupg",), CREDENTIALS),
    ((".aws",), CREDENTIALS),
    ((".azure",), CREDENTIALS),
    ((".kube",), CREDENTIALS),
    ((".cargo", "bin"), TOOL),
)
_PROGRAM_DATA: _Entries = ((("Package Cache",), SYSTEM),)

_DIR_NAMES: dict[str, str] = {"npki": CREDENTIALS, "gpki": CREDENTIALS, "epki": CREDENTIALS}
_DIR_GLOBS: tuple[tuple[str, str], ...] = (("*.opvault", CREDENTIALS),)
_ROOT_CHILD_GLOBS: tuple[tuple[str, str], ...] = (
    ("program files*", SYSTEM),
    ("system volume information", SYSTEM),
    ("$recycle.bin", SYSTEM),
)
_FILE_EXTS: dict[str, str] = {
    "vhd": VIRTUAL_DISK,
    "vhdx": VIRTUAL_DISK,
    "avhd": VIRTUAL_DISK,
    "avhdx": VIRTUAL_DISK,
    "vmdk": VIRTUAL_DISK,
    "vdi": VIRTUAL_DISK,
    "qcow2": VIRTUAL_DISK,
    "pst": MAIL_DATA,
    "ost": MAIL_DATA,
    "kdbx": CREDENTIALS,
    "kdb": CREDENTIALS,
    "psafe3": CREDENTIALS,
    "enpassdb": CREDENTIALS,
    "opvault": CREDENTIALS,
    "ppk": CREDENTIALS,
    "pem": CREDENTIALS,
    "key": CREDENTIALS,
}
_FILE_NAMES: dict[str, str] = {"wallet.dat": WALLET}
_ROOT_FILE_NAMES: dict[str, str] = {
    "pagefile.sys": PAGING,
    "swapfile.sys": PAGING,
    "hiberfil.sys": HIBERNATION,
}


@dataclass(frozen=True, slots=True)
class ProtectedSpec:
    subtree_keys: dict[str, str]
    """Key -> reason: the folder and everything below it."""
    dir_names: dict[str, str]
    dir_globs: tuple[tuple[str, str], ...]
    root_child_globs: tuple[tuple[str, str], ...]
    file_exts: dict[str, str]
    file_names: dict[str, str]
    root_file_names: dict[str, str]

    @property
    def interest_exts(self) -> frozenset[str]:
        return frozenset(self.file_exts)

    @property
    def interest_names(self) -> frozenset[str]:
        return (
            frozenset(self.file_names)
            | frozenset(self.root_file_names)
            | frozenset(_PACKAGE_MARKERS)
        )


def _under(base: str | None, entries: _Entries) -> dict[str, str]:
    if not base:
        return {}
    segs = keys.split_key(base)
    return {
        keys.join_key(segs + tuple(keys.fold(s) for s in suffix)): reason
        for suffix, reason in entries
    }


def _profile_layout(profile: str) -> dict[str, str]:
    """The profile-relative entries for one profile root key (default AppData layout)."""
    segs = keys.split_key(profile)
    out = _under(profile, _PROFILE)
    appdata = segs + ("appdata",)
    out.update(_under(keys.join_key(appdata + ("roaming",)), _ROAMING))
    out.update(_under(keys.join_key(appdata + ("local",)), _LOCAL))
    out.update(_under(keys.join_key(appdata + ("locallow",)), _LOCAL_LOW))
    return out


def build_protected(ctx: JudgeContext, extra_profiles: Iterable[str] = ()) -> ProtectedSpec:
    """The protected list for this context (see module docstring).

    ``extra_profiles`` are profile root keys found in the tree by their layout; they get
    the same profile-relative entries as the context profile (defence in depth when a
    path in the context does not match the tree's canonical keys).
    """
    subtree: dict[str, str] = {}
    for name in ("Windows", "ProgramFiles", "ProgramFilesX86"):
        k = ctx.known_key(name)
        if k:
            subtree[k] = SYSTEM
    subtree.update(_under(ctx.known_key("ProgramData"), _PROGRAM_DATA))
    for profile in (ctx.profile_key, *extra_profiles):
        if profile:
            subtree.update(_profile_layout(profile))
    # Known folders win over the default layout (redirected AppData).
    subtree.update(_under(ctx.known_key("RoamingAppData"), _ROAMING))
    subtree.update(_under(ctx.known_key("LocalAppData"), _LOCAL))
    subtree.update(_under(ctx.known_key("LocalAppDataLow"), _LOCAL_LOW))
    subtree.update(_under(ctx.profile_key, _PROFILE))
    for k in ctx.tool_dir_keys:
        subtree[k] = TOOL
    return ProtectedSpec(
        subtree_keys=subtree,
        dir_names=dict(_DIR_NAMES),
        dir_globs=_DIR_GLOBS,
        root_child_globs=_ROOT_CHILD_GLOBS,
        file_exts=dict(_FILE_EXTS),
        file_names=dict(_FILE_NAMES),
        root_file_names=dict(_ROOT_FILE_NAMES),
    )


#: Key-file extensions that are protected individually everywhere but, inside a package
#: or dependency tree, do not make their ancestors non-selectable (packages ship test
#: certificates; DESIGN §6.6). Every other protected file keeps full ancestor protection.
PACKAGE_SOFT_EXTS: frozenset[str] = frozenset({"pem", "key", "ppk"})
_PACKAGE_DIR_NAMES = frozenset({"node_modules", "site-packages", "dist-packages"})
_PACKAGE_DIR_PAIRS = frozenset(
    {(".cargo", "registry"), ("pkg", "mod"), (".gradle", "caches"), (".m2", "repository")}
)
_VENV_MARKER = "pyvenv.cfg"
_VENDOR_MARKERS = ("go.mod", "composer.json")
_PACKAGE_MARKERS = (_VENV_MARKER, *_VENDOR_MARKERS)


def in_package_tree(tree: TreeView, dir_id: int) -> bool:
    """The folder ``dir_id`` is (inside) a package or dependency tree: ``node_modules``,
    ``site-packages``, ``dist-packages``, ``.cargo\\registry``, Go ``pkg\\mod``,
    ``.gradle\\caches``, ``.m2\\repository`` (by path segments, so folders above the scan
    root count), a virtual environment root (holds ``pyvenv.cfg``) or a ``vendor`` folder
    whose parent holds ``go.mod`` or ``composer.json`` (in the tree)."""
    node = tree.dirs[dir_id]
    segs = keys.split_key(node.key)
    if any(s in _PACKAGE_DIR_NAMES for s in segs):
        return True
    if any(pair in _PACKAGE_DIR_PAIRS for pair in zip(segs, segs[1:], strict=False)):
        return True
    for d in (node, *tree.ancestors(node)):
        if tree.has_entry(d.id, _VENV_MARKER):
            return True
        pid = d.parent_id
        vendor = d.name == "vendor" and pid is not None and pid in tree.dirs
        if vendor and pid is not None and any(tree.has_entry(pid, m) for m in _VENDOR_MARKERS):
            return True
    return False


def dir_protection(
    key: str, name: str, parent_is_drive_root: bool, spec: ProtectedSpec
) -> str | None:
    """Reason a folder protects itself and its subtree, or None."""
    reason = spec.subtree_keys.get(key)
    if reason is not None:
        return reason
    reason = spec.dir_names.get(name)
    if reason is not None:
        return reason
    for glob, why in spec.dir_globs:
        if fnmatch.fnmatchcase(name, glob):
            return why
    if parent_is_drive_root:
        for glob, why in spec.root_child_globs:
            if fnmatch.fnmatchcase(name, glob):
                return why
    return None


def file_protection(
    name_key: str, ext: str | None, dir_is_drive_root: bool, spec: ProtectedSpec
) -> str | None:
    """Reason a file is protected, or None."""
    if ext is not None and ext in spec.file_exts:
        return spec.file_exts[ext]
    reason = spec.file_names.get(name_key)
    if reason is not None:
        return reason
    if dir_is_drive_root:
        return spec.root_file_names.get(name_key)
    return None
