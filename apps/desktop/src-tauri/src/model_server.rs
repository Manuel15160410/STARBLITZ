//! Servidor de modelos de lenguaje (`llama-server`): lo arranca, comprueba que responde, lo descarga de la memoria tras un rato sin uso y lo
//! cierra con la aplicación, aunque el motor Python haya fallado.
//!
//! El motor decide con qué opciones (según el equipo y el modelo) y las manda por niveles: si esta versión de llama.cpp no admite las del
//! primero, se prueba con el siguiente.

use std::fs::{self, File};
use std::io::{Read as _, Write as _};
use std::net::{Ipv4Addr, TcpListener, TcpStream};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

/// Cargar un modelo grande desde un disco lento puede tardar minutos.
const LOAD_LIMIT: Duration = Duration::from_secs(20 * 60);

#[derive(Debug, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum Request {
    Start(Order),
    Status,
    /// `delta` = +1 al empezar una petición al modelo y -1 al terminarla: mientras haya alguna no se descarga.
    Use { delta: i32 },
    Stop,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Order {
    exe: PathBuf,
    model: String,
    /// Opciones por niveles. `{port}` y `{key}` se sustituyen aquí.
    levels: Vec<Vec<String>>,
    log: PathBuf,
    /// Segundos sin uso hasta liberar la memoria; 0 = nunca.
    idle_s: f64,
}

#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
#[serde(rename_all = "lowercase")]
enum State { Stopped, Starting, Ready, Failed }

struct Inner {
    state: State,
    child: Option<Child>,
    /// Cambia con cada arranque o parada: un arranque antiguo que siga esperando sabe que ya no es el suyo.
    turn: u64,
    model: String,
    url: String,
    key: String,
    flags: Vec<String>,
    started: Instant,
    used: Instant,
    busy: i32,
    idle: Duration,
    /// Por qué falló: `exited` (se cerró), `timeout` o `spawn`.
    reason: &'static str,
}

#[derive(Clone)]
pub struct ModelServer(Arc<Mutex<Inner>>);

impl ModelServer {
    pub fn new() -> Self {
        let now = Instant::now();
        let server = Self(Arc::new(Mutex::new(Inner {
            state: State::Stopped, child: None, turn: 0, model: String::new(), url: String::new(), key: String::new(), flags: vec![], started: now, used: now,
            busy: 0, idle: Duration::ZERO, reason: "",
        })));
        let watched = Arc::downgrade(&server.0);
        std::thread::spawn(move || loop {
            std::thread::sleep(Duration::from_secs(1));
            let Some(inner) = watched.upgrade() else { return };
            Self(inner).unload_if_idle();
        });
        server
    }

    pub fn handle(&self, request: Request) -> Result<Value, String> {
        match request {
            Request::Start(order) => { self.start(order)?; Ok(self.status()) }
            Request::Status => Ok(self.status()),
            Request::Use { delta } => {
                let mut s = self.0.lock().unwrap();
                s.busy = (s.busy + delta.signum()).max(0);
                s.used = Instant::now();
                Ok(Value::Null)
            }
            Request::Stop => { self.stop(); Ok(Value::Null) }
        }
    }

    fn status(&self) -> Value {
        let mut s = self.0.lock().unwrap();
        if s.state == State::Ready && s.child.as_mut().is_none_or(|c| !matches!(c.try_wait(), Ok(None))) {
            (s.state, s.reason, s.child) = (State::Failed, "exited", None); // se cerró solo
        }
        let ready = s.state == State::Ready;
        json!({ "state": s.state, "model": s.model, "url": s.url, "key": s.key, "flags": s.flags, "reason": s.reason, "pid": s.child.as_ref().map(Child::id),
                "uptime_s": if ready { s.started.elapsed().as_secs() } else { 0 }, "idle_s": if ready { s.used.elapsed().as_secs() } else { 0 } })
    }

