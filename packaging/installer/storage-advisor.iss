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
;   PATH is edited entry by entry in [Code]: install appends {app}; uninstall removes only
;   that entry and writes the rest back, or deletes the Path value when no other entry is
;   left (nothing, or only ';' and spaces).
; * Uninstall removes the installed program files only ({app}). The user's data
;   (%LOCALAPPDATA%\stadv: scan.db, audit.jsonl, ...) is never touched; the uninstaller says
;   where it is. There is no [UninstallDelete] section and nothing outside {app} is deleted.
; * Upgrades: CloseApplications closes a running Storage Advisor (Restart Manager), and an
;   existing {app}\_internal is removed first (only when {app}\StorageAdvisor.exe already
;   exists), so files dropped from a newer bundle do not linger.
; * Never during a move: while Storage Advisor moves items to the Recycle Bin it holds the
;   session mutex MoveMutex (gui/shutdown.py MOVE_MUTEX_NAME; a test keeps both equal) and
;   refuses the Restart Manager's request to close. Setup and Uninstall check the mutex
;   when they start (AppMutex: wait, then OK to retry), Setup again in PrepareToInstall
;   (before the in-use check and [InstallDelete], so no bundle file is deleted from under
;   the running app) and Uninstall in InitializeUninstall.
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
#define MoveMutex "StorageAdvisor.MoveInProgress"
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
AppMutex={#MoveMutex}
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

; AppMutex only exists while items are being moved (see the header).
en.SetupAppRunningError=Setup has detected that %1 is moving items to the Recycle Bin.%n%nLet it finish, then click OK to continue, or Cancel to exit.
en.UninstallAppRunningError=Uninstall has detected that %1 is moving items to the Recycle Bin.%n%nLet it finish, then click OK to continue, or Cancel to exit.
ko.SetupAppRunningError=%1이(가) 항목을 휴지통으로 옮기는 중입니다.%n%n끝날 때까지 기다린 다음 확인을 눌러 계속하거나, 취소를 눌러 설치를 끝내세요.
ko.UninstallAppRunningError=%1이(가) 항목을 휴지통으로 옮기는 중입니다.%n%n끝날 때까지 기다린 다음 확인을 눌러 계속하거나, 취소를 눌러 제거를 끝내세요.
ja.SetupAppRunningError=%1 がごみ箱へ項目を移動しています。%n%n終わるまで待ってから「OK」をクリックして続行するか、「キャンセル」をクリックしてセットアップを終了してください。
ja.UninstallAppRunningError=%1 がごみ箱へ項目を移動しています。%n%n終わるまで待ってから「OK」をクリックして続行するか、「キャンセル」をクリックしてアンインストールを終了してください。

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
en.MoveInProgress=Storage Advisor is moving items to the Recycle Bin. Let it finish, then run Setup again.
ko.MoveInProgress=Storage Advisor가 항목을 휴지통으로 옮기는 중입니다. 끝날 때까지 기다린 다음 설치 프로그램을 다시 실행하세요.
ja.MoveInProgress=Storage Advisor がごみ箱へ項目を移動しています。終わるまで待ってから、セットアップをもう一度実行してください。
en.MoveInProgressUninstall=Storage Advisor is moving items to the Recycle Bin. Let it finish, then uninstall again.
ko.MoveInProgressUninstall=Storage Advisor가 항목을 휴지통으로 옮기는 중입니다. 끝날 때까지 기다린 다음 다시 제거하세요.
ja.MoveInProgressUninstall=Storage Advisor がごみ箱へ項目を移動しています。終わるまで待ってから、もう一度アンインストールしてください。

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

function MoveInProgress(): Boolean;
begin
  Result := CheckForMutexes('{#MoveMutex}');
end;

// Before the in-use check and [InstallDelete]: never replace the bundle during a move.
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  if MoveInProgress() then
    Result := CustomMessage('MoveInProgress')
  else
    Result := '';
end;

function InitializeUninstall(): Boolean;
begin
  Result := not MoveInProgress();
  if not Result then
    SuppressibleMsgBox(CustomMessage('MoveInProgressUninstall'), mbError, MB_OK, IDOK);
end;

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

// True when S holds no PATH entry at all (only ';' separators and spaces).
function NoEntries(const S: String): Boolean;
var
  Rest: String;
begin
  Rest := S;
  StringChangeEx(Rest, ';', '', True);
  Result := Trim(Rest) = '';
end;

// Removes only the {app} entry; the rest of the user's PATH is written back unchanged.
// When no other entry is left (nothing, or only ';' and spaces), the value is deleted
// instead (an empty user Path would remain as a stray value after the uninstall).
function RemoveAppFromPath(): Boolean;
var
  Value, Kept: String;
  Removed: Boolean;
begin
  Result := False;
  if not RegQueryStringValue(HKCU, EnvironmentKey, 'Path', Value) then
    Exit;
  Kept := WithoutDir(Value, ExpandConstant('{app}'), Removed);
  if not Removed then
    Exit;
  if NoEntries(Kept) then
    Result := RegDeleteValue(HKCU, EnvironmentKey, 'Path')
  else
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
