"""The Windows installer build (ADR-0010): Inno Setup script, PyInstaller specs, Qt trimming,
bundle checks, GUI smoke checks and the app icon. Static and pure checks only; release.yml
and ci.yml build the bundle and compile the installer (which is never run)."""

from __future__ import annotations

import ast
import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
ISS_PATH = ROOT / "packaging" / "installer" / "whereismygb.iss"
APP_ID = "{{C133E468-B666-45E8-B5C7-4E703DD73951}"


def load(rel: str) -> ModuleType:
    path = ROOT / "packaging" / rel
    spec = importlib.util.spec_from_file_location(f"_inst_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# --- Inno Setup script ---------------------------------------------------------------------------


def iss_sections() -> dict[str, list[str]]:
    """Section name (lower case) -> non-comment lines of the script ([Code] kept as is)."""
    text = ISS_PATH.read_text(encoding="utf-8-sig")
    sections: dict[str, list[str]] = {}
    current = ""
    for raw in text.splitlines():
        line = raw.strip()
        if current != "code" and (not line or line.startswith((";", "#"))):
            continue
        if current != "code" and line.startswith("[") and line.endswith("]"):
            current = line[1:-1].lower()
            sections.setdefault(current, [])
            continue
        sections.setdefault(current, []).append(line)
    return sections


def iss_setup() -> dict[str, str]:
    out: dict[str, str] = {}
    for line in iss_sections()["setup"]:
        key, _, value = line.partition("=")
        assert key.strip() not in out, f"duplicate [Setup] directive {key}"
        out[key.strip()] = value.strip()
    return out


def iss_entries(section: str) -> list[dict[str, str]]:
    """``Name: "x"; Flags: a b`` lines as dicts (parameter names in lower case)."""
    entries = []
    for line in iss_sections().get(section, []):
        entry: dict[str, str] = {}
        for part in line.split("; "):
            key, _, value = part.partition(":")
            entry[key.strip().lower()] = value.strip().strip('"')
        entries.append(entry)
    return entries


def test_iss_is_utf8_with_bom() -> None:
    raw = ISS_PATH.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    raw.decode("utf-8")


def test_iss_installs_per_user_without_elevation() -> None:
    setup = iss_setup()
    assert setup["PrivilegesRequired"] == "lowest"
    assert "PrivilegesRequiredOverridesAllowed" not in setup  # no "for all users" dialog
    assert setup["DefaultDirName"] == "{autopf}\\{#AppName}"
    assert setup["DisableProgramGroupPage"] == "yes"
    assert setup["ArchitecturesAllowed"] == "x64compatible"
    assert setup["ArchitecturesInstallIn64BitMode"] == "x64compatible"
    assert setup["MinVersion"] == "10.0"
    assert setup["WizardStyle"] == "modern"
    assert setup["CloseApplications"] == "yes"
    assert setup["OutputBaseFilename"] == "WhereIsMyGB-{#AppVersion}-setup-x64"
    assert setup["AppPublisher"] == "ggreing"
    assert setup["AppVersion"] == "{#AppVersion}"
    assert setup["UninstallDisplayIcon"] == "{app}\\{#AppExe}"
    text = ISS_PATH.read_text(encoding="utf-8-sig")
    assert '#define AppName "WhereIsMyGB"' in text
    assert '#define AppExe "WhereIsMyGB-App.exe"' in text
    assert '#define RepoUrl "https://github.com/ggreing/WhereIsMyGB"' in text


def test_iss_app_id_never_changes() -> None:
    # A new AppId turns upgrades into side-by-side installs: never change it.
    assert iss_setup()["AppId"] == APP_ID


def test_iss_never_touches_hklm_or_anything_outside_app() -> None:
    sections = iss_sections()
    text = "\n".join(line for lines in sections.values() for line in lines)  # no ; comments
    for forbidden in ("HKLM", "HKEY_LOCAL_MACHINE", "HKA", "HKCR", "HKU", "{commonpf", "{sys}"):
        assert not re.search(rf"{re.escape(forbidden)}\b", text), forbidden
    assert "registry" not in sections  # PATH is edited in [Code], entry by entry
    assert "uninstalldelete" not in sections
    for entry in iss_entries("installdelete"):
        assert "*" not in entry["name"] and "?" not in entry["name"], entry
        assert entry["name"] in ALLOWED_INSTALL_DELETE, entry
        assert (entry["type"], entry.get("check")) == ALLOWED_INSTALL_DELETE[entry["name"]], entry
    code = "\n".join(sections["code"])
    writes = [ln for ln in code.splitlines() if re.search(r"\bReg(Write|Delete)\w*\(", ln)]
    assert writes and all("(HKCU, EnvironmentKey, 'Path'" in ln for ln in writes), writes
    for call in ("DelTree", "DeleteFile", "RemoveDir", "RenameFile", "Exec("):
        assert call not in code, call


# Everything [InstallDelete] may remove: (type, check) per name. {app}\_internal and the
# local AI engine folder {app}\engine on an upgrade, and an old-name ("Storage Advisor"
# before ADR-0012, "WhereDidMyGBGo" before ADR-0013) install's own files and shortcuts.
ALLOWED_INSTALL_DELETE = {
    "{app}\\_internal": ("filesandordirs", "IsUpgrade"),
    "{app}\\engine": ("filesandordirs", "IsUpgrade"),
    "{code:LegacyAppDir}\\_internal": ("filesandordirs", "IsLegacyUpgrade"),
    "{code:LegacyAppDir}\\{#Legacy1Exe}": ("files", "IsLegacyUpgrade"),
    "{code:LegacyAppDir}\\{#Legacy1CliExe}": ("files", "IsLegacyUpgrade"),
    "{code:LegacyAppDir}\\{#Legacy2Exe}": ("files", "IsLegacyUpgrade"),
    "{code:LegacyAppDir}\\{#Legacy2CliExe}": ("files", "IsLegacyUpgrade"),
    "{code:LegacyAppDir}\\unins000.exe": ("files", "IsLegacyUpgrade"),
    "{code:LegacyAppDir}\\unins000.dat": ("files", "IsLegacyUpgrade"),
    "{code:LegacyAppDir}": ("dirifempty", "IsLegacyUpgrade"),
    "{autoprograms}\\{#Legacy1Name}.lnk": ("files", "IsLegacyInstall"),
    "{autodesktop}\\{#Legacy1Name}.lnk": ("files", "IsLegacyInstall"),
    "{autoprograms}\\{#Legacy2Name}.lnk": ("files", "IsLegacyInstall"),
    "{autodesktop}\\{#Legacy2Name}.lnk": ("files", "IsLegacyInstall"),
}


def iss_function(name: str) -> str:
    """The text of one ``[Code]`` function or procedure, up to its closing ``end;``."""
    code = "\n".join(iss_sections()["code"])
    match = re.search(rf"^(?:function|procedure) {name}\b.*?^end;$", code, re.MULTILINE | re.DOTALL)
    assert match is not None, name
    return match.group(0)


def test_iss_uninstall_deletes_an_empty_user_path() -> None:
    """Removing the only PATH entry deletes HKCU\\Environment\\Path instead of leaving an
    empty value (also when only ';' and spaces are left); otherwise the rest of the PATH is
    written back."""
    body = iss_function("RemovePathEntry")
    lines = [ln.strip() for ln in body.splitlines()]
    i = lines.index("if NoEntries(Kept) then")
    assert lines[i + 1] == "Result := RegDeleteValue(HKCU, EnvironmentKey, 'Path')"
    assert lines[i + 2] == "else"
    assert (
        lines[i + 3] == "Result := RegWriteExpandStringValue(HKCU, EnvironmentKey, 'Path', Kept);"
    )
    # nothing is written or deleted unless the entry was really there
    assert (
        lines.index("if not Removed then") < i
        and lines[lines.index("if not Removed then") + 1] == "Exit;"
    )
    assert body.count("RegWrite") == 1 and body.count("RegDelete") == 1
    no_entries = [ln.strip() for ln in iss_function("NoEntries").splitlines()]
    assert "StringChangeEx(Rest, ';', '', True);" in no_entries
    assert "Result := Trim(Rest) = '';" in no_entries
    # the uninstaller broadcasts the change only when the PATH was edited
    uninstall = iss_function("CurUninstallStepChanged")
    assert (
        "if RemoveAppFromPath() then" in uninstall and "BroadcastEnvironmentChange();" in uninstall
    )


def test_iss_upgrades_the_old_name_install_into_the_new_folder() -> None:
    """ADR-0012/0013: same AppId (an upgrade, not a second install), but a "Storage
    Advisor" or "WhereDidMyGBGo" install moves to {autopf}\\WhereIsMyGB and leaves no old
    exe, uninstaller or shortcut behind; later upgrades keep their folder."""
    setup = iss_setup()
    assert setup["AppId"] == APP_ID
    assert setup["UsePreviousAppDir"] == "not IsLegacyInstall"
    assert setup["DisableDirPage"] == "auto"
    assert "UninstallFilesDir" not in setup  # {app}: the uninstaller moves with the app
    text = ISS_PATH.read_text(encoding="utf-8-sig")
    for define in (
        '#define Legacy1Name "Storage Advisor"',
        '#define Legacy1Exe "StorageAdvisor.exe"',
        '#define Legacy1CliExe "stadv.exe"',
        '#define Legacy1MoveMutex "StorageAdvisor.MoveInProgress"',
        '#define Legacy1DataDir "stadv"',
        '#define Legacy2Name "WhereDidMyGBGo"',
        '#define Legacy2Exe "WhereDidMyGBGo.exe"',
        '#define Legacy2CliExe "wheremygb.exe"',
        '#define Legacy2MoveMutex "WhereDidMyGBGo.MoveInProgress"',
        '#define Legacy2DataDir "WhereDidMyGBGo"',
    ):
        assert define in text, define
    # The old folder comes from Inno's own uninstall key of this AppId, read only, once.
    guid = APP_ID.strip("{}")
    assert f"Uninstall\\{{{guid}}}_is1';" in text
    legacy = [ln.strip() for ln in iss_function("GetLegacyDir").splitlines()]
    assert "if not LegacyChecked then" in legacy
    assert "if RegQueryStringValue(HKCU, UninstallKey, 'Inno Setup: App Path', Dir) then" in legacy
    # It counts only while it still holds an old app exe, which also tells which old name.
    for check in (
        "if FileExists(AddBackslash(Dir) + '{#Legacy2Exe}') then",
        "else if FileExists(AddBackslash(Dir) + '{#Legacy1Exe}') then",
    ):
        n = check.split("{#Legacy")[1][0]
        i = legacy.index(check)
        assert legacy[i + 2 : i + 5] == [
            "LegacyDir := Dir;",
            f"LegacyName := '{{#Legacy{n}Name}}';",
            f"LegacyDataDir := '{{#Legacy{n}DataDir}}';",
        ]
    upgrade = iss_function("IsLegacyUpgrade")
    assert "not SameDir(GetLegacyDir(), ExpandConstant('{app}'))" in upgrade
    # Without an old folder the {code:} constant never names a real folder.
    folder = [ln.strip() for ln in iss_function("LegacyAppDir").splitlines()]
    i = folder.index("if IsLegacyUpgrade() then")
    assert folder[i + 1] == "Result := GetLegacyDir()"
    assert folder[i + 3] == "Result := ExpandConstant('{tmp}\\no-legacy-install');"
    assert "IsLegacyInstall()" in iss_function("InitializeSetup")  # cached before installing
    # Its PATH entry goes; the finish page says where its data still is.
    post = iss_function("CurStepChanged")
    assert "if IsLegacyUpgrade() then" in post and "RemovePathEntry(GetLegacyDir());" in post
    page = iss_function("CurPageChanged")
    assert "CustomMessage('LegacyUpgraded')" in page
    assert "LegacyDataDir, LegacyName]);" in page
    assert "WizardForm.RunList.Top := WizardForm.RunList.Top + Grown;" in page
    custom = {ln.partition("=")[0]: ln.partition("=")[2] for ln in iss_sections()["custommessages"]}
    for lang in ("en", "ko", "ja"):
        assert (
            "%1" in custom[f"{lang}.LegacyUpgraded"]
            and "%2" in custom[f"{lang}.LegacyUpgraded"]
            and "WhereIsMyGB" in custom[f"{lang}.LegacyUpgraded"]
        )


def test_iss_data_folder_is_the_apps() -> None:
    from whereismygb.core.appdirs import APP_NAME

    text = ISS_PATH.read_text(encoding="utf-8-sig")
    assert f'#define AppName "{APP_NAME}"' in text
    assert "ExpandConstant('{localappdata}\\{#AppName}')" in iss_function("CurUninstallStepChanged")


def test_iss_files_icons_run_and_tasks() -> None:
    files = iss_entries("files")
    assert [f["destdir"] for f in files] == ["{app}"]
    assert "recursesubdirs" in files[0]["flags"]
    icons = iss_entries("icons")
    assert {i["name"] for i in icons} == {
        "{autoprograms}\\{#AppName}",
        "{autodesktop}\\{#AppName}",
    }
    assert all(i["filename"] == "{app}\\{#AppExe}" for i in icons)
    assert all(i["appusermodelid"] == "{#AppUserModelID}" for i in icons)
    desktop = next(i for i in icons if i["name"].startswith("{autodesktop}"))
    assert desktop["tasks"] == "desktopicon"
    tasks = {t["name"]: t for t in iss_entries("tasks")}
    assert set(tasks) == {"desktopicon", "addtopath"}
    assert all("unchecked" in t["flags"].split() for t in tasks.values())
    (run,) = iss_entries("run")
    assert run["filename"] == "{app}\\{#AppExe}"
    flags = run["flags"].split()
    assert {"postinstall", "nowait", "skipifsilent"} <= set(flags) and "unchecked" not in flags


def test_iss_app_user_model_id_matches_the_app() -> None:
    from whereismygb.gui.app import APP_ID as RUNTIME_ID

    text = ISS_PATH.read_text(encoding="utf-8-sig")
    assert f'#define AppUserModelID "{RUNTIME_ID}"' in text


def test_iss_languages_and_messages() -> None:
    langs = {e["name"]: e["messagesfile"] for e in iss_entries("languages")}
    assert langs == {
        "en": "compiler:Default.isl",
        "ko": "compiler:Languages\\Korean.isl",
        "ja": "compiler:Languages\\Japanese.isl",
    }
    keys: dict[str, set[str]] = {}
    for line in iss_sections()["custommessages"]:
        name, _, _ = line.partition("=")
        lang, _, key = name.partition(".")
        keys.setdefault(lang, set()).add(key)
    assert (
        keys["en"]
        == keys["ko"]
        == keys["ja"]
        == {
            "CommandLine",
            "AddToPath",
            "DataKept",
            "MoveInProgress",
            "MoveInProgressUninstall",
            "LegacyUpgraded",
        }
    )
    messages: dict[str, set[str]] = {}
    for line in iss_sections()["messages"]:
        name, _, _ = line.partition("=")
        lang, _, key = name.partition(".")
        messages.setdefault(lang, set()).add(key)
    assert (
        messages["en"]
        == messages["ko"]
        == messages["ja"]
        == {"WelcomeLabel2", "SetupAppRunningError", "UninstallAppRunningError"}
    )


def test_iss_referenced_files_exist() -> None:
    setup = iss_setup()
    rel = setup["SetupIconFile"].replace("{#RepoRoot}\\", "").replace("\\", "/")
    assert (ROOT / rel).is_file()
    assert "LicenseFile" not in setup  # per language, in [Languages]


INSTALLER_DOCS = ROOT / "packaging" / "installer" / "docs"


def test_iss_wizard_pages_per_language() -> None:
    text = ISS_PATH.read_text(encoding="utf-8-sig")
    # Welcome, licence, information and folder pages are all shown.
    setup = iss_setup()
    assert setup["DisableWelcomePage"] == "no"
    assert setup["DisableReadyPage"] == "no"
    assert setup["DisableDirPage"] == "auto"
    for lang in ("en", "ko", "ja"):
        line = next(ln for ln in text.splitlines() if ln.startswith(f'Name: "{lang}";'))
        assert f'LicenseFile: "docs\\license-{lang}.txt"' in line
        assert f'InfoBeforeFile: "docs\\info-before-{lang}.txt"' in line
        assert f"{lang}.WelcomeLabel2=" in text


@pytest.mark.parametrize("lang", ["en", "ko", "ja"])
def test_installer_licence_page_carries_mit_and_third_party(lang: str) -> None:
    raw = (INSTALLER_DOCS / f"license-{lang}.txt").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # Inno reads UTF-8 only with a BOM
    text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    mit = (ROOT / "LICENSE").read_text(encoding="utf-8").replace("\r\n", "\n").strip()
    assert mit in text  # the legal text verbatim, in sync with LICENSE
    for needle in ("LGPL-3.0", "6.12.0", "PSF-2.0", "Inno Setup", "THIRD_PARTY_NOTICES.md"):
        assert needle in text


@pytest.mark.parametrize("lang", ["en", "ko", "ja"])
def test_installer_info_page_covers_required_topics(lang: str) -> None:
    raw = (INSTALLER_DOCS / f"info-before-{lang}.txt").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    # Where it installs, where data lives, registry scope, and the project page.
    for needle in (
        "%LOCALAPPDATA%\\Programs\\WhereIsMyGB",
        "%LOCALAPPDATA%\\WhereIsMyGB",
        "HKCU",
        "HKLM",
        "SmartScreen",
        "https://github.com/ggreing/WhereIsMyGB",
    ):
        assert needle in text
    # does / never does / privacy / permissions / installed / uninstall / notes
    assert text.count("■") == 7


def test_installer_tool_pins_agree() -> None:
    build = load("build_installer.py")
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert f'INNO_VERSION: "{build.INNO_SETUP_VERSION}"' in release
    assert f"INNO_URL: {build.INNO_SETUP_URL}" in release
    assert f"INNO_SHA256: {build.INNO_SETUP_SHA256}" in release
    assert build.INNO_SETUP_PUBLISHER.replace(".", "\\.") in release
    assert "*.zip *.exe" in release  # SHA256SUMS (and so the attestation) cover the setup
    assert "release/*.exe" in release  # and it is attached to the draft release


def test_build_installer_helpers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    build = load("build_installer.py")
    # Hermetic: a real portable ISCC under the repo's build/tools must not win the lookup.
    monkeypatch.setattr(build, "ROOT", tmp_path / "repo")
    assert build.numeric_version("0.0.1") == "0.0.1.0"
    assert build.numeric_version("0.1.0rc1") == "0.1.0.0"
    with pytest.raises(ValueError, match="release version"):
        build.numeric_version("dev")
    assert build.setup_name("0.0.1") == "WhereIsMyGB-0.0.1-setup-x64.exe"
    iscc = tmp_path / "Inno Setup 6" / "ISCC.exe"
    iscc.parent.mkdir()
    iscc.write_bytes(b"")
    assert build.find_iscc(None, {"ISCC": str(iscc), "PATH": ""}) == iscc
    assert build.find_iscc(str(iscc), {"PATH": ""}) == iscc
    assert build.find_iscc(None, {"ProgramFiles(x86)": str(tmp_path), "PATH": ""}) == iscc
    portable = tmp_path / "repo" / "build" / "tools" / "innosetup" / "ISCC.exe"
    portable.parent.mkdir(parents=True)
    portable.write_bytes(b"")
    assert build.find_iscc(None, {"ProgramFiles(x86)": str(tmp_path), "PATH": ""}) == portable
    size, count = build.tree_size(tmp_path / "Inno Setup 6")
    assert (size, count) == (0, 1)


# --- PyInstaller specs ---------------------------------------------------------------------------


def spec_list(text: str, name: str) -> list[str]:
    match = re.search(rf"^{name} = (\[.*?\])$", text, re.MULTILINE | re.DOTALL)
    assert match is not None, name
    value = ast.literal_eval(match.group(1))
    assert isinstance(value, list)
    return value


def test_gui_spec_is_windowed_onedir_with_icon_and_licences() -> None:
    text = (ROOT / "packaging" / "pyinstaller" / "whereismygb-app.spec").read_text(encoding="utf-8")
    assert text.count("exclude_binaries=True") == 2  # both exes are onedir
    assert "COLLECT(" in text and 'name="WhereIsMyGB",' in text
    gui = text[text.index("gui_exe = EXE(") : text.index("cli = Analysis(")]
    cli = text[text.index("cli_exe = EXE(") : text.index("coll = COLLECT(")]
    assert "console=False" in gui and 'name="WhereIsMyGB-App"' in gui
    # Windows file names ignore case: the two exes share one folder, so their names must
    # differ case-insensitively (ADR-0013: WhereIsMyGB.exe would overwrite whereismygb.exe).
    names = [re.search(r'name="([^"]+)"', part).group(1) for part in (gui, cli)]  # type: ignore[union-attr]
    assert names[0].casefold() != names[1].casefold()
    assert "icon=str(c.ICON)" in gui and "uac_admin=False" in gui
    assert "console=True" in cli and 'name="whereismygb"' in cli and "uac_admin=False" in cli
    assert "upx=True" not in text and "upx=False" in text
    assert "datas=c.gui_datas()" in text
    assert "c.trim_qt(gui.binaries)" in text and "c.trim_qt(gui.datas)" in text
    analysis = text[text.index("cli = Analysis(") : text.index("cli_exe = EXE(")]
    assert "*c.GUI_EXCLUDES" in analysis  # the console program keeps Qt out
    assert "datas=c.console_datas()" in analysis


def test_console_spec_and_shared_pieces_agree() -> None:
    common = load("pyinstaller/spec_common.py")
    whereismygb = (ROOT / "packaging" / "pyinstaller" / "whereismygb.spec").read_text(
        encoding="utf-8"
    )
    assert spec_list(whereismygb, "GUI_EXCLUDES") == common.GUI_EXCLUDES
    assert spec_list(whereismygb, "RUNTIME_DISTS") == common.RUNTIME_DISTS
    assert common.ICON.is_file()
    assert common.QT_DLLS == ("Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll")


def test_about_page_finds_the_documents_the_spec_bundles(tmp_path: Path) -> None:
    from whereismygb.gui.backend import DOCUMENTS, document_location

    # Where gui_datas() puts them, relative to _internal/.
    placed = ("LICENSE", "THIRD_PARTY_NOTICES.md", "licenses/LGPL-3.0.txt", "licenses/GPL-3.0.txt")
    internal = tmp_path / "_internal"
    for rel in placed:
        (internal / rel).parent.mkdir(parents=True, exist_ok=True)
        (internal / rel).write_text("x", encoding="utf-8")
    for name in DOCUMENTS:
        where = document_location(name, frozen=True, roots=[tmp_path, internal])
        assert Path(where).is_file(), name


@pytest.mark.parametrize(
    ("dest", "keep"),
    [
        ("PySide6/Qt6Core.dll", True),
        ("PySide6\\Qt6Widgets.dll", True),
        ("PySide6/Qt6Network.dll", False),
        ("PySide6/Qt6Pdf.dll", False),
        ("PySide6/QtWidgets.pyd", True),
        ("PySide6/QtNetwork.pyd", False),
        ("PySide6/opengl32sw.dll", False),
        ("PySide6/designer.exe", False),
        ("PySide6/plugins/platforms/qwindows.dll", True),
        ("PySide6/plugins/platforms/qoffscreen.dll", True),
        ("PySide6/plugins/platforms/qminimal.dll", False),
        ("PySide6/plugins/imageformats/qico.dll", True),
        ("PySide6/plugins/imageformats/qjpeg.dll", False),
        ("PySide6/plugins/styles/qmodernwindowsstyle.dll", False),
        ("PySide6/translations/qtbase_ko.qm", False),
        ("PySide6/qml/QtQuick/qmldir", False),
        ("PySide6/pyside6.abi3.dll", True),
        ("PySide6/MSVCP140.dll", True),
        ("shiboken6/Shiboken.pyd", True),
        ("python313.dll", True),
    ],
)
def test_qt_trimming(dest: str, keep: bool) -> None:
    assert load("pyinstaller/spec_common.py").keep_qt_file(dest) is keep


def test_check_exe_gui_helpers(tmp_path: Path) -> None:
    check_exe = load("check_exe.py")
    assert check_exe.forbidden_modules(
        {"whereismygb", "whereismygb.guide", "PySide6.QtCore", "shiboken6", "typer"}
    ) == ["PySide6.QtCore", "shiboken6"]
    assert check_exe.forbidden_modules({"whereismygb.gui.app"}) == ["whereismygb.gui.app"]
    internal = tmp_path / "_internal"
    for rel in [
        *check_exe.QT_REQUIRED,
        "PySide6/Qt6Network.dll",
        "PySide6/opengl32sw.dll",
        "PySide6/translations/qtbase_ko.qm",
        "PySide6/plugins/styles/qmodernwindowsstyle.dll",
        "PySide6/QtSvg.pyd",
        "PySide6/MSVCP140.dll",
        "python313.dll",
    ]:
        path = internal / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
    assert check_exe.qt_extras(internal) == [
        "PySide6/Qt6Network.dll",
        "PySide6/QtSvg.pyd",
        "PySide6/opengl32sw.dll",
        "PySide6/plugins/styles/qmodernwindowsstyle.dll",
        "PySide6/translations/qtbase_ko.qm",
    ]


def test_smoke_gui_check_info() -> None:
    smoke = load("smoke_gui_exe.py")
    qt = smoke.pinned_qt_version()
    good = {
        "smoke": "ok",
        "version": "0.0.1",
        "frozen": True,
        "platform": "offscreen",
        "pyside": qt,
        "qt": qt,
        "window_title": "WhereIsMyGB",
        "icon_file": True,
        "icon_sizes": [16, 20, 24, 32, 40, 48, 64, 128, 256],
        "documents_found": ["lgpl", "license", "notices"],
    }
    assert smoke.check_info(good, "0.0.1", qt) == []
    bad = dict(good, frozen=False, icon_sizes=[16], documents_found=["license"])
    assert len(smoke.check_info(bad, "0.0.1", qt)) == 3


# --- app icon ------------------------------------------------------------------------------------


def test_icon_is_a_valid_multi_size_ico_matching_its_generator() -> None:
    pytest.importorskip("PySide6.QtGui", exc_type=ImportError)
    make_icon = load("make_icon.py")
    frames = make_icon.read_ico(make_icon.ICON_PATH.read_bytes())
    assert set(frames) == {16, 20, 24, 32, 40, 48, 64, 128, 256}
    assert frames[256][0] == "png"
    assert all(fmt == "dib" for size, (fmt, _) in frames.items() if size < 256)
    for size, (_fmt, rgba) in frames.items():
        assert len(rgba) == size * size * 4
        assert rgba[3] == 0  # transparent corner
        centre = (size // 2 * size + size // 2) * 4
        assert rgba[centre + 3] == 255  # opaque middle
    # The committed file is what the script draws (pixels compared, not zlib bytes).
    assert make_icon.main(["--check"]) == 0


def test_icon_generator_is_deterministic(tmp_path: Path) -> None:
    pytest.importorskip("PySide6.QtGui", exc_type=ImportError)
    make_icon = load("make_icon.py")
    assert make_icon.SIZES == (16, 20, 24, 32, 40, 48, 64, 128, 256)
    first = make_icon.build_ico()
    assert make_icon.read_ico(first) == make_icon.read_ico(make_icon.build_ico())
    out = tmp_path / "icon.ico"
    assert make_icon.main(["--out", str(out)]) == 0
    assert make_icon.read_ico(out.read_bytes()) == make_icon.read_ico(first)
    assert make_icon.main(["--out", str(out), "--check"]) == 0
    # a different drawing is reported as stale
    frames = make_icon.read_ico(first)
    size, (fmt, rgba) = 16, frames[16]
    assert fmt == "dib"
    flipped = bytearray(rgba)
    centre = (size // 2 * size + size // 2) * 4
    flipped[centre] ^= 0xFF
    frames[16] = (fmt, bytes(flipped))
    assert make_icon.max_difference(make_icon.read_ico(first), frames) > make_icon.CHECK_TOLERANCE
    previews = make_icon.write_preview(tmp_path / "preview", sizes=(16, 256))
    assert [p.name for p in previews] == ["ghost-16.png", "ghost-16-x16.png", "ghost-256.png"]
    assert make_icon._read_png(previews[1].read_bytes())[0] == 16 * make_icon.PREVIEW_ZOOM


def test_icon_has_the_ghost_colours() -> None:
    """Tile blue in a corner of the tile, white ghost body, dark eyes, light speed lines
    (checked on the decoded frames, so a different drawing cannot slip in)."""
    pytest.importorskip("PySide6.QtGui", exc_type=ImportError)
    make_icon = load("make_icon.py")
    from whereismygb.gui import mark

    frames = make_icon.read_ico(make_icon.ICON_PATH.read_bytes())

    def pixel(size: int, x: float, y: float) -> str:
        rgba = frames[size][1]
        i = (int(y) * size + int(x)) * 4
        return "#{:02X}{:02X}{:02X}".format(*rgba[i : i + 3])

    for size in make_icon.SIZES:
        g = mark.geometry(size)
        x0, y0, x1, y1 = g.ghost
        assert pixel(size, (x0 + x1) / 2, y1 - g.tooth - 1) == mark.GHOST, size
        ex0, ey0, ex1, ey1 = g.eyes[0]
        assert pixel(size, (ex0 + ex1) / 2, (ey0 + ey1) / 2) == mark.EYES, size
        lx0, ly0, lx1, ly1 = g.lines[1]
        assert pixel(size, (lx0 + lx1) / 2, (ly0 + ly1) / 2) == mark.SPEED, size
        assert pixel(size, size / 2, g.tile[1] + 1) == mark.TILE, size


def test_icon_reader_rejects_garbage() -> None:
    make_icon = load("make_icon.py")
    with pytest.raises(ValueError, match="not an icon"):
        make_icon.read_ico(b"\0\0\2\0\0\0")


def test_iss_never_upgrades_or_uninstalls_during_a_move() -> None:
    """The app holds MOVE_MUTEX_NAME while it moves items; Setup and Uninstall refuse to
    run while it exists (AppMutex at start-up, PrepareToInstall before [InstallDelete] and
    the in-use check, InitializeUninstall)."""
    from whereismygb.gui.shutdown import MOVE_MUTEX_NAME

    text = ISS_PATH.read_text(encoding="utf-8-sig")
    assert f'#define MoveMutex "{MOVE_MUTEX_NAME}"' in text
    assert "Global\\" not in MOVE_MUTEX_NAME and "," not in MOVE_MUTEX_NAME
    # also the mutexes of an old-name app that is still running (ADR-0012, ADR-0013)
    mutexes = "{#MoveMutex},{#Legacy1MoveMutex},{#Legacy2MoveMutex}"
    assert iss_setup()["AppMutex"] == mutexes
    check = [ln.strip() for ln in iss_function("MoveInProgress").splitlines()]
    assert f"Result := CheckForMutexes('{mutexes}');" in check
    prepare = [ln.strip() for ln in iss_function("PrepareToInstall").splitlines()]
    assert prepare[0] == "function PrepareToInstall(var NeedsRestart: Boolean): String;"
    i = prepare.index("if MoveInProgress() then")
    assert prepare[i + 1] == "Result := CustomMessage('MoveInProgress')"
    assert prepare[i + 3] == "Result := '';"
    uninstall = [ln.strip() for ln in iss_function("InitializeUninstall").splitlines()]
    assert "Result := not MoveInProgress();" in uninstall
    assert (
        "SuppressibleMsgBox(CustomMessage('MoveInProgressUninstall'), mbError, MB_OK, IDOK);"
        in uninstall
    )
    custom = {ln.partition("=")[0]: ln.partition("=")[2] for ln in iss_sections()["custommessages"]}
    assert "let it finish, then run setup again" in custom["en.MoveInProgress"].casefold()
    assert "휴지통으로 옮기는 중" in custom["ko.MoveInProgress"]
    assert "ごみ箱" in custom["ja.MoveInProgress"]
    messages = {ln.partition("=")[0]: ln.partition("=")[2] for ln in iss_sections()["messages"]}
    for lang in ("en", "ko", "ja"):
        for key in ("SetupAppRunningError", "UninstallAppRunningError"):
            assert "%1" in messages[f"{lang}.{key}"], (lang, key)
    assert "moving items to the Recycle Bin" in messages["en.SetupAppRunningError"]


# --- the AI parts of the installer (ADR-0014) ------------------------------------------------


def test_smoke_gui_requires_the_cloud_sdk_and_the_engine() -> None:
    smoke = load("smoke_gui_exe.py")
    qt = smoke.pinned_qt_version()
    cloud = smoke.pinned_cloud_version()
    assert cloud == "2.6.0"
    info = {
        "smoke": "ok",
        "version": "0.0.1",
        "frozen": True,
        "platform": "offscreen",
        "pyside": qt,
        "qt": qt,
        "window_title": "WhereIsMyGB",
        "icon_file": True,
        "icon_sizes": [16, 24, 32, 48, 256],
        "documents_found": ["lgpl", "license", "notices"],
        "cloud_sdk": cloud,
        "engine": True,
    }
    assert smoke.check_info(info, "0.0.1", qt, cloud=cloud, engine=True) == []
    broken = dict(info, cloud_sdk=None, engine=False)
    assert len(smoke.check_info(broken, "0.0.1", qt, cloud=cloud, engine=True)) == 2


def test_cloud_extra_is_bundled_with_the_window_only() -> None:
    common = load("pyinstaller/spec_common.py")
    check = load("check_exe.py")
    app = (ROOT / "packaging" / "pyinstaller" / "whereismygb-app.spec").read_text(encoding="utf-8")
    cli = app[app.index("cli = Analysis(") : app.index("cli_exe = EXE(")]
    assert "*c.CLOUD_EXCLUDES" in cli and common.CLOUD_EXCLUDES == ["anthropic"]
    assert "CLOUD_DISTS" in (ROOT / "packaging" / "pyinstaller" / "spec_common.py").read_text(
        encoding="utf-8"
    )
    # the same distributions as the dependency tree of anthropic in uv.lock
    norm = sorted(d.replace("-", "_") for d in common.CLOUD_DISTS)
    assert norm == sorted(check.CLOUD_DIST_INFO)
    lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
    for dist in common.CLOUD_DISTS:
        assert f'name = "{dist.lower()}"' in lock, dist
    for workflow in ("ci.yml", "release.yml"):
        text = (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
        assert "--group build --extra gui --extra cloud" in text, workflow
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    for dist in common.CLOUD_DISTS:
        assert dist.lower() in notices.lower(), dist
    for needle in ("llama.cpp", "b12360", "Qwen3.5", "Apache-2.0", "LLVM"):
        assert needle in notices


def test_engine_is_pinned_fetched_once_and_verified(tmp_path: Path) -> None:
    import hashlib
    import io

    build = load("build_installer.py")
    assert build.LLAMA_URL.startswith("https://github.com/ggml-org/llama.cpp/releases/download/")
    assert build.LLAMA_URL.endswith("/b12360/llama-b12360-bin-win-cpu-x64.zip")
    assert build.LLAMA_SIZE == 25_097_627
    payload = b"zipdata"
    digest = hashlib.sha256(payload).hexdigest()
    calls: list[str] = []

    def opener(url: str) -> io.BytesIO:
        calls.append(url)
        return io.BytesIO(payload)

    url = "https://example.invalid/x/engine.zip"
    got = build.fetch_engine_zip(tmp_path, url=url, size=7, digest=digest, opener=opener)
    assert got == tmp_path / "engine.zip" and got.read_bytes() == payload and calls == [url]
    again = build.fetch_engine_zip(tmp_path, url=url, size=7, digest=digest, opener=opener)
    assert again == got and calls == [url]  # reused, not downloaded again
    got.write_bytes(b"tampered")
    with pytest.raises(SystemExit, match="does not match"):
        build.fetch_engine_zip(tmp_path, url=url, size=7, digest=digest, opener=opener)
    got.unlink()
    with pytest.raises(SystemExit, match="does not match the pin"):
        build.fetch_engine_zip(tmp_path, url=url, size=8, digest=digest, opener=opener)
    assert not list(tmp_path.iterdir())  # a bad download leaves nothing behind
    with pytest.raises(SystemExit, match="non-https"):
        build.fetch_engine_zip(tmp_path, url="http://x/e.zip", size=7, digest=digest)


def test_engine_install_takes_only_what_llama_server_needs(tmp_path: Path) -> None:
    import zipfile

    build = load("build_installer.py")
    src = tmp_path / "engine.zip"
    extra = ("llama-cli.exe", "ggml-rpc.dll", "ggml-rpc-server.exe", "llama-bench.exe")
    with zipfile.ZipFile(src, "w") as z:
        for name in (*build.engine_members(), *extra):
            z.writestr(name, name)
    bundle = tmp_path / "bundle"
    (bundle / "_internal" / "PySide6").mkdir(parents=True)
    for dll in ("MSVCP140.dll", "VCRUNTIME140.dll", "VCRUNTIME140_1.dll"):
        (bundle / "_internal" / "PySide6" / dll).write_bytes(b"vc")
    (bundle / "engine").mkdir()
    (bundle / "engine" / "stale.dll").write_bytes(b"old build")
    engine = build.install_engine(src, bundle)
    names = {p.name for p in engine.iterdir()}
    assert names == {
        *build.engine_members(),
        build.ENGINE_MIT_NAME,
        "MSVCP140.dll",
        "VCRUNTIME140.dll",
        "VCRUNTIME140_1.dll",
    }
    assert not names & set(extra) and "stale.dll" not in names
    assert "MIT License" in (engine / build.ENGINE_MIT_NAME).read_text(encoding="utf-8")
    assert len(build.ENGINE_CPU_BACKENDS) == 14 and "llama-server.exe" in build.ENGINE_FILES
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("llama-server.exe", "x")
    with pytest.raises(SystemExit, match="lacks"):
        build.install_engine(src, bundle)


@pytest.mark.skipif(sys.platform != "win32", reason="sys.executable is a PE file only on Windows")
def test_pe_imports_reads_a_real_pe() -> None:
    build = load("build_installer.py")
    imports = [d.lower() for d in build.pe_imports(Path(sys.executable))]
    assert any(d.startswith("python3") or d == "kernel32.dll" for d in imports)


@pytest.mark.parametrize("lang", ["en", "ko", "ja"])
def test_installer_texts_say_what_goes_over_the_internet(lang: str) -> None:
    text = ISS_PATH.read_text(encoding="utf-8-sig")
    welcome = next(ln for ln in text.splitlines() if ln.startswith(f"{lang}.WelcomeLabel2="))
    info = (INSTALLER_DOCS / f"info-before-{lang}.txt").read_text(encoding="utf-8-sig")
    lic = (INSTALLER_DOCS / f"license-{lang}.txt").read_text(encoding="utf-8-sig")
    for page in (welcome, info):
        assert "huggingface.co" in page
    for needle in (
        "sends nothing over the internet",
        "인터넷으로 아무것도 보내지 않습니다.",
        "インターネットへ何も送信しません。",
    ):
        assert needle not in welcome
    for needle in ("llama.cpp", "anthropic 2.6.0", "Qwen3.5", "huggingface.co"):
        assert needle in lic


def test_engine_requires_the_vc_runtime(tmp_path: Path) -> None:
    import zipfile

    build = load("build_installer.py")
    check = load("check_exe.py")
    for dll in ("MSVCP140.dll", "VCRUNTIME140.dll", "VCRUNTIME140_1.dll"):
        assert f"engine/{dll}" in check.ENGINE_REQUIRED
    src = tmp_path / "engine.zip"
    with zipfile.ZipFile(src, "w") as z:
        for name in build.engine_members():
            z.writestr(name, name)
    bundle = tmp_path / "bundle"
    (bundle / "_internal").mkdir(parents=True)
    (bundle / "_internal" / "VCRUNTIME140.dll").write_bytes(b"vc")
    with pytest.raises(SystemExit, match="MSVCP140.dll is not in the bundle"):
        build.install_engine(src, bundle)
    problems = check.check_engine_files(bundle)
    assert "missing engine file: engine/MSVCP140.dll" in problems
