; Instalador de STARBLITZ Desktop para Windows (NSIS, por usuario, sin permisos de administrador).
Unicode true
!include "MUI2.nsh"
!include "FileFunc.nsh"

!define APPNAME "STARBLITZ"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\STARBLITZ"

Name "${APPNAME}"
Caption "Instalar ${APPNAME} ${VERSION}"
OutFile "${OUTFILE}"
InstallDir "$LOCALAPPDATA\Programs\STARBLITZ"
InstallDirRegKey HKCU "Software\STARBLITZ" "InstallDir"
RequestExecutionLevel user
!ifdef RAPIDO
  SetCompress off   ; solo para las pruebas del flujo `tauri`
!else
  SetCompressor /SOLID lzma
  SetCompressorDictSize 64
!endif
BrandingText "STARBLITZ ${VERSION}"
; VERSION_NUM = X.Y.Z numérica (sin sufijo de prerelease): VIProductVersion solo admite cuatro números.
!ifndef VERSION_NUM
  !define VERSION_NUM "${VERSION}"
!endif
VIProductVersion "${VERSION_NUM}.0"
VIAddVersionKey /LANG=3082 "ProductName" "STARBLITZ"
VIAddVersionKey /LANG=3082 "FileDescription" "Instalador de STARBLITZ"
VIAddVersionKey /LANG=3082 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=3082 "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=3082 "LegalCopyright" "Licencia MIT"

!define MUI_ICON "${ICON}"
!define MUI_UNICON "${ICON}"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "Bienvenido a STARBLITZ"
!define MUI_WELCOMEPAGE_TEXT "STARBLITZ traduce mangas y cómics al español en tu propio equipo, sin suscripciones ni servidores externos.$\r$\n$\r$\nPulsa Siguiente para continuar."
!define MUI_FINISHPAGE_RUN "$INSTDIR\STARBLITZ.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Abrir STARBLITZ"

; Al actualizar desde la app (/UPDATE) solo se ve el progreso: ni licencia, ni carpeta, ni página final.
Var Actualizando
!define MUI_PAGE_CUSTOMFUNCTION_PRE SaltarSiActualiza
!insertmacro MUI_PAGE_WELCOME
!define MUI_PAGE_CUSTOMFUNCTION_PRE SaltarSiActualiza
!insertmacro MUI_PAGE_LICENSE "${LICENSE}"
!define MUI_PAGE_CUSTOMFUNCTION_PRE SaltarSiActualiza
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_PAGE_CUSTOMFUNCTION_PRE SaltarSiActualiza
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Spanish"

Function .onInit
  ${GetParameters} $0
  ClearErrors
  ${GetOptions} $0 "/UPDATE" $1
  IfErrors +3
    StrCpy $Actualizando "1"
    SetAutoClose true
FunctionEnd

Function SaltarSiActualiza
  StrCmp $Actualizando "1" 0 +2
    Abort
FunctionEnd

; Actualizar con marcha atrás: la versión instalada se aparta en «previa» (cambiar de nombre es instantáneo) y no se borra hasta que la nueva
; confirma que arrancó. La otra mitad está en apps/desktop/src-tauri/src/main.rs.
Function Apartar
  RMDir /r "$INSTDIR\previa"
  Delete "$INSTDIR\arranque-correcto"
  Delete "$INSTDIR\arranque-fallido"
  CreateDirectory "$INSTDIR\previa"
  StrCpy $1 0
  repetir:   ; la app y su motor pueden tardar unos segundos en soltar los archivos
    ClearErrors
    IfFileExists "$INSTDIR\resources\*.*" 0 +2
      Rename "$INSTDIR\resources" "$INSTDIR\previa\resources"
    IfFileExists "$INSTDIR\STARBLITZ.exe" 0 +2
      Rename "$INSTDIR\STARBLITZ.exe" "$INSTDIR\previa\STARBLITZ.exe"
    IfErrors 0 listo
    IntOp $1 $1 + 1
    IntCmp $1 30 fallo
    nsExec::Exec 'taskkill /IM STARBLITZ.exe /F'
    Sleep 1000
    Goto repetir
  fallo:
    Call Restaurar
    Exec '"$INSTDIR\STARBLITZ.exe"'
    SetErrorLevel 2
    Quit
  listo:
FunctionEnd

Function Restaurar
  nsExec::Exec 'taskkill /IM STARBLITZ.exe /T /F'
  Sleep 1500
  IfFileExists "$INSTDIR\previa\resources\*.*" 0 +3
    RMDir /r "$INSTDIR\resources"
    Rename "$INSTDIR\previa\resources" "$INSTDIR\resources"
  IfFileExists "$INSTDIR\previa\STARBLITZ.exe" 0 +3
    Delete "$INSTDIR\STARBLITZ.exe"
    Rename "$INSTDIR\previa\STARBLITZ.exe" "$INSTDIR\STARBLITZ.exe"
  RMDir "$INSTDIR\previa"
  Delete "$INSTDIR\arranque-correcto"
  Delete "$INSTDIR\arranque-fallido"
FunctionEnd

; Anota qué versión falló (la app lo explica y no la vuelve a ofrecer) y abre la anterior.
Function Deshacer
  Call Restaurar
  FileOpen $0 "$INSTDIR\actualizacion-fallida.txt" w
  FileWrite $0 "${VERSION}"
  FileClose $0
  Exec '"$INSTDIR\STARBLITZ.exe"'
  SetErrorLevel 3
  Quit
FunctionEnd

