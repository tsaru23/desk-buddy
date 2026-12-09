; desk-buddy のインストーラー（Inno Setup 6）
;
;   ISCC.exe /DAppVersion=0.2.0 packaging\desk-buddy.iss
;
; （packaging\build.ps1 が pyproject.toml のバージョンを渡して実行する）
; 先に PyInstaller で dist\desk-buddy\ を作っておくこと。
;
; ユーザー単位のインストールなので管理者権限は要らない。
; データフォルダ %USERPROFILE%\.desk-buddy にはインストーラーは触らない
; （アンインストールでも消さない）。

#ifndef AppVersion
  #define AppVersion "0.2.0"
#endif

#define AppName "desk-buddy"
#define AppExe "desk-buddy.exe"
#define DistDir "..\dist\desk-buddy"

[Setup]
; 固定の識別子。変えると別のアプリとして扱われ、上書き更新できなくなる
AppId={{6E3B0C52-9A1D-4F7E-8B25-D3A1C4E7F096}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=desk-buddy
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=output
OutputBaseFilename=desk-buddy-setup-{#AppVersion}
SetupIconFile=..\build\desk-buddy.ico
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; 動いている desk-buddy.exe があれば、閉じてから上書き / 削除する
CloseApplications=yes

[Languages]
Name: "japanese"; MessagesFile: "compiler:Languages\Japanese.isl"

[Tasks]
Name: "autostart"; Description: "ログオン時に自動で起動する（観測だけ行う常駐。マスコットは出ません）"; GroupDescription: "起動の設定:"

[Files]
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\マスコットを表示"; Filename: "{app}\{#AppExe}"; Parameters: "--replace"; WorkingDir: "{app}"; HotKey: "ctrl+alt+b"; Comment: "マスコットを表示する（Ctrl+Alt+B）"
Name: "{group}\desk-buddy を止める"; Filename: "{app}\{#AppExe}"; Parameters: "--stop"; WorkingDir: "{app}"; HotKey: "ctrl+alt+k"; Comment: "動いている desk-buddy を止める（Ctrl+Alt+K）"
Name: "{group}\スクリーンタイム"; Filename: "{app}\{#AppExe}"; Parameters: "--report"; WorkingDir: "{app}"; Comment: "今日のスクリーンタイムを開く"
Name: "{userstartup}\{#AppName}"; Filename: "{app}\{#AppExe}"; Parameters: "--logger-only"; WorkingDir: "{app}"; Tasks: autostart

[Run]
Filename: "{app}\{#AppExe}"; Parameters: "--replace"; WorkingDir: "{app}"; Description: "マスコットを表示する"; Flags: nowait postinstall skipifsilent unchecked

[UninstallDelete]
; 実行中に増えたファイルがあってもインストール先ごと消す（データフォルダは別の場所）
Type: filesandordirs; Name: "{app}"

[Code]
function DataDir: String;
begin
  Result := ExpandConstant('{%USERPROFILE}\.desk-buddy');
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpFinished then
    WizardForm.FinishedLabel.Caption := WizardForm.FinishedLabel.Caption + #13#10#13#10 +
      '記録したデータは次のフォルダに保存されます。アンインストールしても消えません。' + #13#10 + DataDir;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usDone) and not UninstallSilent then
    MsgBox('desk-buddy を削除しました。' + #13#10#13#10 +
      '記録したデータは残してあります。不要なら次のフォルダを削除してください。' + #13#10 + DataDir,
      mbInformation, MB_OK);
end;
