//! Descargas (modelos e instaladores de actualización): reanudables, con SHA-256 y solo dentro de su carpeta.
//!
//! Se escribe en `<destino>.part` y se renombra al terminar y comprobar: un archivo con su nombre final siempre está completo. El token de
//! Hugging Face solo va al servidor original, nunca a la CDN a la que redirige.

use std::collections::HashMap;
use std::fs::{self, File, OpenOptions};
use std::io::{Read as _, Write as _};
use std::path::{Component, Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use ureq::tls::{RootCerts, TlsConfig, TlsProvider};
use url::Url;

const CHUNK: usize = 1024 * 1024;
const ATTEMPTS: u64 = 4;

#[derive(Debug, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum Request {
    Start(Order),
    /// Un resultado final se entrega una vez y se olvida.
    Status { id: u64 },
    Pause { id: u64 },
    Resume { id: u64 },
    Cancel { id: u64 },
}

#[derive(Debug, Deserialize)]
pub struct Order {
    urls: Vec<String>,
    dest: PathBuf,
    #[serde(default)]
    size: u64,
    sha256: Option<String>,
    #[serde(default)]
    headers: HashMap<String, String>,
}

/// Por qué no se pudo descargar; los mensajes para la persona los pone el motor según `code`.
#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(tag = "state", rename_all = "snake_case")]
enum Outcome {
    Done,
    Cancelled,
    Failed { code: &'static str },
}

#[derive(Default)]
struct Progress {
    done: AtomicU64,
    total: AtomicU64,
    paused: AtomicBool,
    cancelled: AtomicBool,
    outcome: Mutex<Option<Outcome>>,
}

pub struct Downloads {
    /// Única carpeta en la que se puede escribir.
    folder: PathBuf,
    active: Mutex<HashMap<u64, Arc<Progress>>>,
    last: AtomicU64,
}

enum Stop {
    Cancelled,
    /// No tiene sentido repetir con esta dirección.
    Refused(&'static str),
    Interrupted,
    Disk,
}

impl Downloads {
    pub fn new(folder: PathBuf) -> Self {
        Self { folder, active: Mutex::default(), last: AtomicU64::new(0) }
    }

    pub fn handle(&self, request: Request) -> Result<Value, String> {
        let find = |id: u64| self.active.lock().unwrap().get(&id).cloned().ok_or("No existe esa descarga.".to_string());
        match request {
            Request::Start(order) => {
                self.check(&order)?;
                let (id, progress) = (self.last.fetch_add(1, Ordering::Relaxed) + 1, Arc::new(Progress::default()));
                self.active.lock().unwrap().insert(id, progress.clone());
                std::thread::spawn(move || {
                    let outcome = download(&order, &progress);
                    *progress.outcome.lock().unwrap() = Some(outcome);
                });
                Ok(json!(id))
            }
            Request::Status { id } => {
                let p = find(id)?;
                let (done, total) = (p.done.load(Ordering::Relaxed), p.total.load(Ordering::Relaxed));
                let outcome = p.outcome.lock().unwrap().clone();
                if outcome.is_some() {
                    self.active.lock().unwrap().remove(&id);
                }
                let mut answer = outcome.map_or(json!({ "state": "running" }), |o| json!(o));
                answer["done"] = json!(done);
                answer["total"] = json!(total);
                Ok(answer)
            }
            Request::Pause { id } => { find(id)?.paused.store(true, Ordering::Relaxed); Ok(Value::Null) }
            Request::Resume { id } => { find(id)?.paused.store(false, Ordering::Relaxed); Ok(Value::Null) }
            Request::Cancel { id } => { find(id)?.cancelled.store(true, Ordering::Relaxed); Ok(Value::Null) }
        }
    }

