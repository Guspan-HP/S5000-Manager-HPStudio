; =====================================================================
;  Instalador de S5000 Manager  (NSIS 3)
;  Guspan · Habitaculo Perfecto Studios · Gustavo@com-3.es
;
;  No se compila a mano: lo hace tools/build.py, que pasa estas definiciones:
;    /DVERSION=1.27.0 /DSTAGE=<carpeta con los archivos>  /DOUTFILE=<Setup.exe>
;  Instala por usuario (sin permisos de administrador) en
;  %LOCALAPPDATA%\Programs\S5000 Manager, crea el icono del Escritorio y del menu Inicio,
;  instala las librerias USB (pyusb, libusb-package) sin conexion y registra el desinstalador.
; =====================================================================
Unicode true
SetCompressor /SOLID lzma

!ifndef VERSION
  !define VERSION "0.0.0"
!endif
!define APPNAME   "S5000 Manager"
!define PUBLISHER "Habitaculo Perfecto Studios"
!define CONTACT   "Gustavo@com-3.es"
!define UNINSTKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\S5000Manager"
!define MAINFILE  "S5000_Manager.pyw"

Name "${APPNAME} ${VERSION}"
OutFile "${OUTFILE}"
InstallDir "$LOCALAPPDATA\Programs\S5000 Manager"
InstallDirRegKey HKCU "Software\S5000Manager" "InstallDir"
RequestExecutionLevel user
BrandingText "${APPNAME} ${VERSION} · Guspan — ${PUBLISHER}"

VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "${APPNAME}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "CompanyName" "${PUBLISHER}"
VIAddVersionKey "LegalCopyright" "Guspan · ${PUBLISHER}"
VIAddVersionKey "FileDescription" "Instalador de ${APPNAME}"

!include "MUI2.nsh"
!include "LogicLib.nsh"

!define MUI_ICON   "installer.ico"
!define MUI_UNICON "installer.ico"
!define MUI_WELCOMEFINISHPAGE_BITMAP "wizard.bmp"
!define MUI_UNWELCOMEFINISHPAGE_BITMAP "wizard.bmp"
!define MUI_HEADERIMAGE
!define MUI_HEADERIMAGE_RIGHT
!define MUI_HEADERIMAGE_BITMAP "header.bmp"
!define MUI_ABORTWARNING
!define MUI_LANGDLL_ALLLANGUAGES

!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchApp
!define MUI_FINISHPAGE_SHOWREADME
!define MUI_FINISHPAGE_SHOWREADME_TEXT "$(TXT_OPENMANUAL)"
!define MUI_FINISHPAGE_SHOWREADME_FUNCTION OpenManual
!define MUI_FINISHPAGE_SHOWREADME_NOTCHECKED

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "Spanish"
!insertmacro MUI_LANGUAGE "English"
!insertmacro MUI_LANGUAGE "French"

LangString TXT_OPENMANUAL ${LANG_SPANISH} "Abrir el manual"
LangString TXT_OPENMANUAL ${LANG_ENGLISH} "Open the manual"
LangString TXT_OPENMANUAL ${LANG_FRENCH}  "Ouvrir le manuel"
LangString TXT_NOPY ${LANG_SPANISH} "No se ha encontrado Python 3 en este PC.$\r$\n$\r$\nS5000 Manager necesita Python 3.10 o posterior (python.org), instalado con la opción 'Add python.exe to PATH'.$\r$\n$\r$\n¿Abrir ahora la página de descarga? La instalación continuará; cuando tengas Python, vuelve a ejecutar este instalador para terminar."
LangString TXT_NOPY ${LANG_ENGLISH} "Python 3 was not found on this PC.$\r$\n$\r$\nS5000 Manager needs Python 3.10 or later (python.org), installed with the 'Add python.exe to PATH' option.$\r$\n$\r$\nOpen the download page now? Setup will continue; once Python is installed, run this installer again to finish."
LangString TXT_NOPY ${LANG_FRENCH}  "Python 3 est introuvable sur ce PC.$\r$\n$\r$\nS5000 Manager a besoin de Python 3.10 ou plus récent (python.org), installé avec l'option « Add python.exe to PATH ».$\r$\n$\r$\nOuvrir maintenant la page de téléchargement ? L'installation continue ; une fois Python installé, relancez cet installateur pour terminer."
LangString TXT_LIBS ${LANG_SPANISH} "Instalando las librerías USB (pyusb, libusb-package)…"
LangString TXT_LIBS ${LANG_ENGLISH} "Installing the USB libraries (pyusb, libusb-package)…"
LangString TXT_LIBS ${LANG_FRENCH}  "Installation des bibliothèques USB (pyusb, libusb-package)…"
LangString TXT_LIBSFAIL ${LANG_SPANISH} "No se pudieron instalar las librerías USB. Abre una ventana de comandos y ejecuta:$\r$\n$\r$\npy -m pip install pyusb libusb-package"
LangString TXT_LIBSFAIL ${LANG_ENGLISH} "The USB libraries could not be installed. Open a command prompt and run:$\r$\n$\r$\npy -m pip install pyusb libusb-package"
LangString TXT_LIBSFAIL ${LANG_FRENCH}  "Les bibliothèques USB n'ont pas pu être installées. Ouvrez une invite de commandes et lancez :$\r$\n$\r$\npy -m pip install pyusb libusb-package"
LangString TXT_UNINST ${LANG_SPANISH} "Desinstalar S5000 Manager"
LangString TXT_UNINST ${LANG_ENGLISH} "Uninstall S5000 Manager"
LangString TXT_UNINST ${LANG_FRENCH}  "Désinstaller S5000 Manager"
LangString TXT_RUNNING ${LANG_SPANISH} "Cierra S5000 Manager antes de continuar y pulsa Reintentar."
LangString TXT_RUNNING ${LANG_ENGLISH} "Close S5000 Manager before continuing and press Retry."
LangString TXT_RUNNING ${LANG_FRENCH}  "Fermez S5000 Manager avant de continuer et appuyez sur Réessayer."

