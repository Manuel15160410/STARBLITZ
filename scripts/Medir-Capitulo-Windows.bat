@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
rem ---------------------------------------------------------------------------------------------------------------
rem  Etapa 2: mide STARBLITZ con un capitulo tuyo en este equipo (detectores, Hy-MT3 1.8B frente a 7B, Vulkan frente a CUDA).
rem
rem  Uso:  doble clic                                   -> pregunta el capitulo y el idioma
rem        Medir-Capitulo-Windows.bat --rapida          -> 3 paginas, para comprobar que todo funciona
rem        Medir-Capitulo-Windows.bat "C:\mangas\cap1.zip" --idioma ja --paginas 20
rem
rem  Usa el Python, las bibliotecas y el llama-server de la aplicacion instalada, con el motor de ESTA copia del codigo.
rem  No toca los proyectos ni los modelos de tu aplicacion: todo va a .cache\medicion. El capitulo no sale del equipo.
rem ---------------------------------------------------------------------------------------------------------------
for %%I in ("%~dp0..") do set "ROOT=%%~fI"

set "APPDIR="
if defined STARBLITZ_APP if exist "%STARBLITZ_APP%\resources\engine\python\python.exe" set "APPDIR=%STARBLITZ_APP%"
if not defined APPDIR if exist "%ROOT%\dist\STARBLITZ-win-x64\resources\engine\python\python.exe" set "APPDIR=%ROOT%\dist\STARBLITZ-win-x64"
if not defined APPDIR if exist "%LOCALAPPDATA%\Programs\STARBLITZ\resources\engine\python\python.exe" set "APPDIR=%LOCALAPPDATA%\Programs\STARBLITZ"
if not defined APPDIR goto :noapp
if not exist "%ROOT%\engine\starblitz_engine\__main__.py" goto :norepo
if not exist "%ROOT%\tools\medir_capitulo.py" goto :norepo

set "STARBLITZ_ENGINE_CWD=%ROOT%\engine"
set "PYTHONPATH=%ROOT%\engine"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
cd /d "%ROOT%"
"%APPDIR%\resources\engine\python\python.exe" -X utf8 "%ROOT%\tools\medir_capitulo.py" --llama-server "%APPDIR%\resources\llama\llama-server.exe" %*
set "RC=%ERRORLEVEL%"
echo.
if "%RC%"=="0" (echo  Medicion completa.) else (echo  Medicion con avisos o errores: estan en informe.md)
if exist "%ROOT%\.cache\medicion" start "" explorer "%ROOT%\.cache\medicion"
pause
exit /b %RC%

:noapp
echo No encuentro STARBLITZ. Instala la version 0.0.2 o define STARBLITZ_APP con la carpeta que contiene STARBLITZ.exe.
pause
exit /b 2

:norepo
echo Esta copia del codigo esta incompleta. Descarga el ZIP completo del repositorio y extraelo antes de ejecutar este archivo.
pause
exit /b 2