    fn start(&self, order: Order) -> Result<(), String> {
        if order.levels.is_empty() {
            return Err("Faltan las opciones del servidor de modelos.".into());
        }
        self.stop();
        let turn = {
            let mut s = self.0.lock().unwrap();
            s.turn += 1;
            (s.state, s.model, s.reason, s.busy) = (State::Starting, order.model.clone(), "", 0);
            s.idle = Duration::try_from_secs_f64(order.idle_s).unwrap_or_default();
            s.turn
        };
        let me = self.clone();
        std::thread::spawn(move || {
            let mut reason = "spawn";
            for level in &order.levels {
                match me.attempt(&order, level, turn) {
                    Some(Ok(())) | None => return,
                    Some(Err(why)) => reason = why,
                }
                if reason != "exited" {
                    break; // no es un problema de opciones: repetir solo duplicaría la espera
                }
            }
            let mut s = me.0.lock().unwrap();
            if s.turn == turn {
                (s.state, s.reason) = (State::Failed, reason);
            }
        });
        Ok(())
    }

    /// Un intento con un nivel de opciones. `None` si mientras tanto se pidió parar o arrancar otro.
    fn attempt(&self, order: &Order, level: &[String], turn: u64) -> Option<Result<(), &'static str>> {
        let Ok(port) = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).and_then(|l| l.local_addr()).map(|a| a.port()) else { return Some(Err("spawn")) };
        let Ok(key) = crate::engine::new_token() else { return Some(Err("spawn")) };
        let args: Vec<String> = level.iter().map(|a| match a.as_str() { "{port}" => port.to_string(), "{key}" => key.clone(), _ => a.clone() }).collect();
        {
            let mut s = self.0.lock().unwrap();
            if s.turn != turn {
                return None;
            }
            let Ok(child) = spawn(order, &args) else { return Some(Err("spawn")) };
            s.child = Some(child);
        }
        let deadline = Instant::now() + LOAD_LIMIT;
        while Instant::now() < deadline {
            {
                let mut s = self.0.lock().unwrap();
                if s.turn != turn {
                    return None;
                }
                if s.child.as_mut().is_none_or(|c| !matches!(c.try_wait(), Ok(None))) {
                    s.child = None;
                    return Some(Err("exited"));
                }
            }
            if healthy(port, &key) {
                let mut s = self.0.lock().unwrap();
                if s.turn != turn {
                    return None;
                }
                (s.url, s.key, s.state) = (format!("http://127.0.0.1:{port}"), key, State::Ready);
                s.flags = level.iter().filter(|a| a.starts_with("--")).cloned().collect();
                (s.started, s.used) = (Instant::now(), Instant::now());
                return Some(Ok(()));
            }
            std::thread::sleep(Duration::from_millis(200));
        }
        self.end(turn);
        Some(Err("timeout"))
    }

    pub fn stop(&self) {
        let child = {
            let mut s = self.0.lock().unwrap();
            s.turn += 1;
            s.state = State::Stopped;
            (s.model, s.url, s.key) = Default::default();
            s.child.take()
        };
        close(child);
    }

    fn end(&self, turn: u64) {
        let mut s = self.0.lock().unwrap();
        if s.turn == turn {
            let child = s.child.take();
            drop(s);
            close(child);
        }
    }

    fn unload_if_idle(&self) {
        let s = self.0.lock().unwrap();
        let due = s.state == State::Ready && s.busy == 0 && !s.idle.is_zero() && s.used.elapsed() > s.idle;
        drop(s);
        if due {
            self.stop();
        }
    }
}

