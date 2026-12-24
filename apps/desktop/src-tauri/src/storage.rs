//! Base de datos de STARBLITZ (SQLite). La abre, la cuida y la escribe solo la aplicación; el motor Python pide y entrega
//! documentos por `storage_server`.
//!
//! Todo depende de un archivo: al abrirlo se comprueba, se copia cada cierto tiempo y, si está dañado, se recupera la última copia
//! sana. El archivo dañado nunca se borra. Mismo esquema que `engine/starblitz_engine/core/database.py`.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use rusqlite::{backup::Backup, params, params_from_iter, Connection, ErrorCode, OptionalExtension};
use serde::{Deserialize, Serialize};

pub const SCHEMA_VERSION: i64 = 2;
const BACKUPS_KEPT: usize = 5;
const BACKUP_EVERY: Duration = Duration::from_secs(3600);

const SCHEMA: &str = "
CREATE TABLE settings (key TEXT PRIMARY KEY, data TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE series (id TEXT PRIMARY KEY, name TEXT NOT NULL, updated REAL NOT NULL, data TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL, series_id TEXT NOT NULL DEFAULT '', updated REAL NOT NULL, data TEXT NOT NULL);
CREATE INDEX projects_series ON projects (series_id);
CREATE TABLE pages (project_id TEXT NOT NULL REFERENCES projects (id) ON DELETE CASCADE, id TEXT NOT NULL, status TEXT NOT NULL,
                    updated REAL NOT NULL, data TEXT NOT NULL, PRIMARY KEY (project_id, id));
CREATE TABLE runs (project_id TEXT PRIMARY KEY REFERENCES projects (id) ON DELETE CASCADE, data TEXT NOT NULL);
";

/// Cambios sobre el esquema inicial, por versión de partida.
const JOBS: &str = "
CREATE TABLE jobs (id TEXT PRIMARY KEY, created REAL NOT NULL, data TEXT NOT NULL) WITHOUT ROWID;
";

/// Lectura. `One` devuelve el documento; `List`, pares (id, documento).
#[derive(Debug, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum Read {
    Setting { key: String },
    Series { id: String },
    AllSeries,
    Project { id: String },
    AllProjects,
    ProjectsInSeries { series_id: String },
    Page { project_id: String, id: String },
    Run { project_id: String },
    AllJobs,
}

#[derive(Debug, Serialize, PartialEq)]
#[serde(untagged)]
pub enum Found {
    One(Option<String>),
    List(Vec<(String, String)>),
}

/// Cambio. Un lote se aplica entero o no se aplica.
#[derive(Debug, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum Write {
    PutSetting { key: String, data: String },
    PutSeries { id: String, name: String, updated: f64, data: String },
    DeleteSeries { id: String },
    PutProject { id: String, name: String, series_id: String, updated: f64, data: String },
    DeleteProject { id: String },
    PutPage { project_id: String, id: String, status: String, updated: f64, data: String },
    DeletePage { project_id: String, id: String },
    PutRun { project_id: String, data: String },
    PutJob { id: String, created: f64, data: String },
    DeleteJob { id: String },
}

#[derive(Debug)]
pub enum OpenError {
    /// La guardó una versión más nueva: no se toca.
    Newer,
    Sqlite(rusqlite::Error),
    Io(std::io::Error),
}

impl std::fmt::Display for OpenError {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        match self {
            Self::Newer => write!(f, "Tus datos se guardaron con una versión más nueva de STARBLITZ. Actualiza la aplicación para abrirlos."),
            Self::Sqlite(e) => write!(f, "No se pudieron abrir tus datos ({e})."),
            Self::Io(e) => write!(f, "No se pudo acceder a la carpeta de datos ({e})."),
        }
    }
}

impl From<rusqlite::Error> for OpenError {
    fn from(e: rusqlite::Error) -> Self { Self::Sqlite(e) }
}
impl From<std::io::Error> for OpenError {
    fn from(e: std::io::Error) -> Self { Self::Io(e) }
}

