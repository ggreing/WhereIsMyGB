; Inno Setup 6 script for the Storage Advisor Windows installer (ADR-0010, DESIGN §12).
;
;   python packaging/build_installer.py          (builds the bundle, checks it, compiles this)
;   ISCC.exe /DAppVersion=0.0.1 /DAppVersionNumeric=0.0.1.0 packaging\installer\storage-advisor.iss
;
; Input: the PyInstaller onedir bundle dist\pyinstaller\StorageAdvisor\ (StorageAdvisor.exe,
; stadv.exe, _internal\), built from packaging\pyinstaller\storage-advisor.spec.
; Output: dist\StorageAdvisor-<version>-setup-x64.exe.
;
; Decisions:
; * Per-user install without elevation (ADR-0007): PrivilegesRequired=lowest and no
;   override dialog, so {autopf} is %LOCALAPPDATA%\Programs and the uninstall entry lives
;   in HKCU. Nothing is written to HKLM. The only registry writes are Inno's own HKCU
;   uninstall key and, if the user ticks the task, the user's PATH (HKCU\Environment).
; * Uninstall removes the installed program files only ({app}). The user's data
;   (%LOCALAPPDATA%\stadv: scan.db, audit.jsonl, ...) is never touched; the uninstaller says
;   where it is. There is no [UninstallDelete] section and nothing outside {app} is deleted.
; * Upgrades: CloseApplications closes a running Storage Advisor (Restart Manager), and an
;   existing {app}\_internal is removed first (only when {app}\StorageAdvisor.exe already
;   exists), so files dropped from a newer bundle do not linger.
; * Licences: the wizard shows docs\license-<lang>.txt (MIT text + third-party summary). The
;   Qt/PySide6 LGPL-3.0 notice, the LGPL and GPL texts and THIRD_PARTY_NOTICES.md are part of the bundle (_internal\), where the
;   app's "Diagnostics and about" page opens them.
; * This file is UTF-8 with a BOM (Korean and Japanese messages below).

#ifndef AppVersion
  #error Define AppVersion, e.g. ISCC /DAppVersion=0.0.1 (packaging/build_installer.py does)
#endif
#ifndef AppVersionNumeric
  #define AppVersionNumeric AppVersion
#endif
#ifndef BundleDir
  #define BundleDir "..\..\dist\pyinstaller\StorageAdvisor"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist"
#endif
#define RepoRoot "..\.."
#define AppName "Storage Advisor"
#define AppExe "StorageAdvisor.exe"
#define AppUserModelID "ggreing.StorageAdvisor"
#define RepoUrl "https://github.com/ggreing/storage-advisor"

