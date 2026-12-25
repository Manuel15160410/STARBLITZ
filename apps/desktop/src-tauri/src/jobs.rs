//! Cola de trabajos. Aquí se decide qué se ejecuta, en qué orden y en qué estado está cada trabajo; el motor Python pide el siguiente,
//! hace el paso de IA e informa del progreso.
//!
//! Dos vías: `compute` (visión y traducción, de uno en uno para no competir por la GPU) e `io` (descargas e importaciones). El historial
//! queda en SQLite: si la app se cierra a medias, el trabajo aparece como interrumpido y se puede reintentar.

use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::storage::{Found, Read, Storage, Write};

const HISTORY: usize = 200;
const INTERRUPTED: &str = "Se interrumpió al cerrarse STARBLITZ. Puedes reintentarlo.";

#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Status { Queued, Running, Paused, Done, Error, Cancelled }

impl Status {
    fn live(self) -> bool { matches!(self, Self::Queued | Self::Running | Self::Paused) }
}

#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Lane { Compute, Io }

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Job {
    pub id: String,
    pub kind: String,
    pub title: String,
    pub project_id: Option<String>,
    pub lane: Lane,
    pub status: Status,
    pub progress: f64,
    pub stage: String,
    pub message: String,
    pub error: String,
    pub created: f64,
    pub started: Option<f64>,
    pub finished: Option<f64>,
    pub eta_s: Option<f64>,
    pub detail: Value,
    pub pausable: bool,
    /// Con qué se lanzó, para poder reintentarlo. `null` si no se puede (p. ej. una importación: los archivos ya no están).
    pub params: Value,
    #[serde(default, skip_serializing_if = "Value::is_null")]
    pub result: Value,
    #[serde(skip)]
    pause_wanted: bool,
}

#[derive(Debug, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum Request {
    Submit { kind: String, title: String, project_id: Option<String>, lane: Lane, pausable: bool, params: Value },
    /// Espera hasta `wait_s` a que haya trabajo en la vía.
    Next { lane: Lane, wait_s: f64 },
    Update { id: String, paused: bool, progress: f64, stage: String, message: String, eta_s: Option<f64>, detail: Value },
    Finish { id: String, status: Status, result: Value, error: String },
    Get { id: String },
    List { project_id: Option<String> },
    Cancel { id: String },
    Pause { id: String },
    Resume { id: String },
    Dismiss { id: String },
    /// Un motor recién arrancado no tiene nada a medias: lo que siga «en marcha» se quedó por el camino.
    Reset,
}

pub struct Queue {
    storage: Arc<Storage>,
    jobs: Mutex<Vec<Job>>, // del más antiguo al más nuevo
    changed: Condvar,
}

impl Queue {
    pub fn new(storage: Arc<Storage>) -> Self {
        let mut jobs: Vec<Job> = match storage.read(&Read::AllJobs) {
            Ok(Found::List(rows)) => rows.iter().filter_map(|(_, data)| serde_json::from_str(data).ok()).collect(),
            _ => vec![],
        };
        jobs.sort_by(|a, b| a.created.total_cmp(&b.created));
        Self { storage, jobs: Mutex::new(jobs), changed: Condvar::new() }
    }

    /// ¿Hay algo en marcha o esperando?
    pub fn busy(&self) -> bool {
        self.jobs.lock().unwrap().iter().any(|j| j.status.live())
    }