; Abre la versión nueva y espera a que confirme que funciona (3 minutos como mucho: el primer arranque puede ser lento).
Function AbrirYComprobar
  HideWindow
  Exec '"$INSTDIR\STARBLITZ.exe"'
  StrCpy $1 0
  esperar:
    Sleep 1000
    IfFileExists "$INSTDIR\arranque-correcto" correcto
    IfFileExists "$INSTDIR\arranque-fallido" incorrecto
    IntOp $1 $1 + 1
    IntCmp $1 180 incorrecto
    Goto esperar
  incorrecto:
    Call Deshacer
  correcto:
    Delete "$INSTDIR\arranque-correcto"
    RMDir /r "$INSTDIR\previa"
FunctionEnd

; La carpeta de destino siempre termina en \STARBLITZ: así el desinstalador nunca puede borrar otra cosa.
Function .onVerifyInstDir
  ${GetFileName} "$INSTDIR" $0
  StrCmp $0 "STARBLITZ" +2
    StrCpy $INSTDIR "$INSTDIR\STARBLITZ"
FunctionEnd

!ifdef WEBVIEW2
; Windows 11 ya incluye WebView2; en algún Windows 10 puede faltar. No se descarga nada sin preguntar.
Section "-WebView2"
  ReadRegStr $0 HKLM "SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" "pv"
  StrCmp $0 "" 0 +2
    ReadRegStr $0 HKCU "Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" "pv"
  StrCmp $0 "" 0 listo
    MessageBox MB_YESNO|MB_ICONQUESTION "STARBLITZ necesita Microsoft Edge WebView2, un componente gratuito de Windows que falta en este equipo.$\r$\n$\r$\n¿Abrir la página oficial de Microsoft para descargarlo?" /SD IDNO IDNO listo
      ExecShell "open" "https://developer.microsoft.com/microsoft-edge/webview2/"
  listo:
SectionEnd
!endif

Section "STARBLITZ" SecMain
  SectionIn RO
  ; Cierra una instancia abierta para poder sustituir los archivos.
  nsExec::Exec 'taskkill /IM STARBLITZ.exe /F'
  Sleep 800
  SetOutPath "$INSTDIR"
  StrCmp $Actualizando "1" 0 +3
    Call Apartar
    Goto +2
    RMDir /r "$INSTDIR\resources"
  ; Restos de una versión con Electron (la carpeta siempre es \STARBLITZ: ver .onVerifyInstDir).
  RMDir /r "$INSTDIR\locales"
  Delete "$INSTDIR\*.dll"
  Delete "$INSTDIR\*.pak"
  Delete "$INSTDIR\*.bin"
  Delete "$INSTDIR\*.dat"
  ClearErrors
  File /r "${SRC}\*.*"
  IfErrors 0 copiado   ; disco lleno o archivo bloqueado: la versión anterior vuelve a su sitio
    StrCmp $Actualizando "1" 0 +2
      Call Deshacer
    Abort "No se pudieron copiar los archivos. Comprueba el espacio libre en el disco."
  copiado:
  Delete "$INSTDIR\portable.txt"
  StrCmp $Actualizando "1" 0 +2   ; antes del registro: si se deshace, Windows sigue mostrando la versión que queda
    Call AbrirYComprobar
  WriteUninstaller "$INSTDIR\Desinstalar STARBLITZ.exe"
  CreateDirectory "$SMPROGRAMS\STARBLITZ"
  CreateShortcut "$SMPROGRAMS\STARBLITZ\STARBLITZ.lnk" "$INSTDIR\STARBLITZ.exe"
  CreateShortcut "$SMPROGRAMS\STARBLITZ\Desinstalar STARBLITZ.lnk" "$INSTDIR\Desinstalar STARBLITZ.exe"
  CreateShortcut "$DESKTOP\STARBLITZ.lnk" "$INSTDIR\STARBLITZ.exe"
  WriteRegStr HKCU "Software\STARBLITZ" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "STARBLITZ"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "STARBLITZ"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\STARBLITZ.exe"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\Desinstalar STARBLITZ.exe"'
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1
  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  WriteRegDWORD HKCU "${UNINST_KEY}" "EstimatedSize" $0
SectionEnd

Section "Uninstall"
  nsExec::Exec 'taskkill /IM STARBLITZ.exe /F'
  Sleep 800
  ; Solo se borra lo que instaló STARBLITZ. Los proyectos y modelos (en %APPDATA%\STARBLITZ) se conservan.
  RMDir /r "$INSTDIR\previa"
  RMDir /r "$INSTDIR\resources"
  RMDir /r "$INSTDIR\locales"
  Delete "$INSTDIR\*.dll"
  Delete "$INSTDIR\*.pak"
  Delete "$INSTDIR\*.bin"
  Delete "$INSTDIR\*.dat"
  Delete "$INSTDIR\*.json"
  Delete "$INSTDIR\*.html"
  Delete "$INSTDIR\*.txt"
  Delete "$INSTDIR\*.md"
  Delete "$INSTDIR\LICENSE"
  Delete "$INSTDIR\version"
  Delete "$INSTDIR\STARBLITZ.exe"
  Delete "$INSTDIR\Desinstalar STARBLITZ.exe"
  RMDir "$INSTDIR"
  Delete "$DESKTOP\STARBLITZ.lnk"
  RMDir /r "$SMPROGRAMS\STARBLITZ"
  DeleteRegKey HKCU "${UNINST_KEY}"
  DeleteRegKey HKCU "Software\STARBLITZ"
SectionEnd
