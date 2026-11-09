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
ISS_PATH = ROOT / "packaging" / "installer" / "storage-advisor.iss"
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
    assert setup["OutputBaseFilename"] == "StorageAdvisor-{#AppVersion}-setup-x64"
    assert setup["AppPublisher"] == "ggreing"
    assert setup["AppVersion"] == "{#AppVersion}"
    assert setup["UninstallDisplayIcon"] == "{app}\\{#AppExe}"
    text = ISS_PATH.read_text(encoding="utf-8-sig")
    assert '#define AppName "Storage Advisor"' in text
    assert '#define AppExe "StorageAdvisor.exe"' in text
    assert '#define RepoUrl "https://github.com/ggreing/storage-advisor"' in text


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
        assert entry["name"].startswith("{app}\\"), entry
        assert entry.get("check") == "IsUpgrade", entry
    code = "\n".join(sections["code"])
    writes = [ln for ln in code.splitlines() if re.search(r"\bReg(Write|Delete)\w*\(", ln)]
    assert writes and all("(HKCU, EnvironmentKey, 'Path'" in ln for ln in writes), writes
    for call in ("DelTree", "DeleteFile", "RemoveDir", "RenameFile", "Exec("):
        assert call not in code, call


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
    body = iss_function("RemoveAppFromPath")
    lines = [ln.strip() for ln in body.splitlines()]
    i = lines.index("if NoEntries(Kept) then")
    assert lines[i + 1] == "Result := RegDeleteValue(HKCU, EnvironmentKey, 'Path')"
    assert lines[i + 2] == "else"
    assert (
        lines[i + 3] == "Result := RegWriteExpandStringValue(HKCU, EnvironmentKey, 'Path', Kept);"
    )
    # nothing is written or deleted unless the {app} entry was really there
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
    from storage_advisor.gui.app import APP_ID as RUNTIME_ID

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
        == {"CommandLine", "AddToPath", "DataKept", "MoveInProgress", "MoveInProgressUninstall"}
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
        "%LOCALAPPDATA%\\Programs\\Storage Advisor",
        "%LOCALAPPDATA%\\stadv",
        "HKCU",
        "HKLM",
        "SmartScreen",
        "https://github.com/ggreing/storage-advisor",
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
    assert build.setup_name("0.0.1") == "StorageAdvisor-0.0.1-setup-x64.exe"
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
    text = (ROOT / "packaging" / "pyinstaller" / "storage-advisor.spec").read_text(encoding="utf-8")
    assert text.count("exclude_binaries=True") == 2  # both exes are onedir
    assert "COLLECT(" in text and 'name="StorageAdvisor",' in text
    gui = text[text.index("gui_exe = EXE(") : text.index("cli = Analysis(")]
    cli = text[text.index("cli_exe = EXE(") : text.index("coll = COLLECT(")]
    assert "console=False" in gui and 'name="StorageAdvisor"' in gui
    assert "icon=str(c.ICON)" in gui and "uac_admin=False" in gui
    assert "console=True" in cli and 'name="stadv"' in cli and "uac_admin=False" in cli
    assert "upx=True" not in text and "upx=False" in text
    assert "datas=c.gui_datas()" in text
    assert "c.trim_qt(gui.binaries)" in text and "c.trim_qt(gui.datas)" in text
    analysis = text[text.index("cli = Analysis(") : text.index("cli_exe = EXE(")]
    assert "*c.GUI_EXCLUDES" in analysis  # the console program keeps Qt out
    assert "datas=c.console_datas()" in analysis


def test_console_spec_and_shared_pieces_agree() -> None:
    common = load("pyinstaller/spec_common.py")
    stadv = (ROOT / "packaging" / "pyinstaller" / "stadv.spec").read_text(encoding="utf-8")
    assert spec_list(stadv, "GUI_EXCLUDES") == common.GUI_EXCLUDES
    assert spec_list(stadv, "RUNTIME_DISTS") == common.RUNTIME_DISTS
    assert common.ICON.is_file()
    assert common.QT_DLLS == ("Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll")


def test_about_page_finds_the_documents_the_spec_bundles(tmp_path: Path) -> None:
    from storage_advisor.gui.backend import DOCUMENTS, document_location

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
        {"storage_advisor", "storage_advisor.guide", "PySide6.QtCore", "shiboken6", "typer"}
    ) == ["PySide6.QtCore", "shiboken6"]
    assert check_exe.forbidden_modules({"storage_advisor.gui.app"}) == ["storage_advisor.gui.app"]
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
        "window_title": "Storage Advisor",
        "icon_file": True,
        "icon_sizes": [16, 20, 24, 32, 40, 48, 64, 128, 256],
        "documents_found": ["lgpl", "license", "notices"],
    }
    assert smoke.check_info(good, "0.0.1", qt) == []
    bad = dict(good, frozen=False, icon_sizes=[16], documents_found=["license"])
    assert len(smoke.check_info(bad, "0.0.1", qt)) == 3


# --- app icon ------------------------------------------------------------------------------------


def test_icon_is_a_valid_multi_size_ico_matching_its_generator() -> None:
    make_icon = load("icon/make_icon.py")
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


def test_icon_reader_rejects_garbage() -> None:
    make_icon = load("icon/make_icon.py")
    with pytest.raises(ValueError, match="not an icon"):
        make_icon.read_ico(b"\0\0\2\0\0\0")


def test_iss_never_upgrades_or_uninstalls_during_a_move() -> None:
    """The app holds MOVE_MUTEX_NAME while it moves items; Setup and Uninstall refuse to
    run while it exists (AppMutex at start-up, PrepareToInstall before [InstallDelete] and
    the in-use check, InitializeUninstall)."""
    from storage_advisor.gui.shutdown import MOVE_MUTEX_NAME

    text = ISS_PATH.read_text(encoding="utf-8-sig")
    assert f'#define MoveMutex "{MOVE_MUTEX_NAME}"' in text
    assert "Global\\" not in MOVE_MUTEX_NAME and "," not in MOVE_MUTEX_NAME
    assert iss_setup()["AppMutex"] == "{#MoveMutex}"
    check = [ln.strip() for ln in iss_function("MoveInProgress").splitlines()]
    assert "Result := CheckForMutexes('{#MoveMutex}');" in check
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
