//! Capa de escritorio de STARBLITZ con Tauri: ventana, motor local, archivos y permisos.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod channel;
mod downloads;
mod engine;
mod files;
mod jobs;
mod model_server;
mod storage;
mod updates;

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;

use serde_json::json;
use tauri::ipc::{InvokeBody, Request};
use tauri::webview::NewWindowResponse;
use tauri::{AppHandle, Manager, RunEvent, State, Theme, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent};
use tauri_plugin_updater::UpdaterExt;
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
use url::Url;

use engine::{Engine, EngineInfo, Launch, START_TIMEOUT};
use channel::Core;
use files::SavePlan;
use model_server::ModelServer;
use storage::Storage;
use updates::Updates;

const BACKGROUND: tauri::window::Color = tauri::window::Color(6, 8, 24, 255);
const FLUSH_LIMIT: Duration = Duration::from_secs(5);

struct Shell {
    engine: Engine,
    model_server: ModelServer,
    data_dir: PathBuf,
    /// Sin clave pública, en modo portátil o en desarrollo no hay actualizador.
    updates: OnceLock<Arc<Updates>>,
    save: Mutex<Option<SavePlan>>,
    closing: AtomicBool,
    flushed: AtomicBool,
}

// -- órdenes que puede invocar la interfaz -----------------------------------------------------------------------------

#[tauri::command]
fn engine_info(shell: State<Shell>) -> Option<EngineInfo> {
    confirm_start(); // la interfaz ya funciona y tiene motor
    shell.engine.info()
}

#[tauri::command]
fn app_info(app: AppHandle, shell: State<Shell>) -> serde_json::Value {
    json!({ "version": app.package_info().version.to_string(), "dataDir": shell.data_dir, "platform": platform() })
}

#[tauri::command]
fn open_external(url: String) {
    if let Some(url) = files::allowed_external(&url) {
        let _ = open::that_detached(url.as_str());
    }
}

#[tauri::command]
fn open_data_dir(shell: State<Shell>, logs: bool) {
    let _ = open::that_detached(if logs { shell.data_dir.join("logs") } else { shell.data_dir.clone() });
}

/// Pregunta dónde guardar. `false` si la persona cancela.
#[tauri::command]
async fn save_pick(app: AppHandle, window: WebviewWindow, names: Vec<String>, kind: String) -> Result<bool, String> {
    let dialog = app.dialog().file().set_parent(&window);
    let dialog = match app.path().document_dir() {
        Ok(dir) => dialog.set_directory(dir),
        Err(_) => dialog,
    };
    let plan = if let [name] = names.as_slice() {
        let name = files::file_name(name).ok_or("Nombre de archivo no válido.")?;
        let ext = Path::new(&name).extension().unwrap_or_default().to_string_lossy().to_lowercase();
        let label = if kind.is_empty() { ext.to_uppercase() } else { kind };
        dialog.set_title("Guardar exportación").set_file_name(&name).add_filter(label, &[&ext]).blocking_save_file()
            .and_then(|p| p.into_path().ok()).map(SavePlan::single)
    } else {
        dialog.set_title("Elige la carpeta donde guardar las imágenes").blocking_pick_folder()
            .and_then(|p| p.into_path().ok()).map(|dir| SavePlan::folder(&dir, &names))
    };
    let chosen = plan.is_some();
    *app.state::<Shell>().save.lock().unwrap() = plan;
    Ok(chosen)
}

#[tauri::command]
fn save_write(shell: State<Shell>, request: Request) -> Result<(), String> {
    let index = request.headers().get("x-index").and_then(|v| v.to_str().ok()).and_then(|v| v.parse().ok()).ok_or("Falta el número de archivo.")?;
    let parsed;
    let data: &[u8] = match request.body() {
        InvokeBody::Raw(bytes) => bytes,
        InvokeBody::Json(value) => {
            parsed = serde_json::from_value::<Vec<u8>>(value.clone()).map_err(|_| "Contenido no válido.")?;
            &parsed
        }
    };
    shell.save.lock().unwrap().as_mut().ok_or("No hay ningún guardado en curso.")?.write(index, data)
}