pub struct Storage {
    path: PathBuf,
    db: Mutex<Connection>,
    /// Aviso para la persona si hubo que recuperar los datos.
    pub notice: String,
    pub recovered: bool,
}

impl Storage {
    pub fn open(path: &Path) -> Result<Self, OpenError> {
        Self::open_after(path, false)
    }

    /// `rolled_back`: el instalador acaba de deshacer una actualización. Si la versión nueva llegó a convertir los datos, se vuelve a la
    /// copia que hizo justo antes.
    pub fn open_after(path: &Path, rolled_back: bool) -> Result<Self, OpenError> {
        if let Some(dir) = path.parent() {
            fs::create_dir_all(dir)?;
        }
        let (db, notice, recovered) = match connect(path) {
            Err(OpenError::Sqlite(e)) if damaged(&e) => {
                let notice = recover(path)?;
                (connect(path)?, notice, true)
            }
            Err(OpenError::Newer) if rolled_back => {
                set_aside(path, "version-nueva")?;
                if !restore(path) {
                    return Err(OpenError::Newer);
                }
                (connect(path)?, String::new(), true)
            }
            other => (other?, String::new(), false),
        };
        let storage = Self { path: path.into(), db: Mutex::new(db), notice, recovered };
        if let Err(e) = storage.backup_if_due() {
            eprintln!("No se pudo guardar la copia de la base de datos: {e}"); // sin espacio, por ejemplo: no impide trabajar
        }
        Ok(storage)
    }

    pub fn read(&self, what: &Read) -> rusqlite::Result<Found> {
        let db = self.db.lock().unwrap();
        let one = |sql: &str, args: &[&String]| db.prepare_cached(sql)?.query_row(params_from_iter(args), |r| r.get(0)).optional().map(Found::One);
        let list = |sql: &str, args: &[&String]| {
            db.prepare_cached(sql)?.query_map(params_from_iter(args), |r| Ok((r.get(0)?, r.get(1)?)))?.collect::<Result<_, _>>().map(Found::List)
        };
        match what {
            Read::Setting { key } => one("SELECT data FROM settings WHERE key = ?", &[key]),
            Read::Series { id } => one("SELECT data FROM series WHERE id = ?", &[id]),
            Read::AllSeries => list("SELECT id, data FROM series ORDER BY id", &[]),
            Read::Project { id } => one("SELECT data FROM projects WHERE id = ?", &[id]),
            Read::AllProjects => list("SELECT id, data FROM projects ORDER BY id", &[]),
            Read::ProjectsInSeries { series_id } => list("SELECT id, data FROM projects WHERE series_id = ? ORDER BY id", &[series_id]),
            Read::Page { project_id, id } => one("SELECT data FROM pages WHERE project_id = ? AND id = ?", &[project_id, id]),
            Read::Run { project_id } => one("SELECT data FROM runs WHERE project_id = ?", &[project_id]),
            Read::AllJobs => list("SELECT id, data FROM jobs ORDER BY created", &[]),
        }
    }