    fn check(&self, order: &Order) -> Result<(), String> {
        let inside = order.dest.starts_with(&self.folder) && order.dest.components().all(|c| c != Component::ParentDir) && order.dest != self.folder;
        if !inside {
            return Err("El destino no está en la carpeta permitida.".into());
        }
        let safe = |u: &String| Url::parse(u).is_ok_and(|u| u.scheme() == "https" || (u.scheme() == "http" && u.host_str() == Some("127.0.0.1")));
        if order.urls.is_empty() || !order.urls.iter().all(safe) {
            return Err("Solo se descarga por https.".into());
        }
        Ok(())
    }
}

pub fn agent() -> ureq::Agent {
    ureq::Agent::config_builder().http_status_as_error(false).timeout_connect(Some(Duration::from_secs(30))).timeout_recv_response(Some(Duration::from_secs(60)))
        .tls_config(TlsConfig::builder().provider(TlsProvider::NativeTls).root_certs(RootCerts::PlatformVerifier).build()).build().into()
}

fn download(order: &Order, p: &Progress) -> Outcome {
    let failed = |code| Outcome::Failed { code };
    let dest = &order.dest;
    if dest.parent().map(fs::create_dir_all).transpose().is_err() {
        return failed("disk");
    }
    if let Ok(meta) = dest.metadata() {
        if (order.size == 0 || meta.len() == order.size) && matches(dest, order) {
            p.done.store(meta.len(), Ordering::Relaxed);
            p.total.store(meta.len(), Ordering::Relaxed);
            return Outcome::Done;
        }
        let _ = fs::remove_file(dest); // existe, pero está corrupto
    }
    let part = PathBuf::from(format!("{}.part", dest.display()));
    let (agent, mut reason) = (agent(), "download_failed");
    let complete = 'urls: {
        for url in &order.urls {
            for attempt in 1..=ATTEMPTS {
                match stream(&agent, url, &part, order, p) {
                    Ok(()) if order.size == 0 || part.metadata().is_ok_and(|m| m.len() == order.size) => break 'urls true,
                    Ok(()) => reason = "integrity",
                    Err(Stop::Cancelled) => return Outcome::Cancelled,
                    Err(Stop::Disk) => return failed("disk"),
                    Err(Stop::Refused(why)) => { reason = why; break }
                    Err(Stop::Interrupted) => {
                        reason = "download_failed";
                        for _ in 0..(attempt * 2).min(8) * 10 {
                            if p.cancelled.load(Ordering::Relaxed) { return Outcome::Cancelled }
                            std::thread::sleep(Duration::from_millis(100));
                        }
                    }
                }
            }
        }
        false
    };
    if !complete {
        if reason == "integrity" { let _ = fs::remove_file(&part); }
        return failed(reason);
    }
    if !matches(&part, order) {
        let _ = fs::remove_file(&part);
        return failed("integrity");
    }
    if fs::rename(&part, dest).is_err() { failed("disk") } else { Outcome::Done }
}

fn stream(agent: &ureq::Agent, url: &str, part: &Path, order: &Order, p: &Progress) -> Result<(), Stop> {
    let mut offset = part.metadata().map_or(0, |m| m.len());
    if order.size > 0 && offset > order.size {
        fs::remove_file(part).map_err(|_| Stop::Disk)?;
        offset = 0;
    }
    if order.size > 0 && offset == order.size {
        return Ok(());
    }
    let mut request = agent.get(url);
    for (name, value) in &order.headers {
        request = request.header(name, value);
    }
    if offset > 0 {
        request = request.header("Range", format!("bytes={offset}-"));
    }
    let mut response = request.call().map_err(|_| Stop::Interrupted)?;
    match response.status().as_u16() {
        416 => return Ok(()), // el servidor dice que ya está todo
        401 | 403 => return Err(Stop::Refused("auth_required")),
        404 | 410 => return Err(Stop::Refused("not_found")),
        200 => offset = 0, // no admite reanudar: se empieza de cero
        206 => {}
        _ => return Err(Stop::Interrupted),
    }
    let length = response.body().content_length().unwrap_or(0);
    p.total.store(if order.size > 0 { order.size } else if length > 0 { length + offset } else { 0 }, Ordering::Relaxed);
    let mut file = if offset > 0 { OpenOptions::new().append(true).open(part) } else { File::create(part) }.map_err(|_| Stop::Disk)?;
    let (mut body, mut buffer) = (response.body_mut().as_reader(), vec![0; CHUNK]);
    p.done.store(offset, Ordering::Relaxed);
    loop {
        while p.paused.load(Ordering::Relaxed) && !p.cancelled.load(Ordering::Relaxed) {
            std::thread::sleep(Duration::from_millis(100));
        }
        if p.cancelled.load(Ordering::Relaxed) {
            return Err(Stop::Cancelled);
        }
        let n = body.read(&mut buffer).map_err(|_| Stop::Interrupted)?;
        if n == 0 {
            return file.sync_all().map_err(|_| Stop::Disk);
        }
        file.write_all(&buffer[..n]).map_err(|_| Stop::Disk)?;
        p.done.fetch_add(n as u64, Ordering::Relaxed);
    }
}

fn matches(path: &Path, order: &Order) -> bool {
    let Some(expected) = &order.sha256 else { return true };
    let Ok(mut file) = File::open(path) else { return false };
    let mut hash = Sha256::new();
    let mut buffer = vec![0; CHUNK];
    loop {
        match file.read(&mut buffer) {
            Ok(0) => break,
            Ok(n) => hash.update(&buffer[..n]),
            Err(_) => return false,
        }
    }
    hash.finalize().iter().map(|b| format!("{b:02x}")).collect::<String>() == expected.to_lowercase()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{BufRead, BufReader};
    use std::net::TcpListener;

    const BODY: &[u8] = &[7; 300_000];

    /// Servidor simulado: la primera respuesta se corta a la mitad; luego admite `Range`. `/otra` redirige y anota las cabeceras.
    fn server() -> (String, Arc<Mutex<Vec<String>>>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://127.0.0.1:{}", listener.local_addr().unwrap().port());
        let seen: Arc<Mutex<Vec<String>>> = Arc::default();
        let log = seen.clone();
        std::thread::spawn(move || {
            let mut cut = true;
            for mut s in listener.incoming().flatten() {
                let head: Vec<String> = BufReader::new(s.try_clone().unwrap()).lines().map_while(Result::ok).take_while(|l| !l.is_empty()).collect();
                let range = head.iter().find_map(|l| l.to_lowercase().strip_prefix("range: bytes=")?.trim_end_matches('-').parse::<usize>().ok());
                log.lock().unwrap().push(head.join("\n"));
                if head[0].contains("/404") {
                    let _ = s.write_all(b"HTTP/1.1 404 X\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
                    continue;
                }
                let from = range.unwrap_or(0);
                let status = if range.is_some() { "206 X" } else { "200 OK" };
                let _ = s.write_all(format!("HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", BODY.len() - from).as_bytes());
                let end = if std::mem::take(&mut cut) { BODY.len() / 2 } else { BODY.len() };
                let _ = s.write_all(&BODY[from..end.max(from)]);
            }
        });
        (base, seen)
    }

    fn run(d: &Downloads, order: Value) -> Value {
        let mut start = order;
        start["op"] = json!("start");
        let id = d.handle(serde_json::from_value(start).unwrap()).unwrap().as_u64().unwrap();
        loop {
            let s = d.handle(Request::Status { id }).unwrap();
            if s["state"] != "running" { return s; }
            std::thread::sleep(Duration::from_millis(20));
        }
    }
    fn sha() -> String { Sha256::digest(BODY).iter().map(|b| format!("{b:02x}")).collect() }

    #[test]
    fn a_cut_download_continues_where_it_stopped_and_is_verified() {
        let dir = tempfile::tempdir().unwrap();
        let (base, seen) = server();
        let d = Downloads::new(dir.path().into());
        let dest = dir.path().join("m ñ/x.gguf");
        let s = run(&d, json!({ "urls": [format!("{base}/x")], "dest": dest, "size": BODY.len(), "sha256": sha() }));
        assert_eq!((&s["state"], &s["done"]), (&json!("done"), &json!(BODY.len())));
        assert!(fs::read(&dest).unwrap() == BODY && !dir.path().join("m ñ/x.gguf.part").exists());
        assert!(seen.lock().unwrap()[1].to_lowercase().contains("range: bytes=150000-"));
        run(&d, json!({ "urls": [format!("{base}/x")], "dest": dest, "size": BODY.len(), "sha256": sha() }));
        assert_eq!(seen.lock().unwrap().len(), 2); // ya estaba completo: no se vuelve a descargar
    }

    #[test]
    fn corrupt_missing_or_second_choice() {
        let dir = tempfile::tempdir().unwrap();
        let (base, _) = server();
        let d = Downloads::new(dir.path().into());
        let dest = dir.path().join("x");
        let s = run(&d, json!({ "urls": [format!("{base}/x")], "dest": dest, "size": BODY.len(), "sha256": "00" }));
        assert!(s["code"] == "integrity" && !dest.exists() && !dir.path().join("x.part").exists());
        assert_eq!(run(&d, json!({ "urls": [format!("{base}/404")], "dest": dest }))["code"], "not_found");
        assert_eq!(run(&d, json!({ "urls": [format!("{base}/404"), format!("{base}/x")], "dest": dest, "size": BODY.len() }))["state"], "done");
    }

    #[test]
    fn only_https_and_only_inside_the_models_folder() {
        let d = Downloads::new("/datos/models".into());
        for (url, dest) in [("https://a.b/c", "/datos/otro"), ("https://a.b/c", "/datos/models/../x"), ("https://a.b/c", "/datos/models"),
                            ("http://a.b/c", "/datos/models/x"), ("file:///etc/passwd", "/datos/models/x")] {
            let order = serde_json::from_value(json!({ "op": "start", "urls": [url], "dest": dest })).unwrap();
            assert!(d.handle(order).is_err(), "{url} {dest}");
        }
    }
}