Var PYCMD      ; orden de Python que funciona ("py -3" o "python")
Var PYW        ; ruta de pythonw.exe para el acceso directo (sin ventana negra)

Function .onInit
  !insertmacro MUI_LANGDLL_DISPLAY
FunctionEnd

Function un.onInit
  !insertmacro MUI_UNGETLANGUAGE
FunctionEnd

; Busca Python 3 y su pythonw.exe
Function FindPython
  StrCpy $PYCMD ""
  StrCpy $PYW ""
  nsExec::ExecToStack `py -3 -c "import sys,os;sys.stdout.write(os.path.join(os.path.dirname(sys.executable),'pythonw.exe'))"`
  Pop $0
  Pop $1
  ${If} $0 == 0
    StrCpy $PYCMD "py -3"
  ${Else}
    nsExec::ExecToStack `python -c "import sys,os;sys.stdout.write(os.path.join(os.path.dirname(sys.executable),'pythonw.exe'))"`
    Pop $0
    Pop $1
    ${If} $0 == 0
      StrCpy $PYCMD "python"
    ${EndIf}
  ${EndIf}
  ${If} $PYCMD != ""
    ${If} ${FileExists} "$1"
      StrCpy $PYW $1
    ${EndIf}
  ${EndIf}
FunctionEnd