    /// Aplica el lote entero o nada. Devuelve cuántas filas cambiaron.
    pub fn write(&self, batch: &[Write]) -> rusqlite::Result<usize> {
        let mut db = self.db.lock().unwrap();
        let tx = db.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
        let mut changed = 0;
        for w in batch {
            changed += match w {
                Write::PutSetting { key, data } => tx.execute(
                    "INSERT INTO settings (key, data) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET data = excluded.data", params![key, data])?,
                Write::PutSeries { id, name, updated, data } => tx.execute(
                    "INSERT INTO series (id, name, updated, data) VALUES (?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET \
                     name = excluded.name, updated = excluded.updated, data = excluded.data", params![id, name, updated, data])?,
                Write::DeleteSeries { id } => tx.execute("DELETE FROM series WHERE id = ?", params![id])?,
                Write::PutProject { id, name, series_id, updated, data } => tx.execute(
                    "INSERT INTO projects (id, name, series_id, updated, data) VALUES (?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET \
                     name = excluded.name, series_id = excluded.series_id, updated = excluded.updated, data = excluded.data",
                    params![id, name, series_id, updated, data])?,
                Write::DeleteProject { id } => tx.execute("DELETE FROM projects WHERE id = ?", params![id])?,
                Write::PutPage { project_id, id, status, updated, data } => tx.execute(
                    "INSERT INTO pages (project_id, id, status, updated, data) VALUES (?, ?, ?, ?, ?) ON CONFLICT (project_id, id) DO UPDATE SET \
                     status = excluded.status, updated = excluded.updated, data = excluded.data", params![project_id, id, status, updated, data])?,
                Write::DeletePage { project_id, id } => tx.execute("DELETE FROM pages WHERE project_id = ? AND id = ?", params![project_id, id])?,
                Write::PutRun { project_id, data } => tx.execute(
                    "INSERT INTO runs (project_id, data) VALUES (?, ?) ON CONFLICT (project_id) DO UPDATE SET data = excluded.data", params![project_id, data])?,
                Write::PutJob { id, created, data } => tx.execute(
                    "INSERT INTO jobs (id, created, data) VALUES (?, ?, ?) ON CONFLICT (id) DO UPDATE SET data = excluded.data", params![id, created, data])?,
                Write::DeleteJob { id } => tx.execute("DELETE FROM jobs WHERE id = ?", params![id])?,
            };
        }
        tx.commit()?;
        Ok(changed)
    }

    fn backup_if_due(&self) -> Result<(), OpenError> {
        let recent = copies(&self.path).first().and_then(|c| c.metadata().ok()?.modified().ok()?.elapsed().ok()).is_some_and(|age| age < BACKUP_EVERY);
        let empty = self.db.lock().unwrap().query_row("SELECT 1 FROM projects LIMIT 1", [], |_| Ok(())).optional()?.is_none();
        if recent || empty { Ok(()) } else { self.backup().map(drop) }
    }

    pub fn backup(&self) -> Result<PathBuf, OpenError> {
        let target = copies_dir(&self.path).join(format!("{}-{}.db", stem(&self.path), nanos()));
        fs::create_dir_all(copies_dir(&self.path))?;
        let partial = target.with_extension("tmp");
        copy_into(&self.db.lock().unwrap(), &partial)?;
        fs::rename(&partial, &target)?;
        for old in copies(&self.path).iter().skip(BACKUPS_KEPT) {
            let _ = fs::remove_file(old);
        }
        Ok(target)
    }
}

fn connect(path: &Path) -> Result<Connection, OpenError> {
    let mut db = Connection::open(path)?;
    db.busy_timeout(Duration::from_secs(15))?;
    db.pragma_update(None, "journal_mode", "WAL")?;
    db.pragma_update(None, "synchronous", "FULL")?; // un apagón no pierde lo ya guardado
    db.pragma_update(None, "foreign_keys", true)?;
    if !healthy(&db)? {
        return Err(rusqlite::Error::SqliteFailure(rusqlite::ffi::Error::new(rusqlite::ffi::SQLITE_CORRUPT), None).into());
    }
    let version: i64 = db.pragma_query_value(None, "user_version", |r| r.get(0))?;
    if version > SCHEMA_VERSION {
        return Err(OpenError::Newer);
    }
    if version < SCHEMA_VERSION {
        if version > 0 { // por si hay que deshacer la actualización
            let copy = copies_dir(path).join(format!("{}-{}.db", stem(path), nanos()));
            fs::create_dir_all(copies_dir(path))?;
            copy_into(&db, &copy)?;
        }
        let tx = db.transaction()?;
        for step in &[SCHEMA, JOBS][version as usize..] {
            tx.execute_batch(step)?;
        }
        tx.pragma_update(None, "user_version", SCHEMA_VERSION)?;
        tx.commit()?;
    }
    Ok(db)
}

