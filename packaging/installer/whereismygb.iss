; Inno Setup 6 script for the WhereIsMyGB Windows installer (ADR-0010, DESIGN §12).
;
;   python packaging/build_installer.py          (builds the bundle, checks it, compiles this)
;   ISCC.exe /DAppVersion=0.0.1 /DAppVersionNumeric=0.0.1.0 packaging\installer\whereismygb.iss
;
; Input: the PyInstaller onedir bundle dist\pyinstaller\WhereIsMyGB\ (WhereIsMyGB-App.exe,
; whereismygb.exe, _internal\), built from packaging\pyinstaller\whereismygb-app.spec.
; Output: dist\WhereIsMyGB-<version>-setup-x64.exe.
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
;   (%LOCALAPPDATA%\WhereIsMyGB: scan.db, audit.jsonl, ...) is never touched; the
;   uninstaller says where it is. There is no [UninstallDelete] section and nothing outside
;   {app} is deleted.
; * Upgrades: CloseApplications closes a running WhereIsMyGB (Restart Manager), and an
;   existing {app}\_internal is removed first (only when {app}\WhereIsMyGB-App.exe already
;   exists), so files dropped from a newer bundle do not linger.
; * Never during a move: while WhereIsMyGB moves items to the Recycle Bin it holds the
;   session mutex MoveMutex (gui/shutdown.py MOVE_MUTEX_NAME; a test keeps both equal) and
;   refuses the Restart Manager's request to close. Setup and Uninstall check the mutex
;   when they start (AppMutex: wait, then OK to retry), Setup again in PrepareToInstall
;   (before the in-use check and [InstallDelete], so no bundle file is deleted from under
;   the running app) and Uninstall in InitializeUninstall.
; * Upgrading an old-name install: "Storage Advisor" (before ADR-0012) or "WhereDidMyGBGo"
;   (ADR-0012, before ADR-0013). AppId is unchanged, so Inno treats both as the same
;   application: one entry in Settings > Apps, the uninstall key is reused and nothing is
;   installed side by side. The old builds lived in {autopf}\Storage Advisor
;   (StorageAdvisor.exe, stadv.exe) or {autopf}\WhereDidMyGBGo (WhereDidMyGBGo.exe,
;   wheremygb.exe), each with _internal\, unins000.* and shortcuts named after the app. What this script does about that, after the Inno Setup 6.7
;   help (UsePreviousAppDir, DisableDirPage, [InstallDelete], CloseApplications, AppMutex,
;   "Installation Order"):
;   - UsePreviousAppDir=not IsLegacyInstall. By default Inno reuses the previous install
;     folder, which would keep the new app in "...\Storage Advisor" or "...\WhereDidMyGBGo". For an old-name
;     install it is off, so {app} is DefaultDirName ({autopf}\WhereIsMyGB);
;     DisableDirPage=auto hides the folder page on any upgrade, so nobody is asked. Later
;     WhereIsMyGB upgrades still reuse their folder (also a custom one): the directive
;     is a scripted boolean expression, not a plain "no".
;   - The old folder is taken from the uninstall key Inno itself wrote for this AppId
;     (HKCU, "Inno Setup: App Path"; read only). It counts only while it still holds an
;     old app exe (StorageAdvisor.exe or WhereDidMyGBGo.exe; that also tells which old name
;     it was), and the file entries below only when it is not the new {app}.
;     It is read once, at start-up: Inno rewrites that value at the end of the install.
;   - [InstallDelete] (processed first, after the Restart Manager closed the old app, which
;     also covers files that [InstallDelete] removes) deletes exactly the old app's own
;     items in that folder: the old exes of both old names, _internal\ and Inno's
;     unins000.exe/unins000.dat, then the folder itself only if it is empty (dirifempty:
;     anything the user put there stays, and so does the folder). No wildcards and nothing
;     else, except the old shortcut files "{autoprograms}\<old name>.lnk" and
;     "{autodesktop}\<old name>.lnk" of both old names. Without an old folder, {code:LegacyAppDir}
;     points into Setup's own {tmp}, and the Check functions skip those entries anyway.
;   - The new install writes its uninstaller and log into the new {app}
;     (UninstallFilesDir={app}) and points the uninstall key at them, so uninstalling
;     removes the new files and shortcuts; with the old unins000.* gone, no stale
;     uninstaller is left behind.
;   - A PATH entry for the old folder (task "addtopath") is removed after the install; the
;     task choice itself carries over (UsePreviousTasks).
;   - AppMutex and MoveInProgress also check the old apps' mutexes
;     (StorageAdvisor.MoveInProgress, WhereDidMyGBGo.MoveInProgress), so an old app that is
;     moving items blocks the upgrade exactly like the new one.
;   - The old builds' data folder (%LOCALAPPDATA%\stadv or %LOCALAPPDATA%\WhereDidMyGBGo)
;     is never touched; the finish page
;     says where it is and that the new app starts without scans or history.
; * Licences: the wizard shows docs\license-<lang>.txt (MIT text + third-party summary).
;   The local AI engine (engine\, upstream llama.cpp b12360, added by build_installer.py)
;   carries its MIT and OpenMP licence files next to it. AI models are never installed:
;   the app downloads one from huggingface.co only after the user turns AI on and agrees.
;   The Qt/PySide6 LGPL-3.0 notice, the LGPL and GPL texts and THIRD_PARTY_NOTICES.md are
;   part of the bundle (_internal\), where the app's "Diagnostics and about" page opens them.
; * This file is UTF-8 with a BOM (Korean and Japanese messages below).