fn spawn(order: &Order, args: &[String]) -> std::io::Result<Child> {
    if let Some(dir) = order.log.parent() {
        fs::create_dir_all(dir)?;
    }
    let log = File::create(&order.log)?;
    let mut cmd = Command::new(&order.exe);
    cmd.args(args).stdin(Stdio::null()).stdout(log.try_clone()?).stderr(log);
    if let Some(dir) = order.exe.parent() {
        cmd.current_dir(dir);
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    cmd.spawn()
}

fn close(child: Option<Child>) {
    if let Some(mut c) = child {
        let _ = c.kill();
        let _ = c.wait();
    }
}

fn healthy(port: u16, key: &str) -> bool {
    let ask = || -> std::io::Result<bool> {
        let mut s = TcpStream::connect_timeout(&(Ipv4Addr::LOCALHOST, port).into(), Duration::from_secs(1))?;
        s.set_read_timeout(Some(Duration::from_secs(2)))?;
        s.write_all(format!("GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {key}\r\nConnection: close\r\n\r\n").as_bytes())?;
        let mut head = [0; 12];
        s.read_exact(&mut head)?;
        Ok(&head[9..] == b"200")
    };
    ask().unwrap_or(false)
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    /// `llama-server` simulado en Python: no admite `--nueva` y responde a /health solo con su clave.
    const FAKE: &str = r#"#!/usr/bin/env python3
import sys, http.server
a = sys.argv[1:]
if "--nueva" in a: print("error: unknown argument --nueva"); sys.exit(1)
key = a[a.index("--api-key") + 1]
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.headers.get("Authorization") == "Bearer " + key else 401); self.end_headers()
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", int(a[a.index("--port") + 1])), H).serve_forever()
"#;

    fn order(dir: &tempfile::TempDir, levels: &[&[&str]], idle_s: f64) -> Order {
        let exe = dir.path().join("llama-server");
        if !exe.exists() {
            fs::write(&exe, FAKE).unwrap();
            fs::set_permissions(&exe, fs::Permissions::from_mode(0o755)).unwrap();
        }
        let levels = levels.iter().map(|l| l.iter().chain(&["--port", "{port}", "--api-key", "{key}"]).map(|s| s.to_string()).collect()).collect();
        Order { exe, model: "m".into(), levels, log: dir.path().join("logs/llama.log"), idle_s }
    }
    fn wait(s: &ModelServer, state: &str) -> Value {
        for _ in 0..200 {
            let now = s.status();
            if now["state"] == state { return now; }
            std::thread::sleep(Duration::from_millis(50));
        }
        panic!("sigue en {}", s.status());
    }

    #[test]
    fn falls_back_to_fewer_options_and_stops() {
        let dir = tempfile::tempdir().unwrap();
        let s = ModelServer::new();
        s.start(order(&dir, &[&["--nueva"], &["--jinja"]], 0.0)).unwrap();
        let ready = wait(&s, "ready");
        assert_eq!((&ready["model"], &ready["flags"]), (&json!("m"), &json!(["--jinja", "--port", "--api-key"])));
        let pid = ready["pid"].as_u64().unwrap();
        s.stop();
        assert!(s.status()["state"] == "stopped" && !PathBuf::from(format!("/proc/{pid}")).exists());
    }

    #[test]
    fn reports_when_no_level_works_or_it_dies() {
        let dir = tempfile::tempdir().unwrap();
        let s = ModelServer::new();
        s.start(order(&dir, &[&["--nueva"], &["--nueva"]], 0.0)).unwrap();
        assert_eq!(wait(&s, "failed")["reason"], "exited");
        assert!(fs::read_to_string(dir.path().join("logs/llama.log")).unwrap().contains("unknown argument"));
        s.start(order(&dir, &[&[]], 0.0)).unwrap();
        let pid = wait(&s, "ready")["pid"].to_string();
        Command::new("kill").args(["-9", &pid]).status().unwrap();
        assert_eq!(wait(&s, "failed")["reason"], "exited");
    }

    #[test]
    fn memory_is_freed_when_idle_but_never_while_in_use() {
        let dir = tempfile::tempdir().unwrap();
        let s = ModelServer::new();
        s.start(order(&dir, &[&[]], 0.5)).unwrap();
        wait(&s, "ready");
        s.handle(Request::Use { delta: 1 }).unwrap();
        std::thread::sleep(Duration::from_millis(2300));
        assert_eq!(s.status()["state"], "ready");
        s.handle(Request::Use { delta: -1 }).unwrap();
        wait(&s, "stopped");
    }

    #[test]
    fn stopping_during_the_load_leaves_nothing_running() {
        let dir = tempfile::tempdir().unwrap();
        let s = ModelServer::new();
        s.start(order(&dir, &[&[]], 0.0)).unwrap();
        s.stop();
        std::thread::sleep(Duration::from_millis(900));
        assert_eq!(s.status()["state"], "stopped");
        assert!(s.status()["pid"].is_null());
    }
}