#[tauri::command]
fn save_done(shell: State<Shell>) -> Vec<PathBuf> {
    let saved = shell.save.lock().unwrap().take().map(SavePlan::finish).unwrap_or_default();
    if let Some(dir) = saved.first().and_then(|p| p.parent()) {
        let _ = open::that_detached(dir);
    }
    saved
}

#[tauri::command]
fn updater(shell: State<Shell>, request: updates::Request) -> Result<serde_json::Value, String> {
    shell.updates.get().ok_or("El actualizador no está disponible.")?.handle(request)
}

#[tauri::command]
fn app_flushed(window: WebviewWindow) {
    finish_close(&window);
}

// -- ventanas ------------------------------------------------------------------------------------------------------------

fn finish_close(window: &WebviewWindow) {
    if !window.state::<Shell>().flushed.swap(true, Ordering::SeqCst) {
        let _ = window.close();
    }
}

/// Al cerrar se espera a que la interfaz guarde las ediciones pendientes (5 s como mucho).
fn on_main_event(window: &WebviewWindow, event: &WindowEvent) {
    let WindowEvent::CloseRequested { api, .. } = event else { return };
    let shell = window.state::<Shell>();
    if shell.flushed.load(Ordering::SeqCst) {
        return;
    }
    api.prevent_close();
    if shell.closing.swap(true, Ordering::SeqCst) {
        return;
    }
    let _ = window.eval("window.__starblitzFlush?.()");
    let window = window.clone();
    std::thread::spawn(move || {
        std::thread::sleep(FLUSH_LIMIT);
        finish_close(&window);
    });
}

fn open_main_window(app: &AppHandle, info: &EngineInfo) -> tauri::Result<()> {
    let url: Url = ui_url(info);
    if let Some(window) = app.get_webview_window("main") {
        return window.navigate(url); // el motor se reinició en otro puerto
    }
    let handle = app.clone();
    let script = include_str!("bridge.js").replace("__PLATFORM__", &json!(platform()).to_string())
        .replace("__UPDATER__", &app.state::<Shell>().updates.get().is_some().to_string());
    let window = WebviewWindowBuilder::new(app, "main", WebviewUrl::External(url))
        .title("STARBLITZ").inner_size(1440.0, 900.0).min_inner_size(1100.0, 680.0)
        .background_color(BACKGROUND).theme(Some(Theme::Dark)).disable_drag_drop_handler()
        .initialization_script(script)
        .on_navigation(move |target| handle.state::<Shell>().engine.info().is_some_and(|i| target.origin() == ui_url(&i).origin()))
        .on_new_window(|target, _| {
            open_external(target.to_string());
            NewWindowResponse::Deny
        })
        .build()?;
    let events = window.clone();
    window.on_window_event(move |e| on_main_event(&events, e));
    if let Some(splash) = app.get_webview_window("splash") {
        splash.close()?;
    }
    Ok(())
}

fn ui_url(info: &EngineInfo) -> Url {
    let base = std::env::var("STARBLITZ_DEV_URL").ok().filter(|_| cfg!(debug_assertions)).unwrap_or_else(|| format!("{}/", info.url));
    base.parse().expect("dirección local válida")
}

// -- arranque --------------------------------------------------------------------------------------------------------------

fn platform() -> &'static str {
    match std::env::consts::OS { "windows" => "win32", "macos" => "darwin", other => other }
}

/// Misma carpeta que la versión con Electron: los proyectos existentes aparecen sin mover nada.
fn data_dir(app: &AppHandle, packaged: bool) -> tauri::Result<PathBuf> {
    if let Some(dir) = std::env::current_exe().ok().filter(|_| packaged).and_then(|e| e.parent().map(Path::to_owned)) {
        if dir.join("portable.txt").exists() {
            return Ok(dir.join("data"));
        }
    }
    match std::env::var_os("STARBLITZ_DATA_DIR") {
        Some(dir) => Ok(dir.into()),
        None => Ok(app.path().config_dir()?.join("STARBLITZ")),
    }
}

/// Motor, interfaz y servidor de modelos: en `resources`, junto al ejecutable (Windows y modo portátil).
fn resources_dir(app: &AppHandle) -> tauri::Result<PathBuf> {
    let beside = std::env::current_exe().ok().and_then(|e| Some(e.parent()?.join("resources")));
    match beside.filter(|d| d.join("engine").is_dir()) {
        Some(dir) => Ok(dir),
        None => app.path().resource_dir(),
    }
}