fn healthy(db: &Connection) -> rusqlite::Result<bool> {
    db.query_row("PRAGMA quick_check(1)", [], |r| r.get::<_, String>(0)).map(|s| s == "ok")
}

/// Solo «dañada» o «no es una base de datos»: bloqueada, sin permisos o disco lleno no cuentan.
fn damaged(e: &rusqlite::Error) -> bool {
    matches!(e.sqlite_error_code(), Some(ErrorCode::DatabaseCorrupt | ErrorCode::NotADatabase))
}

fn copy_into(source: &Connection, target: &Path) -> rusqlite::Result<()> {
    let mut copy = Connection::open(target)?;
    Backup::new(source, &mut copy)?.run_to_completion(1000, Duration::ZERO, None)?;
    copy.pragma_update(None, "journal_mode", "DELETE")
}

fn set_aside(path: &Path, why: &str) -> std::io::Result<()> {
    let kept = path.with_file_name(format!("{}-{why}-{}.db", stem(path), nanos()));
    for suffix in ["", "-wal", "-shm"] {
        let from = PathBuf::from(format!("{}{suffix}", path.display()));
        if from.exists() {
            fs::rename(from, format!("{}{suffix}", kept.display()))?;
        }
    }
    Ok(())
}

/// Pone en su sitio la copia sana más reciente que esta versión sepa leer.
fn restore(path: &Path) -> bool {
    for copy in copies(path) {
        let usable = |db: &Connection| -> rusqlite::Result<bool> {
            Ok(healthy(db)? && db.pragma_query_value(None, "user_version", |r| r.get::<_, i64>(0))? <= SCHEMA_VERSION)
        };
        let done = Connection::open(&copy).and_then(|db| if usable(&db)? { copy_into(&db, path).map(|_| true) } else { Ok(false) });
        if matches!(done, Ok(true)) {
            return true;
        }
        let _ = fs::remove_file(path);
    }
    false
}

/// Aparta la base dañada y recupera la última copia sana. Devuelve el aviso para la persona.
fn recover(path: &Path) -> Result<String, OpenError> {
    set_aside(path, "dañada")?;
    Ok(if restore(path) {
        "La base de datos estaba dañada y se recuperó la última copia. Los cambios posteriores a ella pueden faltar; las imágenes se conservan."
    } else {
        "La base de datos estaba dañada y no había copias. Se recuperó lo posible a partir de los archivos; las imágenes se conservan."
    }.into())
}

fn stem(path: &Path) -> String {
    path.file_stem().unwrap_or_default().to_string_lossy().into_owned()
}

fn copies_dir(path: &Path) -> PathBuf {
    path.with_file_name("backups")
}

/// Copias, de la más nueva a la más antigua.
fn copies(path: &Path) -> Vec<PathBuf> {
    let prefix = format!("{}-", stem(path));
    let mut found: Vec<_> = fs::read_dir(copies_dir(path)).into_iter().flatten().flatten().map(|e| e.path())
        .filter(|p| p.extension().is_some_and(|e| e == "db") && stem(p).starts_with(&prefix)).collect();
    found.sort();
    found.reverse();
    found
}