Section "S5000 Manager" SecMain
  SectionIn RO
  SetOutPath "$INSTDIR"
  ; si el programa esta abierto, el archivo principal estara bloqueado
  retry:
  ClearErrors
  FileOpen $0 "$INSTDIR\${MAINFILE}" a
  ${If} ${Errors}
    ${If} ${FileExists} "$INSTDIR\${MAINFILE}"
      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$(TXT_RUNNING)" IDRETRY retry
      Abort
    ${EndIf}
  ${Else}
    FileClose $0
  ${EndIf}

  File "${STAGE}\${MAINFILE}"
  File "${STAGE}\s5000_icon.ico"
  File "${STAGE}\s5000_icon.png"
  File "${STAGE}\Manual_S5000_Manager.html"
  File "${STAGE}\Manual_S5000_Manager_EN.html"
  File "${STAGE}\Manual_S5000_Manager_FR.html"
  File "${STAGE}\LEEME.txt"
  File "${STAGE}\README_EN.txt"
  File "${STAGE}\LISEZMOI_FR.txt"
  File "${STAGE}\VERSION.txt"
  SetOutPath "$INSTDIR\wheels"
  File "${STAGE}\wheels\*.whl"
  SetOutPath "$INSTDIR"

  ; --- Python y librerias USB (sin conexion, desde las ruedas incluidas) ---
  Call FindPython
  ${If} $PYCMD == ""
    MessageBox MB_YESNO|MB_ICONEXCLAMATION "$(TXT_NOPY)" IDNO +2
      ExecShell "open" "https://www.python.org/downloads/windows/"
  ${Else}
    DetailPrint "$(TXT_LIBS)"
    nsExec::ExecToLog '$PYCMD -m pip install --disable-pip-version-check --no-index --find-links "$INSTDIR\wheels" pyusb libusb-package'
    Pop $0
    ${If} $0 != 0
      ; segundo intento con internet (por si la version de Python necesita otras ruedas)
      nsExec::ExecToLog '$PYCMD -m pip install --disable-pip-version-check pyusb libusb-package'
      Pop $0
      ${If} $0 != 0
        MessageBox MB_OK|MB_ICONEXCLAMATION "$(TXT_LIBSFAIL)"
      ${EndIf}
    ${EndIf}
    ; Audio de baja latencia (ASIO/WASAPI): opcional, si falla se usa el reproductor de Windows
    nsExec::ExecToLog '$PYCMD -m pip install --disable-pip-version-check --no-index --find-links "$INSTDIR\wheels" sounddevice'
    Pop $0
    ${If} $0 != 0
      nsExec::ExecToLog '$PYCMD -m pip install --disable-pip-version-check sounddevice'
      Pop $0
    ${EndIf}
  ${EndIf}

  ; --- Accesos directos (Escritorio y menu Inicio) ---
  ; Se usa un nombre de icono con la version para que Windows no muestre uno antiguo de su cache
  CopyFiles /SILENT "$INSTDIR\s5000_icon.ico" "$INSTDIR\s5000_manager_${VERSION}.ico"
  ${If} $PYW != ""
    CreateShortCut "$DESKTOP\S5000 Manager.lnk" "$PYW" '"$INSTDIR\${MAINFILE}"' "$INSTDIR\s5000_manager_${VERSION}.ico" 0 SW_SHOWNORMAL "" "S5000 Manager — Guspan · ${PUBLISHER}"
    CreateDirectory "$SMPROGRAMS\S5000 Manager"
    CreateShortCut "$SMPROGRAMS\S5000 Manager\S5000 Manager.lnk" "$PYW" '"$INSTDIR\${MAINFILE}"' "$INSTDIR\s5000_manager_${VERSION}.ico" 0
  ${Else}
    CreateShortCut "$DESKTOP\S5000 Manager.lnk" "$INSTDIR\${MAINFILE}" "" "$INSTDIR\s5000_manager_${VERSION}.ico" 0
    CreateDirectory "$SMPROGRAMS\S5000 Manager"
    CreateShortCut "$SMPROGRAMS\S5000 Manager\S5000 Manager.lnk" "$INSTDIR\${MAINFILE}" "" "$INSTDIR\s5000_manager_${VERSION}.ico" 0
  ${EndIf}
  CreateShortCut "$SMPROGRAMS\S5000 Manager\Manual.lnk" "$INSTDIR\Manual_S5000_Manager.html"
  CreateShortCut "$SMPROGRAMS\S5000 Manager\$(TXT_UNINST).lnk" "$INSTDIR\Desinstalar.exe"

  ; --- Desinstalador y entrada en "Aplicaciones instaladas" ---
  WriteUninstaller "$INSTDIR\Desinstalar.exe"
  WriteRegStr HKCU "Software\S5000Manager" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNINSTKEY}" "DisplayName" "${APPNAME}"
  WriteRegStr HKCU "${UNINSTKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINSTKEY}" "Publisher" "${PUBLISHER}"
  WriteRegStr HKCU "${UNINSTKEY}" "Contact" "${CONTACT}"
  WriteRegStr HKCU "${UNINSTKEY}" "DisplayIcon" "$INSTDIR\s5000_icon.ico"
  WriteRegStr HKCU "${UNINSTKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINSTKEY}" "UninstallString" '"$INSTDIR\Desinstalar.exe"'
  WriteRegDWORD HKCU "${UNINSTKEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINSTKEY}" "NoRepair" 1
SectionEnd

Function LaunchApp
  ${If} $PYW != ""
    Exec '"$PYW" "$INSTDIR\${MAINFILE}"'
  ${Else}
    ExecShell "open" "$INSTDIR\${MAINFILE}"
  ${EndIf}
FunctionEnd

Function OpenManual
  ${If} $LANGUAGE == ${LANG_ENGLISH}
    ExecShell "open" "$INSTDIR\Manual_S5000_Manager_EN.html"
  ${ElseIf} $LANGUAGE == ${LANG_FRENCH}
    ExecShell "open" "$INSTDIR\Manual_S5000_Manager_FR.html"
  ${Else}
    ExecShell "open" "$INSTDIR\Manual_S5000_Manager.html"
  ${EndIf}
FunctionEnd

Section "Uninstall"
  Delete "$DESKTOP\S5000 Manager.lnk"
  RMDir /r "$SMPROGRAMS\S5000 Manager"
  Delete "$INSTDIR\${MAINFILE}"
  Delete "$INSTDIR\s5000_icon.ico"
  Delete "$INSTDIR\s5000_icon.png"
  Delete "$INSTDIR\s5000_manager_*.ico"
  Delete "$INSTDIR\Manual_S5000_Manager.html"
  Delete "$INSTDIR\Manual_S5000_Manager_EN.html"
  Delete "$INSTDIR\Manual_S5000_Manager_FR.html"
  Delete "$INSTDIR\LEEME.txt"
  Delete "$INSTDIR\README_EN.txt"
  Delete "$INSTDIR\LISEZMOI_FR.txt"
  Delete "$INSTDIR\VERSION.txt"
  RMDir /r "$INSTDIR\wheels"
  Delete "$INSTDIR\Desinstalar.exe"
  ; se conservan la configuracion y las trazas del usuario; si no queda nada, se borra la carpeta
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "${UNINSTKEY}"
  DeleteRegKey HKCU "Software\S5000Manager"
SectionEnd
