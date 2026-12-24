//! Arranque y supervisión del motor Python (equivalente a `electron/engine.ts`).
//!
//! El token de sesión va por variable de entorno (no aparece en la lista de procesos) y el motor anuncia su puerto con la línea
//! `STARBLITZ_READY`. Escucha solo en 127.0.0.1 y en un puerto libre: nada de la app es accesible desde la red.

use std::fs::{self, File, OpenOptions};
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::mpsc;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use crate::storage_server::Channel;

const READY: &str = "STARBLITZ_READY ";
pub const START_TIMEOUT: Duration = Duration::from_secs(90);

#[derive(Clone, Debug, Serialize, PartialEq)]
pub struct EngineInfo {
    pub url: String,
    pub port: u16,
    pub token: String,
    pub version: String,
}

/// Qué ejecutar: el Python embebido (instalado) o el del repositorio (desarrollo).
#[derive(Clone, Debug)]
pub struct Launch {
    pub python: PathBuf,
    pub cwd: PathBuf,
    pub ui_dir: PathBuf,
    pub llama_dir: Option<PathBuf>,
    pub data_dir: PathBuf,
}

impl Launch {
    pub fn packaged(resources: &Path, data_dir: PathBuf) -> Self {
        let engine = resources.join("engine");
        let python = if cfg!(windows) { engine.join("python/python.exe") } else { engine.join("python/bin/python3") };
        Self { python, cwd: engine.join("app"), ui_dir: resources.join("ui"), llama_dir: Some(resources.join("llama")), data_dir }
    }

    pub fn development(repo: &Path, data_dir: PathBuf) -> Self {
        let venv = repo.join(if cfg!(windows) { ".venv/Scripts/python.exe" } else { ".venv/bin/python" });
        let python = std::env::var_os("STARBLITZ_PYTHON").map(PathBuf::from)
            .unwrap_or_else(|| if venv.exists() { venv } else { "python".into() });
        let llama = std::env::var_os("STARBLITZ_LLAMA_DIR").map(PathBuf::from).unwrap_or_else(|| repo.join("tools/llama"));
        Self { python, cwd: repo.join("engine"), ui_dir: repo.join("apps/desktop/dist"), llama_dir: Some(llama), data_dir }
    }
}

#[derive(Deserialize)]
struct ReadyLine {
    port: u16,
    version: String,
}

fn parse_ready(line: &str) -> Option<ReadyLine> {
    serde_json::from_str(line.split_once(READY)?.1.trim()).ok()
}

pub fn new_token() -> Result<String, String> {
    let mut bytes = [0u8; 32];
    getrandom::fill(&mut bytes).map_err(|e| format!("No se pudo crear el token de sesión ({e})."))?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}

struct Running {
    child: Child,
    info: Option<EngineInfo>,
}

/// Un motor en marcha como mucho. `on_exit` avisa solo si se cierra sin que lo pidiera la app.
#[derive(Clone)]
pub struct Engine {
    launch: Launch,
    storage: Option<Channel>,
    running: Arc<Mutex<Option<Running>>>,
}

impl Engine {
    pub fn new(launch: Launch, storage: Option<Channel>) -> Self {
        Self { launch, storage, running: Arc::new(Mutex::new(None)) }
    }

    pub fn info(&self) -> Option<EngineInfo> {
        self.running.lock().unwrap().as_ref().and_then(|r| r.info.clone())
    }

