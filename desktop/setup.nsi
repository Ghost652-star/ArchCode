Unicode True
!include MUI2.nsh
!include LogicLib.nsh
!include FileFunc.nsh
Name "ArchCode"
OutFile "out\ArchCode-0.3.1-windows-x64-setup.exe"
InstallDir "$LOCALAPPDATA\Programs\ArchCode"
InstallDirRegKey HKCU "Software\ArchCode" "InstallDirectory"
RequestExecutionLevel user
!define MUI_ICON "icons\icon.ico"
!define MUI_UNICON "icons\icon.ico"
Var DataRoot
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!define MUI_DIRECTORYPAGE_VARIABLE $DataRoot
!define MUI_DIRECTORYPAGE_TEXT_TOP "选择用户数据目录，用于保存配置、技能、记忆和浏览器数据。升级时请保留原路径。"
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\ArchCode.exe"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
Function .onInit
  IfFileExists "$PROGRAMFILES32\Microsoft\EdgeWebView\Application\*" ready
  IfFileExists "$LOCALAPPDATA\Microsoft\EdgeWebView\Application\*" ready
  IfSilent ready
  MessageBox MB_YESNO "未检测到 WebView2，是否打开微软官方下载页面？安装运行时后请重新运行安装程序。" IDNO ready
  ExecShell "open" "https://developer.microsoft.com/microsoft-edge/webview2/"
  Abort
  ready:
  ReadRegStr $DataRoot HKCU "Software\ArchCode" "DataDirectory"
  StrCmp $DataRoot "" 0 +2
  StrCpy $DataRoot "$LOCALAPPDATA\ArchCode\Data"
FunctionEnd
Section "ArchCode"
  SectionIn RO
  StrLen $0 "$INSTDIR\"
  StrCpy $1 "$DataRoot\" $0
  StrCmp $1 "$INSTDIR\" bad
  StrLen $0 "$DataRoot\"
  StrCpy $1 "$INSTDIR\" $0
  StrCmp $1 "$DataRoot\" bad
  IfFileExists "$INSTDIR\ArchCode-uninstall.exe" valid
  IfFileExists "$INSTDIR\*.*" bad valid
  bad:
  MessageBox MB_ICONSTOP "请选择空的程序安装目录，并确保两个目录相互独立。"
  Abort
  valid:
  ClearErrors
  CreateDirectory "$DataRoot"
  IfErrors 0 +2
  Abort
  SetOutPath "$INSTDIR"
  File /oname=ArchCode.exe "target\release\archcode-desktop.exe"
  SetOutPath "$INSTDIR\backend"
  File /r "out\backend\*.*"
  SetOutPath "$INSTDIR"
  WriteUninstaller "$INSTDIR\ArchCode-uninstall.exe"
  WriteRegStr HKCU "Software\ArchCode" "InstallDirectory" "$INSTDIR"
  WriteRegStr HKCU "Software\ArchCode" "DataDirectory" "$DataRoot"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ArchCode" "DisplayName" "ArchCode"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ArchCode" "DisplayIcon" "$INSTDIR\ArchCode.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ArchCode" "DisplayVersion" "0.3.1"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ArchCode" "UninstallString" '"$INSTDIR\ArchCode-uninstall.exe"'
SectionEnd
Section "桌面快捷方式"
  CreateShortcut "$DESKTOP\ArchCode.lnk" "$INSTDIR\ArchCode.exe"
SectionEnd
Section "开始菜单"
  CreateShortcut "$SMPROGRAMS\ArchCode.lnk" "$INSTDIR\ArchCode.exe"
SectionEnd
Section Uninstall
  !include "out\remove.nsh"
  Delete "$INSTDIR\ArchCode.exe"
  Delete "$INSTDIR\ArchCode-uninstall.exe"
  Delete "$DESKTOP\ArchCode.lnk"
  Delete "$SMPROGRAMS\ArchCode.lnk"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ArchCode"
  DeleteRegValue HKCU "Software\ArchCode" "InstallDirectory"
  RMDir "$INSTDIR"
SectionEnd