#ifndef AppVersion
  #error Define AppVersion, e.g. ISCC /DAppVersion=0.0.1 (packaging/build_installer.py does)
#endif
#ifndef AppVersionNumeric
  #define AppVersionNumeric AppVersion
#endif
#ifndef BundleDir
  #define BundleDir "..\..\dist\pyinstaller\WhereIsMyGB"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist"
#endif
#define RepoRoot "..\.."
#define AppName "WhereIsMyGB"
#define AppExe "WhereIsMyGB-App.exe"
#define AppUserModelID "ggreing.WhereIsMyGB"
#define MoveMutex "WhereIsMyGB.MoveInProgress"
; The app's old names (same AppId). Only used to upgrade such an install cleanly.
; 1: before ADR-0012 ("Storage Advisor"). 2: ADR-0012, before ADR-0013 ("WhereDidMyGBGo").
#define Legacy1Name "Storage Advisor"
#define Legacy1Exe "StorageAdvisor.exe"
#define Legacy1CliExe "stadv.exe"
#define Legacy1MoveMutex "StorageAdvisor.MoveInProgress"
#define Legacy1DataDir "stadv"
#define Legacy2Name "WhereDidMyGBGo"
#define Legacy2Exe "WhereDidMyGBGo.exe"
#define Legacy2CliExe "wheremygb.exe"
#define Legacy2MoveMutex "WhereDidMyGBGo.MoveInProgress"
#define Legacy2DataDir "WhereDidMyGBGo"
#define RepoUrl "https://github.com/ggreing/WhereIsMyGB"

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
; Reuse the previous folder, except the one of an old-name install (see the header).
UsePreviousAppDir=not IsLegacyInstall
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
WizardStyle=modern
SetupIconFile={#RepoRoot}\src\whereismygb\gui\whereismygb.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
; Wizard pages: Welcome -> Licence (MIT + third-party summary) -> Information (what the app
; does and never does, privacy, permissions, what is installed where, registry, data,
; uninstall, requirements) -> Folder (shows required disk space) -> Tasks -> Ready -> Finish.
; LicenseFile and InfoBeforeFile are per language in [Languages] (UTF-8 with BOM).
DisableWelcomePage=no
DisableDirPage=auto
DisableReadyPage=no
AppMutex={#MoveMutex},{#Legacy1MoveMutex},{#Legacy2MoveMutex}
CloseApplications=yes
CloseApplicationsFilter=*.exe,*.dll,*.pyd
RestartApplications=no
ChangesEnvironment=yes
OutputDir={#OutputDir}
OutputBaseFilename=WhereIsMyGB-{#AppVersion}-setup-x64
Compression=lzma2/max
SolidCompression=yes

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"; LicenseFile: "docs\license-en.txt"; InfoBeforeFile: "docs\info-before-en.txt"
Name: "ko"; MessagesFile: "compiler:Languages\Korean.isl"; LicenseFile: "docs\license-ko.txt"; InfoBeforeFile: "docs\info-before-ko.txt"
Name: "ja"; MessagesFile: "compiler:Languages\Japanese.isl"; LicenseFile: "docs\license-ja.txt"; InfoBeforeFile: "docs\info-before-ja.txt"

[Messages]
en.WelcomeLabel2=This will install [name/ver] for the current user only (no administrator rights needed).%n%nWhere is my GB? WhereIsMyGB explains what takes up space on your disk and moves only the items you confirm to the Recycle Bin. It never deletes anything permanently. By default nothing is sent over the internet: only if you turn on AI does it download the AI model once from huggingface.co, and a cloud AI you choose receives masked folder information.%n%nThe next pages show the licence and what will be installed.
ko.WelcomeLabel2=[name/ver]을(를) 현재 사용자 계정에만 설치합니다 (관리자 권한 불필요).%n%n내 GB는 어디 있지? WhereIsMyGB는 디스크 공간을 무엇이 차지하는지 설명하고, 확인한 항목만 휴지통으로 옮깁니다. 영구 삭제하지 않습니다. 기본 상태에서는 인터넷으로 아무것도 보내지 않으며, AI를 켠 경우에만 huggingface.co에서 AI 모델을 한 번 내려받고, 클라우드 AI를 고르면 가린 폴더 정보를 그 서비스로 보냅니다.%n%n다음 화면에서 라이선스와 설치 내용을 확인할 수 있습니다.
ja.WelcomeLabel2=[name/ver] を現在のユーザーだけにインストールします (管理者権限は不要)。%n%n私の GB はどこ? WhereIsMyGB はディスクの容量を何が使っているかを説明し、確認した項目だけをごみ箱へ移動します。完全に削除することはありません。既定ではインターネットへ何も送信せず、AI をオンにした場合にだけ AI モデルを huggingface.co から一度ダウンロードします。クラウド AI を選んだ場合は、マスクしたフォルダー情報をそのサービスへ送信します。%n%n次の画面でライセンスとインストール内容を確認できます。

; AppMutex only exists while items are being moved (see the header).
en.SetupAppRunningError=Setup has detected that %1 is moving items to the Recycle Bin.%n%nLet it finish, then click OK to continue, or Cancel to exit.
en.UninstallAppRunningError=Uninstall has detected that %1 is moving items to the Recycle Bin.%n%nLet it finish, then click OK to continue, or Cancel to exit.
ko.SetupAppRunningError=%1이(가) 항목을 휴지통으로 옮기는 중입니다.%n%n끝날 때까지 기다린 다음 확인을 눌러 계속하거나, 취소를 눌러 설치를 끝내세요.
ko.UninstallAppRunningError=%1이(가) 항목을 휴지통으로 옮기는 중입니다.%n%n끝날 때까지 기다린 다음 확인을 눌러 계속하거나, 취소를 눌러 제거를 끝내세요.
ja.SetupAppRunningError=%1 がごみ箱へ項目を移動しています。%n%n終わるまで待ってから「OK」をクリックして続行するか、「キャンセル」をクリックしてセットアップを終了してください。
ja.UninstallAppRunningError=%1 がごみ箱へ項目を移動しています。%n%n終わるまで待ってから「OK」をクリックして続行するか、「キャンセル」をクリックしてアンインストールを終了してください。

[CustomMessages]
en.CommandLine=Command line:
en.AddToPath=Add the "whereismygb" command to PATH (current user)
en.DataKept=WhereIsMyGB was removed. Your scan data and cleaning history were kept in:%n%n%1%n%nDelete that folder yourself if you no longer need it.
ko.CommandLine=명령줄:
ko.AddToPath="whereismygb" 명령을 PATH에 추가 (현재 사용자)
ko.DataKept=WhereIsMyGB를 제거했습니다. 스캔 데이터와 정리 기록은 다음 폴더에 남아 있습니다:%n%n%1%n%n더 이상 필요 없으면 이 폴더를 직접 지우세요.
ja.CommandLine=コマンドライン:
ja.AddToPath="whereismygb" コマンドを PATH に追加 (現在のユーザー)
ja.DataKept=WhereIsMyGB を削除しました。スキャンデータと整理の履歴は次のフォルダーに残っています:%n%n%1%n%n不要になったら、このフォルダーをご自身で削除してください。
en.MoveInProgress=WhereIsMyGB is moving items to the Recycle Bin. Let it finish, then run Setup again.
ko.MoveInProgress=WhereIsMyGB가 항목을 휴지통으로 옮기는 중입니다. 끝날 때까지 기다린 다음 설치 프로그램을 다시 실행하세요.
ja.MoveInProgress=WhereIsMyGB がごみ箱へ項目を移動しています。終わるまで待ってから、セットアップをもう一度実行してください。
en.MoveInProgressUninstall=WhereIsMyGB is moving items to the Recycle Bin. Let it finish, then uninstall again.
ko.MoveInProgressUninstall=WhereIsMyGB가 항목을 휴지통으로 옮기는 중입니다. 끝날 때까지 기다린 다음 다시 제거하세요.
ja.MoveInProgressUninstall=WhereIsMyGB がごみ箱へ項目を移動しています。終わるまで待ってから、もう一度アンインストールしてください。
; Finish page, only after upgrading an old-name install (%1: its data folder, %2: old name).
en.LegacyUpgraded=%2 is now WhereIsMyGB: its program files and shortcuts were replaced. The new app starts without scans or history; the old data is still in:%n%n%1%n%nDelete that folder yourself if you no longer need it.
ko.LegacyUpgraded=%2의 이름이 WhereIsMyGB로 바뀌었습니다. 프로그램 파일과 바로 가기를 새것으로 바꿨습니다. 새 앱은 스캔 결과와 정리 기록 없이 시작하며, 이전 데이터는 다음 폴더에 남아 있습니다:%n%n%1%n%n더 이상 필요 없으면 이 폴더를 직접 지우세요.
ja.LegacyUpgraded=%2 は WhereIsMyGB に名前が変わりました。プログラムファイルとショートカットを置き換えました。新しいアプリはスキャン結果と整理の履歴なしで始まります。以前のデータは次のフォルダーに残っています:%n%n%1%n%n不要になったら、このフォルダーをご自身で削除してください。

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "addtopath"; Description: "{cm:AddToPath}"; GroupDescription: "{cm:CommandLine}"; Flags: unchecked

[InstallDelete]
; Upgrade only (our exe is already there): start from a clean bundle folder inside {app}.
Type: filesandordirs; Name: "{app}\_internal"; Check: IsUpgrade
Type: filesandordirs; Name: "{app}\engine"; Check: IsUpgrade
; Upgrade of an old-name install in another folder: exactly its own files (see the header).
Type: filesandordirs; Name: "{code:LegacyAppDir}\_internal"; Check: IsLegacyUpgrade
Type: files; Name: "{code:LegacyAppDir}\{#Legacy1Exe}"; Check: IsLegacyUpgrade
Type: files; Name: "{code:LegacyAppDir}\{#Legacy1CliExe}"; Check: IsLegacyUpgrade
Type: files; Name: "{code:LegacyAppDir}\{#Legacy2Exe}"; Check: IsLegacyUpgrade
Type: files; Name: "{code:LegacyAppDir}\{#Legacy2CliExe}"; Check: IsLegacyUpgrade
Type: files; Name: "{code:LegacyAppDir}\unins000.exe"; Check: IsLegacyUpgrade
Type: files; Name: "{code:LegacyAppDir}\unins000.dat"; Check: IsLegacyUpgrade
Type: dirifempty; Name: "{code:LegacyAppDir}"; Check: IsLegacyUpgrade
Type: files; Name: "{autoprograms}\{#Legacy1Name}.lnk"; Check: IsLegacyInstall
Type: files; Name: "{autodesktop}\{#Legacy1Name}.lnk"; Check: IsLegacyInstall
Type: files; Name: "{autoprograms}\{#Legacy2Name}.lnk"; Check: IsLegacyInstall
Type: files; Name: "{autodesktop}\{#Legacy2Name}.lnk"; Check: IsLegacyInstall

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
  // Inno's own uninstall key of AppId (a per-user install, so HKCU). Only ever read.
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{C133E468-B666-45E8-B5C7-4E703DD73951}_is1';
  WMG_HWND_BROADCAST = $FFFF;
  WMG_WM_SETTINGCHANGE = $001A;
  WMG_SMTO_ABORTIFHUNG = $0002;

var
  LegacyChecked: Boolean;
  LegacyDir: String;
  // Which old name LegacyDir belongs to: its display name and its data folder name.
  LegacyName: String;
  LegacyDataDir: String;

function WmgSendMessageTimeout(hWnd: HWND; Msg: Cardinal; wParam: LongInt; lParam: String;
  fuFlags, uTimeout: Cardinal; var lpdwResult: Cardinal): LongInt;
  external 'SendMessageTimeoutW@user32.dll stdcall';

function MoveInProgress(): Boolean;
begin
  Result := CheckForMutexes('{#MoveMutex},{#Legacy1MoveMutex},{#Legacy2MoveMutex}');
end;

function SameDir(const A, B: String): Boolean;
begin
  Result := CompareText(RemoveBackslashUnlessRoot(Trim(A)),
    RemoveBackslashUnlessRoot(Trim(B))) = 0;
end;

// The folder of an old-name install of this AppId, or ''. Read once and cached, because
// the install rewrites the uninstall key at its end.
function GetLegacyDir(): String;
var
  Dir: String;
begin
  if not LegacyChecked then
  begin
    LegacyChecked := True;
    LegacyDir := '';
    if RegQueryStringValue(HKCU, UninstallKey, 'Inno Setup: App Path', Dir) then
    begin
      Dir := RemoveBackslashUnlessRoot(Trim(Dir));
      if Dir <> '' then
      begin
        if FileExists(AddBackslash(Dir) + '{#Legacy2Exe}') then
        begin
          LegacyDir := Dir;
          LegacyName := '{#Legacy2Name}';
          LegacyDataDir := '{#Legacy2DataDir}';
        end
        else if FileExists(AddBackslash(Dir) + '{#Legacy1Exe}') then
        begin
          LegacyDir := Dir;
          LegacyName := '{#Legacy1Name}';
          LegacyDataDir := '{#Legacy1DataDir}';
        end;
      end;
    end;
  end;
  Result := LegacyDir;
end;

// UsePreviousAppDir, the old shortcuts and the finish page note.
function IsLegacyInstall(): Boolean;
begin
  Result := GetLegacyDir() <> '';
end;

// The old-name install is in a folder other than the new {app}.
function IsLegacyUpgrade(): Boolean;
begin
  Result := IsLegacyInstall() and not SameDir(GetLegacyDir(), ExpandConstant('{app}'));
end;

// {code:LegacyAppDir} in [InstallDelete]. Without an old folder it names a path inside
// Setup's own temporary folder that does not exist: never a drive root or a parent.
function LegacyAppDir(Param: String): String;
begin
  if IsLegacyUpgrade() then
    Result := GetLegacyDir()
  else
    Result := ExpandConstant('{tmp}\no-legacy-install');
end;

function InitializeSetup(): Boolean;
begin
  if IsLegacyInstall() then
    Log('Upgrading the ' + LegacyName + ' install in ' + GetLegacyDir());
  Result := True;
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
  WmgSendMessageTimeout(WMG_HWND_BROADCAST, WMG_WM_SETTINGCHANGE, 0, 'Environment',
    WMG_SMTO_ABORTIFHUNG, 5000, Ignored);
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

// Removes only the Dir entry; the rest of the user's PATH is written back unchanged.
// When no other entry is left (nothing, or only ';' and spaces), the value is deleted
// instead (an empty user Path would remain as a stray value after the uninstall).
function RemovePathEntry(const Dir: String): Boolean;
var
  Value, Kept: String;
  Removed: Boolean;
begin
  Result := False;
  if not RegQueryStringValue(HKCU, EnvironmentKey, 'Path', Value) then
    Exit;
  Kept := WithoutDir(Value, Dir, Removed);
  if not Removed then
    Exit;
  if NoEntries(Kept) then
    Result := RegDeleteValue(HKCU, EnvironmentKey, 'Path')
  else
    Result := RegWriteExpandStringValue(HKCU, EnvironmentKey, 'Path', Kept);
end;

function RemoveAppFromPath(): Boolean;
begin
  Result := RemovePathEntry(ExpandConstant('{app}'));
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    // ChangesEnvironment=yes broadcasts WM_SETTINGCHANGE when Setup finishes.
    if IsLegacyUpgrade() then
      RemovePathEntry(GetLegacyDir());
    if WizardIsTaskSelected('addtopath') then
      AddAppToPath()
    else
      RemoveAppFromPath();
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
var
  Grown: Integer;
begin
  if (CurPageID = wpFinished) and IsLegacyInstall() then
  begin
    WizardForm.FinishedLabel.Caption := WizardForm.FinishedLabel.Caption + #13#10#13#10 +
      FmtMessage(CustomMessage('LegacyUpgraded'), [ExpandConstant('{localappdata}\') +
        LegacyDataDir, LegacyName]);
    Grown := WizardForm.AdjustLabelHeight(WizardForm.FinishedLabel);
    WizardForm.RunList.Top := WizardForm.RunList.Top + Grown;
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
    MsgBox(FmtMessage(CustomMessage('DataKept'), [ExpandConstant('{localappdata}\{#AppName}')]),
      mbInformation, MB_OK);
end;