    /// Arranca el motor y espera a que esté listo.
    pub fn start(&self, timeout: Duration, on_exit: impl Fn(Option<i32>) + Send + 'static) -> Result<EngineInfo, String> {
        let l = &self.launch;
        let token = new_token()?;
        fs::create_dir_all(l.data_dir.join("logs")).map_err(|e| format!("No se pudo crear la carpeta de datos ({e})."))?;
        let log = OpenOptions::new().create(true).append(true).open(l.data_dir.join("logs/engine-console.log"))
            .map_err(|e| format!("No se pudo abrir el registro del motor ({e})."))?;

        let mut cmd = Command::new(&l.python);
        cmd.args(["-m", "starblitz_engine", "--port", "0", "--data-dir"]).arg(&l.data_dir).arg("--ui-dir").arg(&l.ui_dir);
        if let Some(dir) = l.llama_dir.as_ref().filter(|d| d.is_dir()) {
            cmd.arg("--llama-dir").arg(dir);
        }
        cmd.current_dir(&l.cwd).env("STARBLITZ_TOKEN", &token).env("PYTHONUTF8", "1").env("PYTHONDONTWRITEBYTECODE", "1")
            .env("PYTHONNOUSERSITE", "1").env("PYTHONPATH", &l.cwd)
            .stdin(Stdio::null()).stdout(Stdio::piped())
            .stderr(log.try_clone().map(Stdio::from).unwrap_or_else(|_| Stdio::null()));
        if let Some(c) = &self.storage {
            cmd.env("STARBLITZ_STORAGE", format!("{}:{}", c.port, c.token)); // la base de datos la lleva la aplicación
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        }
        let mut child = cmd.spawn().map_err(|e| format!("No se pudo iniciar el motor ({e})."))?;
        let stdout = child.stdout.take().ok_or("El motor no tiene salida.")?;
        let pid = child.id();
        *self.running.lock().unwrap() = Some(Running { child, info: None });

        let (ready, wait) = mpsc::channel();
        std::thread::spawn(move || forward_output(stdout, log, ready));
        let deadline = Instant::now() + timeout;
        let line = match wait.recv_timeout(deadline.saturating_duration_since(Instant::now())) {
            Ok(line) => line,
            Err(mpsc::RecvTimeoutError::Timeout) => {
                self.stop();
                return Err("El motor no respondió a tiempo. Revisa el registro en la carpeta de datos.".into());
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                let code = self.running.lock().unwrap().take().and_then(|mut r| r.child.wait().ok()).and_then(|s| s.code());
                return Err(format!("El motor se cerró al arrancar (código {}). Revisa engine-console.log.",
                    code.map_or("desconocido".into(), |c| c.to_string())));
            }
        };
        let info = EngineInfo { url: format!("http://127.0.0.1:{}", line.port), port: line.port, token, version: line.version };
        if let Some(r) = self.running.lock().unwrap().as_mut() {
            r.info = Some(info.clone());
        }
        let running = self.running.clone();
        std::thread::spawn(move || watch(running, pid, on_exit));
        Ok(info)
    }

