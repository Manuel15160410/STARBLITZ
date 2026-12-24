//! Canal por el que el motor Python usa lo que lleva la aplicación (datos, cola, descargas y servidor de modelos): TCP en 127.0.0.1, un JSON por línea, con contraseña aleatoria por arranque.
//!
//! Primera línea: la contraseña. Después, una petición por línea (`Request`); cada una recibe `{"ok": …}` o `{"error": "…"}`.

use std::io::{BufRead, BufReader, Read as _, Write as _};
use std::net::{Ipv4Addr, TcpListener, TcpStream};
use std::sync::Arc;
use std::time::Duration;

use serde::Deserialize;
use serde_json::{json, Value};

use crate::downloads::{self, Downloads};
use crate::jobs::{self, Queue};
use crate::model_server::{self, ModelServer};
use crate::storage::{Read, Storage, Write};

const MAX_REQUEST: u64 = 256 * 1024 * 1024;

/// Lo que lleva la aplicación y el motor usa por el canal.
pub struct Core {
    pub storage: Arc<Storage>,
    pub jobs: Queue,
    pub downloads: Downloads,
    pub model_server: ModelServer,
}

impl Core {
    pub fn new(storage: Storage, models: std::path::PathBuf, model_server: ModelServer) -> Self {
        let storage = Arc::new(storage);
        Self { jobs: Queue::new(storage.clone()), storage, downloads: Downloads::new(models), model_server }
    }
}

#[derive(Clone, Debug)]
pub struct Channel {
    pub port: u16,
    pub token: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Request {
    Read(Read),
    Write(Vec<Write>),
    Status {},
    Jobs(jobs::Request),
    Download(downloads::Request),
    ModelServer(model_server::Request),
}

pub fn serve(core: Arc<Core>, token: String) -> std::io::Result<Channel> {
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0))?;
    let channel = Channel { port: listener.local_addr()?.port(), token: token.clone() };
    std::thread::spawn(move || {
        for stream in listener.incoming().flatten() {
            let (core, token) = (core.clone(), token.clone());
            std::thread::spawn(move || attend(&core, &token, stream));
        }
    });
    Ok(channel)
}

fn attend(core: &Core, token: &str, mut stream: TcpStream) -> Option<()> {
    stream.set_nodelay(true).ok()?;
    stream.set_read_timeout(Some(Duration::from_secs(5))).ok()?;
    let mut reader = BufReader::new(stream.try_clone().ok()?);
    let mut line = Vec::new();
    reader.by_ref().take(256).read_until(b'\n', &mut line).ok()?;
    if !same(line.trim_ascii_end(), token.as_bytes()) {
        return None;
    }
    stream.set_read_timeout(None).ok()?;
    loop {
        line.clear();
        if reader.by_ref().take(MAX_REQUEST).read_until(b'\n', &mut line).ok()? == 0 {
            return None;
        }
        let mut answer = serde_json::to_vec(&answer(core, &line)).ok()?;
        answer.push(b'\n');
        stream.write_all(&answer).ok()?;
    }
}

fn answer(core: &Core, line: &[u8]) -> Value {
    let result = match serde_json::from_slice(line) {
        Ok(Request::Read(what)) => core.storage.read(&what).map(|f| json!(f)).map_err(|e| e.to_string()),
        Ok(Request::Write(batch)) => core.storage.write(&batch).map(|n| json!(n)).map_err(|e| e.to_string()),
        Ok(Request::Status {}) => Ok(json!({ "notice": core.storage.notice, "recovered": core.storage.recovered })),
        Ok(Request::Jobs(r)) => core.jobs.handle(r),
        Ok(Request::Download(r)) => core.downloads.handle(r),
        Ok(Request::ModelServer(r)) => core.model_server.handle(r),
        Err(e) => Err(format!("Petición no válida: {e}")),
    };
    match result {
        Ok(value) => json!({ "ok": value }),
        Err(error) => json!({ "error": error }),
    }
}

/// Comparación sin atajos: el tiempo no revela cuántos caracteres coinciden.
fn same(a: &[u8], b: &[u8]) -> bool {
    a.len() == b.len() && a.iter().zip(b).fold(0, |acc, (x, y)| acc | (x ^ y)) == 0
}

#[cfg(test)]
mod tests {
    use super::*;

    fn talk(channel: &Channel, token: &str, requests: &[&str]) -> Vec<String> {
        let mut s = TcpStream::connect((Ipv4Addr::LOCALHOST, channel.port)).unwrap();
        s.write_all(format!("{token}\n").as_bytes()).unwrap();
        let mut lines = BufReader::new(s.try_clone().unwrap()).lines();
        requests.iter().map_while(|r| {
            s.write_all(format!("{r}\n").as_bytes()).ok()?;
            lines.next()?.ok()
        }).collect()
    }

    #[test]
    fn answers_only_with_the_password_and_survives_bad_requests() {
        let dir = tempfile::tempdir().unwrap();
        let channel = serve(Arc::new(Core::new(Storage::open(&dir.path().join("s.db")).unwrap(), dir.path().into(), ModelServer::new())), "secreto".into()).unwrap();
        assert!(talk(&channel, "otro", &[r#"{"status":{}}"#]).is_empty());
        let got = talk(&channel, "secreto", &[
            "basura",
            r#"{"write":[{"op":"put_setting","key":"app","data":"{\"ñ\":1}"}]}"#,
            r#"{"read":{"op":"setting","key":"app"}}"#,
            r#"{"write":[{"op":"put_run","project_id":"no-existe","data":"{}"}]}"#,
            r#"{"read":{"op":"all_projects"}}"#,
            r#"{"jobs":{"op":"reset"}}"#,
            r#"{"model_server":{"op":"status"}}"#,
        ]);
        assert!(got[0].contains("no válida"));
        assert_eq!(got[1], r#"{"ok":1}"#);
        assert_eq!(got[2], r#"{"ok":"{\"ñ\":1}"}"#);
        assert!(got[3].contains("error"));
        assert_eq!(got[4], r#"{"ok":[]}"#);
        assert!(got[5] == r#"{"ok":0}"# && got[6].contains("stopped"));
    }
}