[Setup]
; Never change AppId: it identifies the installation for upgrades and uninstall.
AppId={{C133E468-B666-45E8-B5C7-4E703DD73951}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=ggreing
AppPublisherURL={#RepoUrl}
AppSupportURL={#RepoUrl}/issues
AppUpdatesURL={#RepoUrl}/releases
AppCopyright=Copyright (c) 2026 ggreing. MIT License.
VersionInfoVersion={#AppVersionNumeric}
VersionInfoProductName={#AppName}
VersionInfoProductVersion={#AppVersionNumeric}
VersionInfoProductTextVersion={#AppVersion}
VersionInfoDescription={#AppName} Setup
PrivilegesRequired=lowest
DefaultDirName={autopf}\{#AppName}
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
WizardStyle=modern
SetupIconFile={#RepoRoot}\src\storage_advisor\gui\storage-advisor.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
; Wizard pages: Welcome -> Licence (MIT + third-party summary) -> Information (what the app
; does and never does, privacy, permissions, what is installed where, registry, data,
; uninstall, requirements) -> Folder (shows required disk space) -> Tasks -> Ready -> Finish.
; LicenseFile and InfoBeforeFile are per language in [Languages] (UTF-8 with BOM).
DisableWelcomePage=no
DisableDirPage=auto
DisableReadyPage=no
CloseApplications=yes
CloseApplicationsFilter=*.exe,*.dll,*.pyd
RestartApplications=no
ChangesEnvironment=yes
OutputDir={#OutputDir}
OutputBaseFilename=StorageAdvisor-{#AppVersion}-setup-x64
Compression=lzma2/max
SolidCompression=yes

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"; LicenseFile: "docs\license-en.txt"; InfoBeforeFile: "docs\info-before-en.txt"
Name: "ko"; MessagesFile: "compiler:Languages\Korean.isl"; LicenseFile: "docs\license-ko.txt"; InfoBeforeFile: "docs\info-before-ko.txt"
Name: "ja"; MessagesFile: "compiler:Languages\Japanese.isl"; LicenseFile: "docs\license-ja.txt"; InfoBeforeFile: "docs\info-before-ja.txt"

[Messages]
en.WelcomeLabel2=This will install [name/ver] for the current user only (no administrator rights needed).%n%nStorage Advisor explains what takes up space on your disk and moves only the items you confirm to the Recycle Bin. It never deletes anything permanently and sends nothing over the internet.%n%nThe next pages show the licence and what will be installed.
ko.WelcomeLabel2=[name/ver]을(를) 현재 사용자 계정에만 설치합니다 (관리자 권한 불필요).%n%nStorage Advisor는 디스크 공간을 무엇이 차지하는지 설명하고, 확인한 항목만 휴지통으로 옮깁니다. 영구 삭제하지 않으며 인터넷으로 아무것도 보내지 않습니다.%n%n다음 화면에서 라이선스와 설치 내용을 확인할 수 있습니다.
ja.WelcomeLabel2=[name/ver] を現在のユーザーだけにインストールします (管理者権限は不要)。%n%nStorage Advisor はディスクの容量を何が使っているかを説明し、確認した項目だけをごみ箱へ移動します。完全に削除することはなく、インターネットへ何も送信しません。%n%n次の画面でライセンスとインストール内容を確認できます。

[CustomMessages]
en.CommandLine=Command line:
en.AddToPath=Add the "stadv" command to PATH (current user)
en.DataKept=Storage Advisor was removed. Your scan data and cleaning history were kept in:%n%n%1%n%nDelete that folder yourself if you no longer need it.
ko.CommandLine=명령줄:
ko.AddToPath="stadv" 명령을 PATH에 추가 (현재 사용자)
ko.DataKept=Storage Advisor를 제거했습니다. 스캔 데이터와 정리 기록은 다음 폴더에 남아 있습니다:%n%n%1%n%n더 이상 필요 없으면 이 폴더를 직접 지우세요.
ja.CommandLine=コマンドライン:
ja.AddToPath="stadv" コマンドを PATH に追加 (現在のユーザー)
ja.DataKept=Storage Advisor を削除しました。スキャンデータと整理の履歴は次のフォルダーに残っています:%n%n%1%n%n不要になったら、このフォルダーをご自身で削除してください。

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "addtopath"; Description: "{cm:AddToPath}"; GroupDescription: "{cm:CommandLine}"; Flags: unchecked

[InstallDelete]
; Upgrade only (our exe is already there): start from a clean bundle folder inside {app}.
Type: filesandordirs; Name: "{app}\_internal"; Check: IsUpgrade

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; AppUserModelID: "{#AppUserModelID}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; AppUserModelID: "{#AppUserModelID}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[Code]
const
  EnvironmentKey = 'Environment';
  STADV_HWND_BROADCAST = $FFFF;
  STADV_WM_SETTINGCHANGE = $001A;
  STADV_SMTO_ABORTIFHUNG = $0002;

function StadvSendMessageTimeout(hWnd: HWND; Msg: Cardinal; wParam: LongInt; lParam: String;
  fuFlags, uTimeout: Cardinal; var lpdwResult: Cardinal): LongInt;
  external 'SendMessageTimeoutW@user32.dll stdcall';

function IsUpgrade(): Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\{#AppExe}'));
end;

procedure BroadcastEnvironmentChange();
var
  Ignored: Cardinal;
begin
  StadvSendMessageTimeout(STADV_HWND_BROADCAST, STADV_WM_SETTINGCHANGE, 0, 'Environment',
    STADV_SMTO_ABORTIFHUNG, 5000, Ignored);
end;

function SameDir(const A, B: String): Boolean;
begin
  Result := CompareText(RemoveBackslashUnlessRoot(Trim(A)),
    RemoveBackslashUnlessRoot(Trim(B))) = 0;
end;

// The user PATH without the entries equal to Dir; Removed tells whether any was there.
function WithoutDir(const Value, Dir: String; var Removed: Boolean): String;
var
  Rest, Part: String;
  P: Integer;
  First: Boolean;
begin
  Result := '';
  Removed := False;
  First := True;
  Rest := Value;
  while Rest <> '' do
  begin
    P := Pos(';', Rest);
    if P = 0 then
    begin
      Part := Rest;
      Rest := '';
    end
    else
    begin
      Part := Copy(Rest, 1, P - 1);
      Delete(Rest, 1, P);
    end;
    if (Trim(Part) <> '') and SameDir(Part, Dir) then
      Removed := True
    else
    begin
      if not First then
        Result := Result + ';';
      Result := Result + Part;
      First := False;
    end;
  end;
end;

procedure AddAppToPath();
var
  Value, Dir: String;
  Present: Boolean;
begin
  Dir := ExpandConstant('{app}');
  if not RegQueryStringValue(HKCU, EnvironmentKey, 'Path', Value) then
    Value := '';
  WithoutDir(Value, Dir, Present);
  if Present then
    Exit;
  if (Value <> '') and (Value[Length(Value)] <> ';') then
    Value := Value + ';';
  RegWriteExpandStringValue(HKCU, EnvironmentKey, 'Path', Value + Dir);
end;

// Removes only the {app} entry; the rest of the user's PATH is written back unchanged.
function RemoveAppFromPath(): Boolean;
var
  Value, Kept: String;
  Removed: Boolean;
begin
  Result := False;
  if not RegQueryStringValue(HKCU, EnvironmentKey, 'Path', Value) then
    Exit;
  Kept := WithoutDir(Value, ExpandConstant('{app}'), Removed);
  if Removed then
    Result := RegWriteExpandStringValue(HKCU, EnvironmentKey, 'Path', Kept);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    // ChangesEnvironment=yes broadcasts WM_SETTINGCHANGE when Setup finishes.
    if WizardIsTaskSelected('addtopath') then
      AddAppToPath()
    else
      RemoveAppFromPath();
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    if RemoveAppFromPath() then
      BroadcastEnvironmentChange();
  end
  else if (CurUninstallStep = usPostUninstall) and not UninstallSilent() then
    MsgBox(FmtMessage(CustomMessage('DataKept'), [ExpandConstant('{localappdata}\stadv')]),
      mbInformation, MB_OK);
end;