    /// Cierra el motor y sus subprocesos (el servidor de modelos incluido).
    pub fn stop(&self) {
        let Some(mut r) = self.running.lock().unwrap().take() else { return };
        terminate(&mut r.child);
        let deadline = Instant::now() + Duration::from_secs(5);
        while Instant::now() < deadline {
            if matches!(r.child.try_wait(), Ok(Some(_)) | Err(_)) {
                return;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        let _ = r.child.kill();
        let _ = r.child.wait();
    }
}

/// Copia la salida del motor al registro y avisa cuando anuncia su puerto. Al cerrarse la salida, el canal se desconecta.
fn forward_output(stdout: impl std::io::Read, mut log: File, ready: mpsc::Sender<ReadyLine>) {
    let mut ready = Some(ready);
    for line in BufReader::new(stdout).split(b'\n').map_while(Result::ok) {
        let line = String::from_utf8_lossy(&line);
        let _ = writeln!(log, "{}", line.trim_end());
        if let Some(found) = parse_ready(&line) {
            if let Some(tx) = ready.take() {
                let _ = tx.send(found);
            }
        }
    }
}

fn watch(running: Arc<Mutex<Option<Running>>>, pid: u32, on_exit: impl Fn(Option<i32>)) {
    loop {
        std::thread::sleep(Duration::from_millis(300));
        let mut guard = running.lock().unwrap();
        let Some(r) = guard.as_mut().filter(|r| r.child.id() == pid) else { return }; // lo cerró la app
        if let Ok(Some(status)) = r.child.try_wait() {
            *guard = None;
            drop(guard);
            on_exit(status.code());
            return;
        }
    }
}

#[cfg(windows)]
fn terminate(child: &mut Child) {
    use std::os::windows::process::CommandExt;
    let _ = Command::new("taskkill").args(["/pid", &child.id().to_string(), "/T", "/F"]).creation_flags(0x0800_0000).status();
}

#[cfg(not(windows))]
fn terminate(child: &mut Child) {
    let _ = Command::new("kill").args(["-TERM", &child.id().to_string()]).status();
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;
    use std::sync::atomic::{AtomicUsize, Ordering};

    /// Motor simulado: un script que ocupa el lugar de Python.
    fn fake(script: &str) -> (tempfile::TempDir, Engine) {
        let dir = tempfile::tempdir().unwrap();
        let python = dir.path().join("python");
        fs::write(&python, format!("#!/bin/sh\n{script}\n")).unwrap();
        fs::set_permissions(&python, fs::Permissions::from_mode(0o755)).unwrap();
        let launch = Launch { python, cwd: dir.path().into(), ui_dir: dir.path().into(), llama_dir: None, data_dir: dir.path().join("datos con espacios") };
        (dir, Engine::new(launch, None))
    }

    #[test]
    fn announces_port_and_passes_the_token_only_by_environment() {
        let (dir, engine) = fake("echo \"$STARBLITZ_TOKEN|$*\" > visto; echo ruido; echo 'STARBLITZ_READY {\"port\": 4321, \"version\": \"9.9\"}'; exec sleep 30");
        let info = engine.start(Duration::from_secs(5), |_| {}).unwrap();
        assert_eq!((info.url.as_str(), info.version.as_str()), ("http://127.0.0.1:4321", "9.9"));
        let seen = fs::read_to_string(dir.path().join("visto")).unwrap();
        let (token, args) = seen.split_once('|').unwrap();
        assert!(token == info.token && token.len() == 64 && !args.contains(token));
        assert_eq!(engine.info(), Some(info));
        engine.stop();
        assert_eq!(engine.info(), None);
    }

    #[test]
    fn closing_at_startup_reports_the_code() {
        let (_d, engine) = fake("exit 3");
        assert!(engine.start(Duration::from_secs(5), |_| {}).unwrap_err().contains("código 3"));
        assert_eq!(engine.info(), None);
    }

    #[test]
    fn a_silent_engine_is_stopped_at_the_deadline() {
        let (_d, engine) = fake("exec sleep 30");
        assert!(engine.start(Duration::from_millis(300), |_| {}).unwrap_err().contains("a tiempo"));
        assert!(engine.running.lock().unwrap().is_none());
    }

    #[test]
    fn only_unexpected_exits_are_reported() {
        let ready = "echo 'STARBLITZ_READY {\"port\": 1, \"version\": \"1\"}';";
        for (script, stop, expected) in [("sleep 0.2; exit 7", false, 1), ("exec sleep 30", true, 0)] {
            let (_d, engine) = fake(&format!("{ready} {script}"));
            let calls = Arc::new(AtomicUsize::new(0));
            let seen = calls.clone();
            engine.start(Duration::from_secs(5), move |_| { seen.fetch_add(1, Ordering::SeqCst); }).unwrap();
            if stop { engine.stop(); }
            std::thread::sleep(Duration::from_millis(900));
            assert_eq!(calls.load(Ordering::SeqCst), expected);
        }
    }

    #[test]
    fn missing_python_is_an_error() {
        let (_d, mut engine) = fake("");
        engine.launch.python = "/no/existe".into();
        assert!(engine.start(Duration::from_secs(1), |_| {}).unwrap_err().contains("No se pudo iniciar"));
    }
}