fn start_engine(app: &AppHandle) -> Result<(), String> {
    let handle = app.clone();
    let info = app.state::<Shell>().engine.start(START_TIMEOUT, move |code| engine_died(&handle, code))?;
    let handle = app.clone();
    app.run_on_main_thread(move || {
        if let Err(e) = open_main_window(&handle, &info) {
            fatal(&handle, &format!("No se pudo abrir la ventana ({e})."));
        }
    }).map_err(|e| e.to_string())
}

fn engine_died(app: &AppHandle, code: Option<i32>) {
    let mut detail = format!("Código de salida: {}.", code.map_or("desconocido".into(), |c| c.to_string()));
    loop {
        let restart = app.dialog()
            .message(format!("El motor local se ha detenido inesperadamente.\n\n{detail}\n\nTus proyectos están guardados. ¿Quieres reiniciarlo?"))
            .title("STARBLITZ").kind(MessageDialogKind::Error)
            .buttons(MessageDialogButtons::OkCancelCustom("Reiniciar motor".into(), "Cerrar STARBLITZ".into())).blocking_show();
        if !restart {
            app.exit(1);
            return;
        }
        match start_engine(app) {
            Ok(()) => return,
            Err(e) => detail = format!("No se pudo reiniciar: {e}"),
        }
    }
}

fn fatal(app: &AppHandle, message: &str) {
    if beside(PREVIOUS).is_dir() { // recién actualizada: el instalador está esperando para poner la versión anterior
        let _ = std::fs::write(beside("arranque-fallido"), message);
        app.exit(1);
        return;
    }
    let handle = app.clone();
    app.dialog().message(message).title("STARBLITZ no pudo iniciarse").kind(MessageDialogKind::Error).show(move |_| handle.exit(1));
}

// -- actualización con marcha atrás (la otra mitad está en scripts/nsis/installer.nsi) ---------------------------------------

/// Donde el instalador guarda la versión anterior mientras comprueba que la nueva arranca.
const PREVIOUS: &str = "previa";

fn beside(name: &str) -> PathBuf {
    std::env::current_exe().ok().and_then(|e| Some(e.parent()?.join(name))).unwrap_or_else(|| name.into())
}

/// Dice al instalador que la versión nueva funciona: ya puede borrar la anterior.
fn confirm_start() {
    if beside(PREVIOUS).is_dir() {
        let _ = std::fs::write(beside("arranque-correcto"), "");
    }
}

/// La versión que el instalador tuvo que deshacer, si acaba de ocurrir.
fn undone_version() -> Option<String> {
    let note = beside("actualizacion-fallida.txt");
    let version = std::fs::read_to_string(&note).ok()?;
    let _ = std::fs::remove_file(note);
    Some(version.trim().to_owned())
}

fn start_updater(app: &AppHandle, core: &Arc<Core>, data_dir: &Path, undone: Option<String>) {
    let window = app.clone();
    let notify = move |state: serde_json::Value| {
        if let Some(w) = window.get_webview_window("main") {
            let _ = w.eval(format!("window.__starblitzUpdater?.({state})"));
        }
    };
    let (handle, jobs) = (app.clone(), core.clone());
    let package = move |manifest: &serde_json::Value, bytes: Vec<u8>, install: bool| {
        if install && jobs.jobs.busy() {
            return Err("Hay un trabajo en marcha. Espera a que termine o cancélalo antes de actualizar.".into());
        }
        let closing = handle.clone();
        let update = handle.updater_builder().pubkey(updates::public_key()).target("windows-x86_64").version_comparator(|_, _| true)
            .on_before_exit(move || {
                let shell = closing.state::<Shell>();
                shell.engine.stop();
                shell.model_server.stop();
            })
            .build().and_then(|u| u.restore_update(manifest.clone())).map_err(|e| e.to_string())?.ok_or("La actualización ya no es válida.")?;
        update.verify(&bytes).map_err(|e| e.to_string())?;
        if install && cfg!(windows) { update.install(bytes).map_err(|e| e.to_string())? }
        Ok(())
    };
    let updates = Arc::new(Updates::new(core.storage.clone(), app.package_info().version.clone(), data_dir, Box::new(notify), Box::new(package)));
    if let Some(version) = undone {
        updates.rolled_back(&version);
    }
    let _ = app.state::<Shell>().updates.set(updates.clone());
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_secs(20));
        updates.check_if_due();
        std::thread::sleep(Duration::from_secs(3600));
    });
}