    pub fn handle(&self, request: Request) -> Result<Value, String> {
        match request {
            Request::Submit { kind, title, project_id, lane, pausable, params } => {
                let job = Job {
                    id: format!("j{}", crate::engine::new_token()?[..12].to_owned()), kind, title, project_id, lane, status: Status::Queued, progress: 0.0,
                    stage: String::new(), message: String::new(), error: String::new(), created: now(), started: None, finished: None, eta_s: None,
                    detail: json!({}), pausable, params, result: Value::Null, pause_wanted: false,
                };
                self.save(&job)?;
                let mut jobs = self.jobs.lock().unwrap();
                jobs.push(job.clone());
                self.trim(&mut jobs);
                self.changed.notify_all();
                Ok(json!(job))
            }
            Request::Next { lane, wait_s } => self.next(lane, Duration::from_secs_f64(wait_s.clamp(0.0, 60.0))),
            Request::Update { id, paused, progress, stage, message, eta_s, detail } => self.change(&id, |j| {
                if !matches!(j.status, Status::Running | Status::Paused) {
                    return false;
                }
                j.status = if paused { Status::Paused } else { Status::Running };
                (j.progress, j.stage, j.message, j.eta_s, j.detail) = (progress.clamp(0.0, 1.0), stage, message, eta_s, detail);
                true
            }, false),
            Request::Finish { id, status, result, error } => {
                if status.live() {
                    return Err("Un trabajo terminado no puede seguir en marcha.".into());
                }
                self.change(&id, |j| {
                    if !j.status.live() {
                        return false;
                    }
                    if status == Status::Done { j.progress = 1.0 }
                    (j.status, j.result, j.error, j.finished) = (status, result, error, Some(now()));
                    true
                }, true)
            }
            Request::Get { id } => Ok(json!(self.jobs.lock().unwrap().iter().find(|j| j.id == id))),
            Request::List { project_id } => {
                let jobs = self.jobs.lock().unwrap();
                Ok(json!(jobs.iter().rev().filter(|j| project_id.is_none() || j.project_id == project_id).collect::<Vec<_>>()))
            }
            Request::Cancel { id } => self.change(&id, |j| {
                if j.status == Status::Queued { // sin empezar: se cancela ya; en marcha, la cancela el motor en su siguiente punto de control
                    (j.status, j.finished) = (Status::Cancelled, Some(now()));
                    return true;
                }
                j.status.live()
            }, true),
            Request::Pause { id } => self.change(&id, |j| {
                let ok = j.pausable && matches!(j.status, Status::Queued | Status::Running);
                if ok {
                    j.pause_wanted = true;
                    if j.status == Status::Running { j.message = "Pausando al terminar el paso en curso…".into() }
                }
                ok
            }, false),
            Request::Resume { id } => self.change(&id, |j| {
                let ok = j.pausable && j.status.live();
                if ok { j.pause_wanted = false }
                ok
            }, false),
            Request::Dismiss { id } => {
                let mut jobs = self.jobs.lock().unwrap();
                let Some(i) = jobs.iter().position(|j| j.id == id && !j.status.live()) else { return Ok(Value::Null) };
                self.storage.write(&[Write::DeleteJob { id }]).map_err(|e| e.to_string())?;
                Ok(json!(jobs.remove(i)))
            }
            Request::Reset => {
                let mut jobs = self.jobs.lock().unwrap();
                let mut lost = vec![];
                for j in jobs.iter_mut().filter(|j| j.status.live()) {
                    (j.status, j.error, j.finished) = (Status::Error, INTERRUPTED.into(), Some(now()));
                    lost.push(put(j)?);
                }
                self.storage.write(&lost).map_err(|e| e.to_string())?;
                Ok(json!(lost.len()))
            }
        }
    }

    fn next(&self, lane: Lane, wait: Duration) -> Result<Value, String> {
        let deadline = Instant::now() + wait;
        let mut jobs = self.jobs.lock().unwrap();
        loop {
            if let Some(j) = jobs.iter_mut().find(|j| j.lane == lane && j.status == Status::Queued) {
                j.status = if j.pause_wanted { Status::Paused } else { Status::Running }; // se pidió la pausa antes de empezar
                j.started = Some(now());
                self.save(j)?;
                return Ok(json!(j));
            }
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Ok(Value::Null);
            }
            jobs = self.changed.wait_timeout(jobs, left).unwrap().0;
        }
    }

    /// Aplica `f` al trabajo. Devuelve el trabajo, o `null` si no existe o su estado no admite el cambio.
    fn change(&self, id: &str, f: impl FnOnce(&mut Job) -> bool, save: bool) -> Result<Value, String> {
        let mut jobs = self.jobs.lock().unwrap();
        let Some(j) = jobs.iter_mut().find(|j| j.id == id) else { return Ok(Value::Null) };
        if !f(j) {
            return Ok(Value::Null);
        }
        if save {
            self.save(j)?;
        }
        Ok(json!(j))
    }

    fn save(&self, job: &Job) -> Result<(), String> {
        self.storage.write(&[put(job)?]).map(drop).map_err(|e| e.to_string())
    }

    fn trim(&self, jobs: &mut MutexGuard<Vec<Job>>) {
        while jobs.len() > HISTORY {
            let Some(i) = jobs.iter().position(|j| !j.status.live()) else { return };
            let _ = self.storage.write(&[Write::DeleteJob { id: jobs.remove(i).id }]);
        }
    }
}

/// El resultado no se guarda: puede ser grande y solo le sirve a quien lo está esperando.
fn put(job: &Job) -> Result<Write, String> {
    let data = serde_json::to_string(&Job { result: Value::Null, ..job.clone() }).map_err(|e| e.to_string())?;
    Ok(Write::PutJob { id: job.id.clone(), created: job.created, data })
}

fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs_f64()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn queue(dir: &tempfile::TempDir) -> Queue {
        Queue::new(Arc::new(Storage::open(&dir.path().join("s.db")).unwrap()))
    }
    fn ask(q: &Queue, request: Value) -> Value {
        q.handle(serde_json::from_value(request).unwrap()).unwrap()
    }
    fn submit(q: &Queue, title: &str, lane: &str) -> String {
        let j = ask(q, json!({ "op": "submit", "kind": "process", "title": title, "project_id": "p", "lane": lane, "pausable": true, "params": { "a": 1 } }));
        j["id"].as_str().unwrap().into()
    }
    fn next(q: &Queue, lane: &str) -> Value {
        ask(q, json!({ "op": "next", "lane": lane, "wait_s": 0 }))
    }

    #[test]
    fn jobs_run_in_order_and_lanes_do_not_block_each_other() {
        let dir = tempfile::tempdir().unwrap();
        let q = queue(&dir);
        let (a, b, d) = (submit(&q, "A", "compute"), submit(&q, "B", "compute"), submit(&q, "D", "io"));
        assert_eq!((next(&q, "compute")["id"].as_str().unwrap(), next(&q, "io")["id"].as_str().unwrap()), (a.as_str(), d.as_str()));
        assert!(ask(&q, json!({ "op": "cancel", "id": b }))["status"] == "cancelled" && next(&q, "compute").is_null()); // cancelado antes de empezar
        let done = ask(&q, json!({ "op": "finish", "id": a, "status": "done", "result": [1], "error": "" }));
        assert_eq!((&done["progress"], &done["result"]), (&json!(1.0), &json!([1])));
        assert!(ask(&q, json!({ "op": "cancel", "id": a })).is_null()); // ya terminó
    }

    #[test]
    fn waiting_for_work_wakes_up_at_once() {
        let dir = tempfile::tempdir().unwrap();
        let q = Arc::new(queue(&dir));
        let waiting = { let q = q.clone(); std::thread::spawn(move || ask(&q, json!({ "op": "next", "lane": "io", "wait_s": 20 }))) };
        std::thread::sleep(Duration::from_millis(80));
        let (id, start) = (submit(&q, "A", "io"), Instant::now());
        assert_eq!(waiting.join().unwrap()["id"], json!(id));
        assert!(start.elapsed() < Duration::from_millis(500));
    }

    #[test]
    fn pausing_before_starting_and_only_when_allowed() {
        let dir = tempfile::tempdir().unwrap();
        let q = queue(&dir);
        let a = submit(&q, "A", "compute");
        assert!(ask(&q, json!({ "op": "pause", "id": a }))["status"] == "queued" && next(&q, "compute")["status"] == "paused");
        ask(&q, json!({ "op": "resume", "id": a }));
        let update = json!({ "op": "update", "id": a, "paused": false, "progress": 7.0, "stage": "s", "message": "m", "eta_s": null, "detail": {} });
        let j = ask(&q, update);
        assert_eq!((&j["status"], &j["progress"]), (&json!("running"), &json!(1.0)));
    }

    #[test]
    fn what_was_left_halfway_can_be_retried_after_restarting() {
        let dir = tempfile::tempdir().unwrap();
        let a = { let q = queue(&dir); let a = submit(&q, "A", "compute"); next(&q, "compute"); a };
        let q = queue(&dir);
        assert_eq!(ask(&q, json!({ "op": "reset" })), json!(1));
        let j = ask(&q, json!({ "op": "get", "id": a }));
        assert!(j["status"] == "error" && j["error"].as_str().unwrap().contains("interrumpió") && j["params"] == json!({ "a": 1 }));
        assert!(next(&q, "compute").is_null()); // no vuelve a empezar solo
        ask(&q, json!({ "op": "dismiss", "id": a }));
        assert_eq!(ask(&queue(&dir), json!({ "op": "list", "project_id": null })), json!([]));
    }

    #[test]
    fn history_is_limited_but_live_jobs_stay() {
        let dir = tempfile::tempdir().unwrap();
        let q = queue(&dir);
        let first = submit(&q, "viva", "io");
        for _ in 0..HISTORY + 5 {
            let id = submit(&q, "x", "compute");
            ask(&q, json!({ "op": "cancel", "id": id }));
        }
        let list = ask(&q, json!({ "op": "list", "project_id": "p" }));
        assert!(list.as_array().unwrap().len() == HISTORY && list.as_array().unwrap().last().unwrap()["id"] == json!(first));
    }
}
