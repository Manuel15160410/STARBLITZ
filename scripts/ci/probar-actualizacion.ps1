<#
  Prueba REAL del actualizador en Windows, de principio a fin y con versiones de usar y tirar:
    1) la 0.0.3 instalada encuentra, descarga, comprueba e instala la 0.0.4;
    2) la 0.0.5 no arranca: el instalador recupera la 0.0.4 y la app no vuelve a ofrecerla.
  GitHub es un servidor local y la clave de firma se crea para la prueba.

  -Base: carpeta de una instalación de STARBLITZ (de ahí salen el motor, la interfaz y llama.cpp).
#>
param([Parameter(Mandatory)][string]$Base, [string]$Out = 'informe-actualizacion')
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path "$PSScriptRoot\..\..").Path
$work = Join-Path $env:RUNNER_TEMP 'act'; $site = Join-Path $work 'sitio'; $install = Join-Path $work 'STARBLITZ'
$env:STARBLITZ_DATA_DIR = Join-Path $work 'datos ñ'
$db = Join-Path $env:STARBLITZ_DATA_DIR 'starblitz.db'
New-Item -ItemType Directory -Force $site, $Out | Out-Null
$port = 8377
$script:fail = $false
function Check($name, [bool]$ok, $detail = '') {
  if (-not $ok) { $script:fail = $true }
  $line = "{0,-5} {1} {2}" -f $(if ($ok) { 'PASS' } else { 'FAIL' }), $name, $detail
  Write-Host $line; Add-Content (Join-Path $Out 'actualizacion.txt') $line
}
function Run { & $args[0] $args[1..99]; if ($LASTEXITCODE) { throw "Falló: $args" } }
function Until($seconds, [scriptblock]$ready) {
  $end = (Get-Date).AddSeconds($seconds)
  while ((Get-Date) -lt $end) { if (& $ready) { return $true }; Start-Sleep 1 }
  return $false
}
function App { @(Get-Process STARBLITZ -ErrorAction SilentlyContinue | Where-Object Path -like "$install*") }
function InstalledVersion { try { (Get-Item "$install\STARBLITZ.exe").VersionInfo.ProductVersion } catch { '' } }
function Py($code) { & "$Base\resources\engine\python\python.exe" -X utf8 -c "import sqlite3,json,sys; d=sqlite3.connect(r'$db',timeout=20)`n$code" }
function Settings { Py "r=d.execute(`"select data from settings where key='updater'`").fetchone(); print(r[0] if r else '{}')" | ConvertFrom-Json }
function OpenApp { Start-Process "$install\STARBLITZ.exe"; if (-not (Until 120 { (App).MainWindowTitle -contains 'STARBLITZ' })) { throw 'La app no abrió su ventana.' }; Start-Sleep 5 }
function CloseApp { App | ForEach-Object { [void]$_.CloseMainWindow() }; if (-not (Until 30 { (App).Count -eq 0 })) { App | Stop-Process -Force }; Start-Sleep 2 }

# -- clave, ejecutables e instaladores ----------------------------------------------------------------------------------
Push-Location $repo
$cli = 'node_modules\@tauri-apps\cli\tauri.js'
Run node $cli signer generate --ci -p '' -f -w "$work\clave" | Out-Null
$env:TAURI_SIGNING_PRIVATE_KEY = Get-Content "$work\clave" -Raw; $env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD = ''
$env:STARBLITZ_UPDATER_PUBKEY = (Get-Content "$work\clave.pub" -Raw).Trim(); $env:STARBLITZ_UPDATER_RELEASES = "http://127.0.0.1:$port/releases"
foreach ($v in '0.0.3', '0.0.4', '0.0.5') {
  $env:TAURI_CONFIG = "{`"version`":`"$v`"}"
  Push-Location apps\desktop\src-tauri; Run cargo build --release --locked --quiet; Pop-Location
  $src = "$work\src-$v"
  Copy-Item $Base $src -Recurse; Get-ChildItem $src -File | Remove-Item -Force
  Copy-Item apps\desktop\src-tauri\target\release\starblitz-desktop.exe "$src\STARBLITZ.exe"
  if ($v -eq '0.0.5') { Remove-Item "$src\resources\engine\app\starblitz_engine\__main__.py" }  # la versión que no arranca
  $env:VERSION = $v; $env:RAPIDO = '1'; $env:SRC = $src -replace '\\', '/'; $env:OUTFILE = "$site/STARBLITZ-Setup-$v.exe" -replace '\\', '/'
  Run "$env:ProgramFiles\Git\bin\bash.exe" scripts/build-installer.sh
  Remove-Item $src -Recurse -Force
}
Pop-Location
function Publish($v) {
  Set-Content "$work\notas.md" "Prueba de la versión $v" -Encoding utf8
  Run node "$repo\tools\update-manifest.mjs" $v "$site\STARBLITZ-Setup-$v.exe" "http://127.0.0.1:$port/STARBLITZ-Setup-$v.exe" "$work\notas.md" $site
  $assets = 'latest.json', 'latest.json.sig' | ForEach-Object { @{ name = $_; browser_download_url = "http://127.0.0.1:$port/$_" } }
  # Con -InputObject la lista se queda como está; con -AsArray saldría dentro de otra.
  ConvertTo-Json -Depth 5 -InputObject @(@{ tag_name = "v$v"; draft = $false; assets = $assets }) | Set-Content "$site\releases" -Encoding utf8NoBOM
  Run node -e "const r=JSON.parse(require('fs').readFileSync(process.argv[1],'utf8')); if (r[0].tag_name !== process.argv[2] || r[0].assets.length !== 2) throw new Error('lista de versiones mal formada')" "$site\releases" "v$v"
}
$server = Start-Process python -ArgumentList '-m', 'http.server', $port, '--bind', '127.0.0.1', '-d', "`"$site`"" -PassThru -WindowStyle Hidden
try {
  # -- 0.0.3 instalada, con datos y actualizaciones automáticas -------------------------------------------------------
  Start-Process "$site\STARBLITZ-Setup-0.0.3.exe" -ArgumentList '/S', "/D=$install" -Wait
  OpenApp; CloseApp
  Check 'instalada la 0.0.3' ((InstalledVersion) -like '0.0.3*') (InstalledVersion)
  Py "d.execute(`"insert into projects values ('p-prueba','Mi obra','',1,'{}')`"); d.execute(`"insert or replace into settings values ('updater',?)`",(json.dumps({'autoCheck':True,'autoInstall':True}),)); d.commit()"

  foreach ($case in @(@{ v = '0.0.4'; final = '0.0.4'; ok = $true }, @{ v = '0.0.5'; final = '0.0.4'; ok = $false })) {
    $v = $case.v
    Publish $v
    Py "s=json.loads(d.execute(`"select data from settings where key='updater'`").fetchone()[0]); s['lastCheck']=None; d.execute(`"update settings set data=? where key='updater'`",(json.dumps(s),)); d.commit()"
    OpenApp
    $ready = Until 180 { (Settings).pending.version -eq $v }
    Check "la app encuentra, descarga y comprueba la $v" $ready
    if (-not $ready) { throw (Settings | ConvertTo-Json -Depth 5) }
    CloseApp
    $before = (Get-Date)
    Start-Process "$install\STARBLITZ.exe"   # al abrir, instala lo pendiente
    if ($case.ok) {
      Check "se instala la $v" (Until 240 { (InstalledVersion) -like "$v*" }) (InstalledVersion)
    } else {
      Check "la $v no arranca y se deshace" (Until 300 { (Settings).failed -eq $v }) ("en {0:N0} s" -f ((Get-Date) - $before).TotalSeconds)
    }
    Check 'la app queda abierta y funcionando' (Until 120 { (App).MainWindowTitle -contains 'STARBLITZ' })
    Check 'no quedan restos de la otra versión' (Until 90 { -not (Test-Path "$install\previa") -and -not (Test-Path "$install\arranque-*") -and -not (Test-Path "$install\actualizacion-fallida.txt") })
    Check "queda instalada la $($case.final)" ((InstalledVersion) -like "$($case.final)*") (InstalledVersion)
    $shown = { (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\STARBLITZ').DisplayVersion }
    Check 'Windows muestra esa misma versión' (Until 60 { (& $shown) -eq $case.final }) (& $shown)
    CloseApp
    Check 'los proyectos siguen ahí' ((Py "print(d.execute(`"select name from projects where id='p-prueba'`").fetchone()[0])") -eq 'Mi obra')
  }
  Check 'la versión fallida no se vuelve a ofrecer' (-not (Settings).pending)
  Write-Host ((Settings).history | ConvertTo-Json)
} finally {
  App | Stop-Process -Force -ErrorAction SilentlyContinue
  Stop-Process $server -Force -ErrorAction SilentlyContinue
  Copy-Item "$env:STARBLITZ_DATA_DIR\logs" $Out -Recurse -Force -ErrorAction SilentlyContinue
}
if ($script:fail) { exit 1 }