fn setup(app: &mut tauri::App) -> Result<(), Box<dyn std::error::Error>> {
    let handle = app.handle().clone();
    let resources = resources_dir(&handle)?;
    let packaged = resources.join("engine").is_dir();
    let data_dir = data_dir(&handle, packaged)?;
    let launch = if packaged {
        Launch::packaged(&resources, data_dir.clone())
    } else {
        Launch::development(&Path::new(env!("CARGO_MANIFEST_DIR")).join("../../.."), data_dir.clone())
    };
    let undone = undone_version();
    let model_server = ModelServer::new();
    let core = Storage::open_after(&data_dir.join("starblitz.db"), undone.is_some()).map_err(|e| e.to_string())
        .map(|s| Arc::new(Core::new(s, data_dir.join("models"), model_server.clone())));
    let channel = core.clone().and_then(|c| channel::serve(c, engine::new_token()?).map_err(|e| format!("No se pudo preparar el acceso a tus datos ({e}).")));
    let failure = channel.as_ref().err().cloned();
    app.manage(Shell { engine: Engine::new(launch, channel.ok()), model_server, data_dir: data_dir.clone(), updates: OnceLock::new(), save: Mutex::default(),
                       closing: AtomicBool::default(), flushed: AtomicBool::default() });
    if let (Ok(core), true) = (&core, packaged && !updates::public_key().is_empty() && !beside("portable.txt").exists()) {
        start_updater(&handle, core, &data_dir, undone);
    }
    WebviewWindowBuilder::new(app, "splash", WebviewUrl::default()).title("STARBLITZ").inner_size(440.0, 240.0)
        .decorations(false).resizable(false).center().background_color(BACKGROUND).build()?;
    std::thread::spawn(move || {
        if let Some(updates) = handle.state::<Shell>().updates.get().filter(|u| u.should_install_now()) {
            updates.install(); // si la persona lo permitió; si va bien, no vuelve
        }
        if let Err(e) = failure.map_or_else(|| start_engine(&handle), Err) {
            fatal(&handle, &e);
        }
    });
    Ok(())
}

/// `starblitz-desktop --core <carpeta de datos>`: solo los datos, la cola, las descargas y el servidor de modelos, sin ventana. Escribe
/// `puerto:contraseña` y termina al cerrarse su entrada. Lo usan las pruebas del motor (`engine/tests/conftest.py`).
fn core_only(data_dir: &Path) -> Result<(), String> {
    let model_server = ModelServer::new();
    let storage = Storage::open(&data_dir.join("starblitz.db")).map_err(|e| e.to_string())?;
    let core = Core::new(storage, data_dir.join("models"), model_server.clone());
    let channel = channel::serve(Arc::new(core), engine::new_token()?).map_err(|e| e.to_string())?;
    println!("{}:{}", channel.port, channel.token);
    let _ = std::io::copy(&mut std::io::stdin(), &mut std::io::sink());
    model_server.stop();
    Ok(())
}

fn main() {
    let args: Vec<_> = std::env::args_os().collect();
    if let [_, mode, dir] = args.as_slice() {
        if mode == "--core" {
            if let Err(e) = core_only(Path::new(dir)) {
                eprintln!("{e}");
                std::process::exit(1);
            }
            return;
        }
    }
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.unminimize();
                let _ = window.set_focus();
            }
        }))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_window_state::Builder::default().with_denylist(&["splash"]).build())
        .invoke_handler(tauri::generate_handler![engine_info, app_info, open_external, open_data_dir, save_pick, save_write, save_done, app_flushed, updater])
        .setup(setup)
        .build(tauri::generate_context!())
        .expect("no se pudo iniciar STARBLITZ")
        .run(|app, event| {
            if let RunEvent::Exit = event {
                let shell = app.state::<Shell>();
                shell.engine.stop();
                shell.model_server.stop();
            }
        });
}
