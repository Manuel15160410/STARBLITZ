<#
  Compila STARBLITZ Desktop para Windows x64 como aplicación portátil autocontenida:
    Electron + interfaz + motor Python embebido (python-build-standalone) + dependencias.

  Equivalente nativo de scripts/build-windows.sh para Windows sin WSL ni Git Bash:
  mismos pasos, mismas URL y las mismas huellas SHA-256 verificadas antes de empaquetar.

  Uso (PowerShell, desde la carpeta del proyecto):
    powershell -ExecutionPolicy Bypass -File scripts\build-windows.ps1              # -> dist\STARBLITZ-win-x64\
    powershell -ExecutionPolicy Bypass -File scripts\build-windows.ps1 -Portable    # datos junto al ejecutable
    powershell -ExecutionPolicy Bypass -File scripts\build-windows.ps1 -SkipUiBuild # reutiliza apps\desktop\dist ya compilada
    powershell -ExecutionPolicy Bypass -File scripts\build-windows.ps1 -Zip         # además crea dist\STARBLITZ-win-x64.zip

  Requisitos: Node.js 20+ y npm en el PATH, Python 3 con pip (solo para instalar las
  ruedas win_amd64) y tar.exe (incluido en Windows 10 1803+).
#>
param(
  [string]$Out = '',
  [switch]$Portable,
  [switch]$SkipUiBuild,
  [switch]$Zip
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
# Windows PowerShell 5.1 puede negociar solo TLS 1.0/1.1 y GitHub lo rechaza: se exige TLS 1.2 como mínimo.
try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch { }

$Root = Split-Path $PSScriptRoot -Parent
if (-not $Out) { $Out = Join-Path $Root 'dist\STARBLITZ-win-x64' }
$Cache = Join-Path $Root '.cache\build'

function Step([string]$msg) { Write-Host "`n>> $msg" -ForegroundColor Magenta }
function Say([string]$msg, [string]$color = $null) {
  if ($color) { Write-Host $msg -ForegroundColor $color } else { Write-Host $msg }
}

# Ejecuta un programa nativo mostrando toda su salida y falla con un mensaje claro si el código no es 0.
# (Con $ErrorActionPreference='Stop', PowerShell 5.1 convierte cualquier línea de stderr en excepción: se evita.)
function Invoke-Native([string]$what, [string]$exe, [string[]]$arguments = @(), [string]$dir = '') {
  Say ('$ ' + $exe + ' ' + ($arguments -join ' '))
  $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  $global:LASTEXITCODE = 0
  if ($dir) { Push-Location $dir }
  try {
    & $exe @arguments 2>&1 | ForEach-Object { "$_" } | Out-Host
    $code = $LASTEXITCODE
  } finally {
    if ($dir) { Pop-Location }
    $ErrorActionPreference = $prev
  }
  if ($code -ne 0) { throw "$what falló (código de salida $code)." }
}

# Descarga con caché y reanudación por reintentos; comprueba el SHA-256 (la copia en caché también).
function Fetch([string]$url, [string]$dest, [string]$sha256) {
  if (-not (Test-Path $dest)) {
    for ($i = 1; $i -le 4; $i++) {
      try {
        Invoke-WebRequest -Uri $url -OutFile "$dest.part" -UseBasicParsing
        Move-Item "$dest.part" $dest -Force
        break
      } catch {
        if ($i -eq 4) { throw "No se pudo descargar $url. $($_.Exception.Message)" }
        Start-Sleep -Seconds (3 * $i)
      }
    }
  }
  $have = (Get-FileHash $dest -Algorithm SHA256).Hash.ToLower()
  if ($have -ne $sha256.ToLower()) {
    Remove-Item $dest -Force -ErrorAction SilentlyContinue
    throw "El SHA-256 de $(Split-Path $dest -Leaf) no coincide ($have): se borró la copia en caché."
  }
}

# Versión y hash de Electron: al subir de versión hay que añadir el SHA-256 (win32-x64) de su Release.
$desktopPkg = Get-Content (Join-Path $Root 'apps\desktop\package.json') -Raw | ConvertFrom-Json
$electronVersion = $desktopPkg.devDependencies.electron
$appVersion = $desktopPkg.version
switch ($electronVersion) {
  '38.2.0' { $electronSha256 = '4382b317dbbbc0bbf8a301304749324b88207218aac240b670f1c1247c2a02b0' }
  default { throw "Falta el SHA-256 de Electron $electronVersion (win32-x64) en scripts/build-windows.ps1" }
}

$pyTag = '20260718'
$pyVersion = '3.12.13'
$pyUrl = "https://github.com/astral-sh/python-build-standalone/releases/download/$pyTag/cpython-$pyVersion%2B$pyTag-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
$pySha256 = '0d422a1439ec308e03f47df551bc30f5994727c456e414b026d202bcda9b7c1c'
$llamaTag = 'b12017'
$llamaUrl = "https://github.com/ggml-org/llama.cpp/releases/download/$llamaTag/llama-$llamaTag-bin-win-vulkan-x64.zip"
$llamaSha256 = 'e3d43788fed7b2e5983320975cb21d91fbc2579698a497f0f8cecbe9c029312b'

try {
  Say 'STARBLITZ · compilación de Windows x64 (portátil autocontenida)'
  if (-not (Get-Command node -ErrorAction SilentlyContinue)) { throw 'Falta Node.js 20 o superior en el PATH (https://nodejs.org/es/download).' }
  if (-not (Get-Command tar -ErrorAction SilentlyContinue)) { throw 'Falta tar.exe (incluido en Windows 10 1803+).' }
  New-Item -ItemType Directory -Force $Cache | Out-Null
  New-Item -ItemType Directory -Force (Split-Path $Out -Parent) | Out-Null

  if (-not $SkipUiBuild) {
    Step 'Compilando interfaz y proceso principal'
    $npx = (Get-Command npx.cmd -ErrorAction SilentlyContinue)
    if (-not $npx) { $npx = Get-Command npx }
    Invoke-Native 'La compilación de la interfaz' $npx.Source @('vite', 'build') -Dir (Join-Path $Root 'apps\desktop')
    Invoke-Native 'La compilación del proceso principal' 'node' @('electron/build.mjs') -Dir (Join-Path $Root 'apps\desktop')
  }
  if (-not (Test-Path (Join-Path $Root 'apps\desktop\dist\index.html'))) { throw 'Falta apps\desktop\dist (compila la interfaz).' }
  if (-not (Test-Path (Join-Path $Root 'apps\desktop\dist-electron\main.cjs'))) { throw 'Falta dist-electron (node electron\build.mjs).' }

  Step "Electron $electronVersion (win32-x64)"
  $electronZip = Join-Path $Cache "electron-$electronVersion-win32-x64.zip"
  Fetch "https://github.com/electron/electron/releases/download/v$electronVersion/electron-v$electronVersion-win32-x64.zip" $electronZip $electronSha256
  if (Test-Path $Out) { Remove-Item $Out -Recurse -Force }
  New-Item -ItemType Directory -Force $Out | Out-Null
  Expand-Archive -Force $electronZip $Out
  Move-Item (Join-Path $Out 'electron.exe') (Join-Path $Out 'STARBLITZ.exe') -Force
  Remove-Item (Join-Path $Out 'resources\default_app.asar') -Force -ErrorAction SilentlyContinue

  Step 'Código de la aplicación'
  $app = Join-Path $Out 'resources\app'
  New-Item -ItemType Directory -Force $app | Out-Null
  Copy-Item (Join-Path $Root 'apps\desktop\dist-electron') $app -Recurse -Force
  # package.json del paquete escrito con Node (JSON sin BOM, tal como el script .sh).
  $desktopJson = (Join-Path $Root 'apps\desktop\package.json').Replace('\', '/')
  $appJson = (Join-Path $app 'package.json').Replace('\', '/')
  Invoke-Native 'El package.json del paquete' 'node' @('-e', "const p=require('$desktopJson');require('fs').writeFileSync('$appJson',JSON.stringify({name:'starblitz',productName:'STARBLITZ',version:p.version,description:p.description,main:'dist-electron/main.cjs',author:p.author},null,1));")
  Copy-Item (Join-Path $Root 'apps\desktop\dist') (Join-Path $Out 'resources\ui') -Recurse -Force

  Step "Python $pyVersion embebido"
  $pyTar = Join-Path $Cache "cpython-$pyVersion-win64.tar.gz"
  Fetch $pyUrl $pyTar $pySha256
  $engineDir = Join-Path $Out 'resources\engine'
  New-Item -ItemType Directory -Force $engineDir | Out-Null
  Invoke-Native 'La extracción del Python embebido' 'tar' @('-xzf', $pyTar, '-C', $engineDir)
  $pyRoot = Join-Path $engineDir 'python'
  foreach ($d in 'Lib\test', 'Lib\idlelib', 'Lib\tkinter', 'tcl', 'include') {
    Remove-Item (Join-Path $pyRoot $d) -Recurse -Force -ErrorAction SilentlyContinue
  }

  Step 'Dependencias del motor (wheels win_amd64)'
  $pyCmd = Get-Command python -ErrorAction SilentlyContinue
  $pyArgs = @('-m', 'pip')
  if (-not $pyCmd) { $pyCmd = Get-Command py; $pyArgs = @('-3', '-m', 'pip') }
  $site = Join-Path $pyRoot 'Lib\site-packages'
  $wheelsCommon = @('install', '--quiet', '--no-compile', '--target', $site, '--platform', 'win_amd64',
    '--python-version', '3.12', '--implementation', 'cp', '--only-binary=:all:', '--upgrade')
  Invoke-Native 'pip (requirements del motor)' $pyCmd.Source ($pyArgs + $wheelsCommon + @('-r', (Join-Path $Root 'engine\requirements.txt'), 'onnxruntime-directml==1.24.4'))
  Invoke-Native 'pip (rapidocr)' $pyCmd.Source ($pyArgs + $wheelsCommon + @('--no-deps', 'rapidocr==3.10.0'))
  # Recortes seguros: utilidades de desarrollo de onnxruntime (sympy), pip y el códec de vídeo de OpenCV no se usan.
  foreach ($p in "$site\sympy*", "$site\mpmath*", "$site\bin", "$site\pip", "$site\pip-*.dist-info", "$site\cv2\opencv_videoio_ffmpeg*.dll") {
    Remove-Item $p -Recurse -Force -ErrorAction SilentlyContinue
  }
  Get-ChildItem $site -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force

  Step 'Motor STARBLITZ'
  $engineApp = Join-Path $engineDir 'app'
  New-Item -ItemType Directory -Force $engineApp | Out-Null
  Copy-Item (Join-Path $Root 'engine\starblitz_engine') $engineApp -Recurse -Force
  Get-ChildItem $engineApp -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force
  Get-ChildItem $engineApp -Recurse -File -Filter '*.pyc' -ErrorAction SilentlyContinue | Remove-Item -Force

  Step "llama.cpp $llamaTag (servidor de modelos de lenguaje con Vulkan)"
  $llamaZip = Join-Path $Cache "llama-$llamaTag-win-vulkan-x64.zip"
  Fetch $llamaUrl $llamaZip $llamaSha256
  $llamaOut = Join-Path $Out 'resources\llama'
  New-Item -ItemType Directory -Force $llamaOut | Out-Null
  Expand-Archive -Force $llamaZip $llamaOut
  # Solo lo necesario para servir modelos: fuera las herramientas de línea de comandos y el backend RPC.
  Get-ChildItem $llamaOut -File | Where-Object {
    ($_.Name -like 'llama-*.exe' -and $_.Name -ne 'llama-server.exe') -or
    ($_.Name -eq 'llama.exe') -or
    ($_.Name -like 'ggml-rpc*') -or
    ($_.Name -like 'llama-*-impl.dll' -and $_.Name -ne 'llama-server-impl.dll')
  } | Remove-Item -Force
  if (-not (Test-Path (Join-Path $llamaOut 'llama-server.exe'))) { throw 'Falta llama-server.exe en el paquete de llama.cpp.' }

  Step 'Icono y datos de versión del ejecutable'
  $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  & node -e "require.resolve('resedit')" 2>$null | Out-Null
  $reseditOk = ($LASTEXITCODE -eq 0)
  $ErrorActionPreference = $prev
  if (-not $reseditOk) {
    $toolsDir = Join-Path $Cache 'tools'
    New-Item -ItemType Directory -Force $toolsDir | Out-Null
    $npm = (Get-Command npm.cmd -ErrorAction SilentlyContinue)
    if (-not $npm) { $npm = Get-Command npm }
    Invoke-Native 'La instalación de resedit' $npm.Source @('install', '--prefix', $toolsDir, '--silent', '--no-audit', '--no-fund', 'resedit@2.0.3', 'pe-library@1.0.1')
    $env:SB_TOOLS = Join-Path $toolsDir 'node_modules'
  }
  Invoke-Native 'El icono y la versión del ejecutable' 'node' @((Join-Path $PSScriptRoot 'set-exe-icon.mjs'), (Join-Path $Out 'STARBLITZ.exe'), (Join-Path $Root 'brand\starblitz.ico'), $appVersion)

  Copy-Item (Join-Path $Root 'LICENSE') (Join-Path $Out 'LICENSE.txt') -Force -ErrorAction SilentlyContinue
  Copy-Item (Join-Path $Root 'docs\LICENCIAS-TERCEROS.md') (Join-Path $Out 'LICENCIAS-TERCEROS.md') -Force -ErrorAction SilentlyContinue
  if ($Portable) {
    Set-Content -Path (Join-Path $Out 'portable.txt') -Value 'Modo portatil: los datos se guardan en la carpeta data junto al ejecutable.' -Encoding ASCII
  }

  if ($Zip) {
    Step 'Comprimiendo'
    $zipPath = Join-Path (Split-Path $Out -Parent) ((Split-Path $Out -Leaf) + '.zip')
    if (Test-Path $zipPath) { Remove-Item $zipPath -Force }
    Compress-Archive -Path $Out -DestinationPath $zipPath
    Say ("  ZIP: {0} ({1:N1} MB)" -f $zipPath, ((Get-Item $zipPath).Length / 1MB))
  }

  $totalMb = [math]::Round((Get-ChildItem $Out -Recurse -File | Measure-Object Length -Sum).Sum / 1MB, 1)
  Say ("Tamaño total: {0} MB" -f $totalMb)
  Say ("Listo: {0}" -f (Join-Path $Out 'STARBLITZ.exe')) Green
  exit 0
} catch {
  Say "`nERROR: $($_.Exception.Message)" Red
  Say 'Causas habituales: sin conexión o con proxy/VPN/antivirus que bloquea las descargas, espacio insuficiente o Node.js anterior a la 20.' Yellow
  exit 1
}