fn nanos() -> u128 {
    SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_nanos()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn put(id: &str, name: &str) -> Write {
        Write::PutProject { id: id.into(), name: name.into(), series_id: String::new(), updated: 1.0, data: format!("{{\"n\":\"{name}\"}}") }
    }
    fn page(project: &str, id: &str) -> Write {
        Write::PutPage { project_id: project.into(), id: id.into(), status: "error".into(), updated: 1.0, data: "{roto".into() }
    }
    fn project(s: &Storage, id: &str) -> Found {
        s.read(&Read::Project { id: id.into() }).unwrap()
    }
    fn fresh() -> (tempfile::TempDir, PathBuf) {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("datos ñ/starblitz.db");
        (dir, path)
    }

    #[test]
    fn a_batch_is_applied_whole_or_not_at_all() {
        let (_d, path) = fresh();
        let s = Storage::open(&path).unwrap();
        assert_eq!(s.write(&[put("a", "Uno"), page("a", "g")]).unwrap(), 2);
        assert!(s.write(&[put("a", "Dos"), page("no-existe", "g")]).is_err());
        assert_eq!(project(&s, "a"), Found::One(Some("{\"n\":\"Uno\"}".into())));
        s.write(&[Write::DeleteProject { id: "a".into() }]).unwrap();
        assert_eq!(s.read(&Read::Page { project_id: "a".into(), id: "g".into() }).unwrap(), Found::One(None)); // sus páginas se van con él
    }

    #[test]
    fn damaged_data_is_restored_from_the_last_good_copy_and_kept() {
        let (_d, path) = fresh();
        let s = Storage::open(&path).unwrap();
        s.write(&[put("a", "Uno")]).unwrap();
        s.backup().unwrap();
        s.write(&[put("b", "Posterior")]).unwrap();
        drop(s);
        fs::write(copies_dir(&path).join("starblitz-9999999999999999999.db"), "copia rota".repeat(500)).unwrap(); // la más nueva no sirve
        fs::write(&path, "esto no es una base de datos".repeat(400)).unwrap();
        let s = Storage::open(&path).unwrap();
        assert!(s.recovered && s.notice.contains("última copia"));
        assert!(matches!(project(&s, "a"), Found::One(Some(_))) && project(&s, "b") == Found::One(None));
        assert!(fs::read_dir(path.parent().unwrap()).unwrap().flatten().any(|e| e.file_name().to_string_lossy().contains("dañada")));
    }

    #[test]
    fn newer_data_is_refused_and_untouched() {
        let (_d, path) = fresh();
        let s = Storage::open(&path).unwrap();
        s.db.lock().unwrap().pragma_update(None, "user_version", SCHEMA_VERSION + 1).unwrap();
        drop(s);
        let before = fs::read(&path).unwrap();
        assert!(matches!(Storage::open(&path), Err(OpenError::Newer)));
        assert_eq!(fs::read(&path).unwrap(), before);
    }

    #[test]
    fn undoing_an_update_brings_back_the_data_it_converted() {
        let (_d, path) = fresh();
        let s = Storage::open(&path).unwrap();
        s.write(&[put("a", "Antes")]).unwrap();
        s.backup().unwrap(); // la que hace una versión nueva antes de convertir los datos
        s.write(&[put("a", "Convertido")]).unwrap();
        s.db.lock().unwrap().pragma_update(None, "user_version", SCHEMA_VERSION + 1).unwrap();
        drop(s);
        let s = Storage::open_after(&path, true).unwrap();
        assert_eq!(project(&s, "a"), Found::One(Some("{\"n\":\"Antes\"}".into())));
        assert!(fs::read_dir(path.parent().unwrap()).unwrap().flatten().any(|e| e.file_name().to_string_lossy().contains("version-nueva")));
    }

    #[test]
    fn converting_data_keeps_a_copy_from_before() {
        let (_d, path) = fresh();
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        let old = Connection::open(&path).unwrap();
        old.execute_batch(&format!("{SCHEMA} PRAGMA user_version = 1;")).unwrap();
        drop(old);
        Storage::open(&path).unwrap();
        let version: i64 = Connection::open(&copies(&path)[0]).unwrap().pragma_query_value(None, "user_version", |r| r.get(0)).unwrap();
        assert_eq!(version, 1);
    }

    #[test]
    fn copies_are_made_from_time_to_time_and_old_ones_removed() {
        let (_d, path) = fresh();
        Storage::open(&path).unwrap().write(&[put("a", "Uno")]).unwrap();
        for _ in 0..2 {
            drop(Storage::open(&path).unwrap());
            assert_eq!(copies(&path).len(), 1);
        }
        let s = Storage::open(&path).unwrap();
        for _ in 0..BACKUPS_KEPT + 2 {
            s.backup().unwrap();
        }
        assert_eq!(copies(&path).len(), BACKUPS_KEPT);
    }
}
