//! Actualizador de la aplicación: busca versiones en GitHub Releases, comprueba firmas, descarga e instala.
//!
//! Nada se ofrece sin un `latest.json` firmado, y nada se instala sin que el instalador lleve la firma de ESA versión (la comprueba Tauri
//! Updater). La clave pública va dentro del ejecutable (`updater.pub`); sin ella el actualizador no existe. Ver docs/updates/ACTUALIZADOR.md.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use base64::{prelude::BASE64_STANDARD, Engine as _};
use minisign_verify::{PublicKey, Signature};
use semver::Version;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri_plugin_updater::{Update, UpdaterExt};

use crate::downloads::{agent, Downloads};
use crate::storage::{Found, Read, Storage, Write};

const TARGET: &str = "windows-x86_64";
const RELEASES: &str = match option_env!("STARBLITZ_UPDATER_RELEASES") { // solo para compilar versiones de prueba (flujo `tauri`)
    Some(url) => url,
    None => "https://api.github.com/repos/Manuel15160410/STARBLITZ/releases?per_page=30",
};
const MAX_MANIFEST: u64 = 1024 * 1024;
const HISTORY: usize = 10;
const CHECK_EVERY_S: f64 = 24.0 * 3600.0;

pub fn public_key() -> &'static str {
    option_env!("STARBLITZ_UPDATER_PUBKEY").unwrap_or(include_str!("../updater.pub")).trim()
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Channel { #[default] Stable, Beta, Development }

impl Channel {
    /// Estable: solo versiones finales. Beta: también `-beta` y `-rc`. Desarrollo: todas.
    fn accepts(self, v: &Version) -> bool {
        let kind = v.pre.split('.').next().unwrap_or_default();
        kind.is_empty() || self == Self::Development || (self == Self::Beta && matches!(kind, "beta" | "rc"))
    }
    fn of(v: &Version) -> Self {
        [Self::Stable, Self::Beta].into_iter().find(|c| c.accepts(v)).unwrap_or(Self::Development)
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
struct Entry { at: f64, result: String, #[serde(default, skip_serializing_if = "String::is_empty")] detail: String }

/// Lo que se recuerda entre sesiones (tabla `settings`, clave `updater`).
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(default, rename_all = "camelCase")]
struct Settings {
    channel: Channel,
    auto_check: bool,
    auto_install: bool,
    last_check: Option<f64>,
    postponed: Option<String>,
    /// Versión que no pudo arrancar y se deshizo: no se vuelve a ofrecer.
    failed: Option<String>,
    history: Vec<Entry>,
    /// Manifiesto de la versión ya descargada, a falta de instalar.
    pending: Option<Value>,
}

#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
#[serde(rename_all = "lowercase")]
enum Phase { Idle, Checking, Available, Downloading, Ready, Error }

struct State { phase: Phase, settings: Settings, manifest: Option<Value>, progress: (u64, u64), error: String }

#[derive(Debug, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum Request {
    Snapshot,
    Check,
    /// Con una oferta, la descarga; ya descargada, la instala.
    Install,
    Postpone,
    Settings,
    SetSettings { channel: Option<Channel>, #[serde(rename = "autoCheck")] auto_check: Option<bool>, #[serde(rename = "autoInstall")] auto_install: Option<bool> },
    History,
}

type Notify = Box<dyn Fn(Value) + Send + Sync>;
/// Comprueba la firma del instalador para su versión y, si `true`, lo ejecuta. Lo pone `main.rs` con Tauri Updater.
type Package = Box<dyn Fn(&Value, Vec<u8>, bool) -> Result<(), String> + Send + Sync>;

pub struct Updates {
    storage: Arc<Storage>,
    current: Version,
    folder: PathBuf,
    downloads: Downloads,
    state: Mutex<State>,
    notify: Notify,
    package: Package,
    source: String,
    key: String,
}

impl Updates {
    pub fn new(storage: Arc<Storage>, current: Version, data_dir: &Path, notify: Notify, package: Package) -> Self {
        Self::with(storage, current, data_dir, notify, package, RELEASES, public_key())
    }

    fn with(storage: Arc<Storage>, current: Version, data_dir: &Path, notify: Notify, package: Package, source: &str, key: &str) -> Self {
        let mut settings: Settings = match storage.read(&Read::Setting { key: "updater".into() }) {
            Ok(Found::One(Some(data))) => serde_json::from_str(&data).unwrap_or_default(),
            _ => Settings::default(),
        };
        let folder = data_dir.join("updates");
        // Lo descargado sigue sirviendo solo si es más nuevo que lo instalado (si no, ya se instaló).
        settings.pending = settings.pending.filter(|m| version_of(m).is_some_and(|v| v > current && settings.failed.as_deref() != Some(&v.to_string())));
        let ready = settings.pending.as_ref().is_some_and(|m| installer(&folder, m).is_file());
        if !ready {
            settings.pending = None;
            let _ = fs::remove_dir_all(&folder);
        }
        let manifest = settings.pending.clone();
        let phase = if ready { Phase::Ready } else { Phase::Idle };
        Self { storage, current, downloads: Downloads::new(folder.clone()), folder, notify, package, source: source.into(), key: key.into(),
               state: Mutex::new(State { phase, settings, manifest, progress: (0, 0), error: String::new() }) }
    }

    pub fn handle(self: &Arc<Self>, request: Request) -> Result<Value, String> {
        match request {
            Request::Snapshot => {}
            Request::Check => self.background(|me| me.check(true)),
            Request::Install => {
                if self.state.lock().unwrap().phase == Phase::Ready {
                    self.background(|me| me.install());
                } else {
                    self.background(|me| me.download());
                }
            }
            Request::Postpone => self.change(|s| {
                s.settings.postponed = s.manifest.as_ref().and_then(version_of).map(|v| v.to_string());
                if s.phase == Phase::Available { s.phase = Phase::Idle }
            }),
            Request::Settings => return Ok(self.settings()),
            Request::SetSettings { channel, auto_check, auto_install } => {
                self.change(|s| {
                    s.settings.channel = channel.unwrap_or(s.settings.channel);
                    s.settings.auto_check = auto_check.unwrap_or(s.settings.auto_check);
                    s.settings.auto_install = auto_install.unwrap_or(s.settings.auto_install);
                });
                return Ok(self.settings());
            }
            Request::History => return Ok(json!(self.state.lock().unwrap().settings.history.iter()
                .map(|e| json!({ "at": e.at * 1000.0, "result": e.result, "detail": e.detail })).collect::<Vec<_>>())),
        }
        Ok(self.snapshot())
    }

    /// Una vez al día como mucho, y solo si la persona lo activó. Descarga la novedad si además quiere que se instale sola.
    pub fn check_if_due(self: &Arc<Self>) {
        let (due, install) = {
            let s = self.state.lock().unwrap();
            (s.settings.auto_check && s.phase == Phase::Idle && s.settings.last_check.is_none_or(|t| now() - t > CHECK_EVERY_S), s.settings.auto_install)
        };
        if due {
            self.background(move |me| {
                me.check(false);
                if install && me.state.lock().unwrap().phase == Phase::Available { me.download(); }
            });
        }
    }

    /// Al abrir la app: ¿hay una versión descargada y la persona quiere que se instale sola?
    pub fn should_install_now(&self) -> bool {
        let s = self.state.lock().unwrap();
        s.phase == Phase::Ready && s.settings.auto_install && s.settings.auto_check
    }

    /// La versión instalada no arrancó y el instalador puso de vuelta esta.
    pub fn rolled_back(&self, failed: &str) {
        self.record("Se deshizo una actualización", &format!("La versión {failed} no pudo arrancar"));
        let _ = fs::remove_dir_all(&self.folder);
        self.change(|s| {
            (s.settings.failed, s.settings.pending, s.manifest) = (Some(failed.into()), None, None);
            (s.phase, s.error) = (Phase::Error, format!("La versión {failed} no pudo arrancar. Se recuperó la {} y tus datos están como antes.", self.current));
        });
    }

    fn background(self: &Arc<Self>, f: impl FnOnce(&Self) + Send + 'static) {
        let me = self.clone();
        std::thread::spawn(move || f(&me));
    }

    fn check(&self, asked: bool) {
        {
            let mut s = self.state.lock().unwrap();
            if matches!(s.phase, Phase::Checking | Phase::Downloading | Phase::Ready) { return }
            (s.phase, s.error) = (Phase::Checking, String::new());
        }
        self.publish();
        let result = self.find();
        let (text, detail) = match &result {
            Ok(Some(m)) => (format!("Disponible la versión {}", m["version"].as_str().unwrap_or_default()), String::new()),
            Ok(None) => ("Ya tienes la última versión".into(), String::new()),
            Err(e) => ("No se pudo comprobar".into(), e.clone()),
        };
        self.record(&text, &detail);
        self.change(|s| {
            s.settings.last_check = Some(now());
            s.phase = Phase::Idle;
            match result {
                Ok(found) => {
                    let postponed = found.as_ref().and_then(version_of).map(|v| v.to_string());
                    if found.is_some() && (asked || postponed != s.settings.postponed) { s.phase = Phase::Available }
                    s.manifest = found;
                }
                Err(e) if asked => (s.phase, s.error) = (Phase::Error, e),
                Err(_) => {}
            }
        });
    }

    /// La versión más nueva del canal, con su manifiesto ya autenticado.
    fn find(&self) -> Result<Option<Value>, String> {
        let list: Vec<Value> = serde_json::from_slice(&fetch(&self.source)?).map_err(|_| "GitHub dio una respuesta que no se entiende.")?;
        let (channel, failed) = { let s = self.state.lock().unwrap(); (s.settings.channel, s.settings.failed.clone()) };
        let mut found: Vec<(Version, &Value)> = list.iter().filter(|r| r["draft"] != true)
            .filter_map(|r| Some((parse(r["tag_name"].as_str()?)?, r)))
            .filter(|(v, _)| *v > self.current && channel.accepts(v) && failed.as_deref() != Some(&v.to_string())).collect();
        found.sort_by(|a, b| b.0.cmp(&a.0));
        for (version, release) in found {
            let asset = |name: &str| release["assets"].as_array()?.iter().find(|a| a["name"] == name)?["browser_download_url"].as_str();
            let (Some(url), Some(sig)) = (asset("latest.json"), asset("latest.json.sig")) else { continue }; // versión sin actualización firmada
            let (body, signature) = (fetch(url)?, fetch(sig)?);
            authenticate(&body, &signature, &self.key)?;
            let manifest: Value = serde_json::from_slice(&body).map_err(|_| "El manifiesto de la actualización no se entiende.")?;
            let platform = &manifest["platforms"][TARGET];
            let complete = version_of(&manifest).as_ref() == Some(&version) && platform["url"].is_string() && platform["signature"].is_string()
                && manifest["sha256"].as_str().is_some_and(|s| s.len() == 64) && manifest["size"].as_u64().is_some_and(|n| n > 0);
            if !complete {
                return Err("El manifiesto de la actualización no corresponde a esa versión o está incompleto.".into());
            }
            return Ok(Some(manifest));
        }
        Ok(None)
    }

    fn download(&self) {
        let Some(manifest) = ({
            let mut s = self.state.lock().unwrap();
            if matches!(s.phase, Phase::Checking | Phase::Downloading | Phase::Ready) { return }
            s.manifest.clone().inspect(|m| (s.phase, s.progress, s.error) = (Phase::Downloading, (0, size_of(m)), String::new()))
        }) else { return };
        self.publish();
        let result = self.fetch_installer(&manifest);
        if let Err(e) = &result { self.record("No se pudo descargar", e) }
        self.change(|s| match result {
            Ok(()) => (s.phase, s.settings.pending) = (Phase::Ready, Some(manifest)),
            Err(e) => (s.phase, s.error) = (Phase::Error, e),
        });
    }

    fn fetch_installer(&self, manifest: &Value) -> Result<(), String> {
        let ask = |request: Value| serde_json::from_value(request).map_err(|e| e.to_string()).and_then(|r| self.downloads.handle(r));
        let file = installer(&self.folder, manifest);
        let id = ask(json!({ "op": "start", "urls": [manifest["platforms"][TARGET]["url"]], "dest": file, "size": size_of(manifest), "sha256": manifest["sha256"] }))?;
        loop {
            let now = ask(json!({ "op": "status", "id": id }))?;
            match now["state"].as_str() {
                Some("running") => {
                    self.state.lock().unwrap().progress.0 = now["done"].as_u64().unwrap_or(0);
                    self.publish();
                    std::thread::sleep(Duration::from_millis(400));
                }
                Some("done") => break,
                _ => return Err(match now["code"].as_str() {
                    Some("integrity") => "El instalador descargado no coincide con su huella SHA-256 y se descartó. Inténtalo de nuevo.",
                    Some("disk") => "No se pudo guardar el instalador. Comprueba el espacio libre en el disco.",
                    _ => "Se cortó la descarga. Al reintentar continuará donde se quedó.",
                }.into()),
            }
        }
        let bytes = fs::read(&file).map_err(|e| e.to_string())?;
        (self.package)(manifest, bytes, false).map_err(|e| {
            let _ = fs::remove_file(&file);
            format!("La firma del instalador no es válida y se descartó ({e}).")
        })
    }

    /// Ejecuta el instalador; si va bien, la app se cierra y este método no vuelve.
    pub fn install(&self) {
        let Some(manifest) = self.state.lock().unwrap().settings.pending.clone() else { return };
        let version = version_of(&manifest).map(|v| v.to_string()).unwrap_or_default();
        self.record(&format!("Instalando la versión {version}"), "");
        self.save();
        let result = fs::read(installer(&self.folder, &manifest)).map_err(|e| e.to_string()).and_then(|bytes| (self.package)(&manifest, bytes, true));
        if let Err(e) = result {
            self.record("No se pudo instalar", &e);
            self.change(|s| (s.phase, s.error) = (Phase::Ready, e));
        }
    }

    // -- estado -------------------------------------------------------------------
    fn snapshot(&self) -> Value {
        let s = self.state.lock().unwrap();
        let mut v = json!({ "phase": s.phase, "currentVersion": self.current.to_string(), "channel": s.settings.channel, "autoCheck": s.settings.auto_check,
                            "installerReady": s.phase == Phase::Ready });
        if let Some(m) = &s.manifest {
            v["offer"] = json!({ "version": m["version"], "size": m["size"], "notes": m["notes"], "date": m["pub_date"], "critical": m["critical"] == true,
                                 "channel": version_of(m).map(|v| Channel::of(&v)) });
        }
        if s.phase == Phase::Downloading {
            let (received, total) = s.progress;
            v["progress"] = json!({ "received": received, "total": total, "percent": (received * 100).checked_div(total).unwrap_or(0) });
        }
        if !s.error.is_empty() { v["error"] = json!(s.error) }
        v
    }

    fn settings(&self) -> Value {
        let s = self.state.lock().unwrap();
        json!({ "channel": s.settings.channel, "autoCheck": s.settings.auto_check, "autoInstall": s.settings.auto_install, "lastCheck": s.settings.last_check.map(|t| t * 1000.0) })
    }

    fn change(&self, f: impl FnOnce(&mut State)) {
        f(&mut self.state.lock().unwrap());
        self.save();
        self.publish();
    }

    fn publish(&self) { (self.notify)(self.snapshot()) }

    fn save(&self) {
        let data = json!(self.state.lock().unwrap().settings).to_string();
        let _ = self.storage.write(&[Write::PutSetting { key: "updater".into(), data }]);
    }

    fn record(&self, result: &str, detail: &str) {
        let mut s = self.state.lock().unwrap();
        s.settings.history.insert(0, Entry { at: now(), result: result.into(), detail: detail.into() });
        s.settings.history.truncate(HISTORY);
    }
}

/// La actualización lista para instalar, solo si `bytes` lleva la firma de la versión que anuncia el manifiesto.
pub fn signed_package<R: tauri::Runtime>(app: &impl UpdaterExt<R>, key: &str, manifest: &Value, bytes: &[u8], before_exit: impl Fn() + Send + Sync + 'static) -> Result<Update, String> {
    let unused = vec!["https://github.com/".parse().expect("dirección válida")]; // Tauri exige una dirección aunque el manifiesto ya esté aquí
    let update = app.updater_builder().pubkey(key).target(TARGET).version_comparator(|_, _| true).on_before_exit(before_exit)
        .endpoints(unused).and_then(|b| b.build()).and_then(|u| u.restore_update(manifest.clone())).map_err(|e| e.to_string())?
        .ok_or("La actualización ya no es válida.")?;
    update.verify(bytes).map_err(|e| e.to_string())?;
    Ok(update)
}

fn parse(v: &str) -> Option<Version> { Version::parse(v.trim_start_matches('v')).ok() }
fn version_of(manifest: &Value) -> Option<Version> { parse(manifest["version"].as_str()?) }
fn size_of(manifest: &Value) -> u64 { manifest["size"].as_u64().unwrap_or(0) }
fn now() -> f64 { SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs_f64() }

fn installer(folder: &Path, manifest: &Value) -> PathBuf {
    folder.join(format!("STARBLITZ-Setup-{}.exe", version_of(manifest).map(|v| v.to_string()).unwrap_or_default()))
}

fn fetch(url: &str) -> Result<Vec<u8>, String> {
    let mut answer = agent().get(url).header("User-Agent", "STARBLITZ").call().map_err(|_| "No se pudo conectar para buscar actualizaciones. Comprueba tu conexión a Internet.")?;
    match answer.status().as_u16() {
        200 => answer.body_mut().with_config().limit(MAX_MANIFEST).read_to_vec().map_err(|_| "La respuesta llegó incompleta.".into()),
        403 | 429 => Err("GitHub limita las consultas por hora. Inténtalo más tarde.".into()),
        code => Err(format!("El servidor de versiones respondió con un error ({code}).")),
    }
}

/// Firma minisign de los bytes exactos de `body`, en el formato de `tauri signer sign` (todo en base64).
fn authenticate(body: &[u8], signature: &[u8], key: &str) -> Result<(), String> {
    let text = |b64: &[u8]| BASE64_STANDARD.decode(b64.trim_ascii()).ok().and_then(|b| String::from_utf8(b).ok());
    let valid = || {
        let key = PublicKey::decode(&text(key.as_bytes())?).ok()?;
        key.verify(body, &Signature::decode(&text(signature)?).ok()?, false).ok()
    };
    valid().ok_or("La firma del manifiesto no es válida: se ignora la actualización.".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};
    use std::io::{BufRead, BufReader, Write as _};
    use std::net::TcpListener;

    // Firmado con `tauri signer sign` y una clave de usar y tirar que no se conserva.
    const KEY: &str = include_str!("../tests/clave.pub");
    const MANIFEST: &str = include_str!("../tests/latest.json");
    const SIGNATURE: &str = include_str!("../tests/latest.json.sig");
    const INSTALLER: &[u8] = b"instalador de prueba\n";

    struct Site { base: String, served: Arc<Mutex<Vec<String>>> }

    /// GitHub simulado en el puerto fijo que lleva el manifiesto firmado.
    fn site(releases: Value, manifest: &'static str) -> Site {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://127.0.0.1:{}", listener.local_addr().unwrap().port());
        let served: Arc<Mutex<Vec<String>>> = Arc::default();
        let (log, releases) = (served.clone(), releases.to_string().replace("{base}", &base));
        std::thread::spawn(move || for mut s in listener.incoming().flatten() {
            let head: Vec<String> = BufReader::new(s.try_clone().unwrap()).lines().map_while(Result::ok).take_while(|l| !l.is_empty()).collect();
            let path = head[0].split(' ').nth(1).unwrap().to_string();
            let body: &[u8] = match path.as_str() { "/releases" => releases.as_bytes(), "/latest.json" => manifest.as_bytes(), "/latest.json.sig" => SIGNATURE.as_bytes(), _ => b"" };
            log.lock().unwrap().push(path);
            let _ = s.write_all(format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", body.len()).as_bytes());
            let _ = s.write_all(body);
        });
        Site { base, served }
    }
    fn release(tag: &str) -> Value {
        json!({ "tag_name": tag, "draft": false, "assets": [{ "name": "latest.json", "browser_download_url": "{base}/latest.json" },
                                                            { "name": "latest.json.sig", "browser_download_url": "{base}/latest.json.sig" }] })
    }
    fn updates(dir: &tempfile::TempDir, current: &str, site: &Site) -> Arc<Updates> {
        let storage = Arc::new(Storage::open(&dir.path().join("s.db")).unwrap());
        Arc::new(Updates::with(storage, Version::parse(current).unwrap(), dir.path(), Box::new(|_| {}), Box::new(|_, _, _| Ok(())), &format!("{}/releases", site.base), KEY))
    }
    fn phase(u: &Arc<Updates>) -> String { u.snapshot()["phase"].as_str().unwrap().into() }

    #[test]
    fn channels_accept_only_their_versions() {
        let cases = [("1.2.3", [true, true, true]), ("1.2.3-rc.1", [false, true, true]), ("1.2.3-beta.2", [false, true, true]), ("1.2.3-dev.7", [false, false, true])];
        for (v, expected) in cases {
            let v = Version::parse(v).unwrap();
            assert_eq!([Channel::Stable, Channel::Beta, Channel::Development].map(|c| c.accepts(&v)), expected, "{v}");
        }
    }

    #[test]
    fn offers_the_newest_signed_version_of_the_channel() {
        let dir = tempfile::tempdir().unwrap();
        let mut draft = release("v7.0.0");
        draft["draft"] = json!(true);
        let site = site(json!([release("v9.0.0-dev.1"), draft, { "tag_name": "v6.0.0", "assets": [] }, release("v2.0.0"), release("v1.5.0")]), MANIFEST);
        let u = updates(&dir, "1.0.0", &site);
        u.check(true);
        assert_eq!((phase(&u).as_str(), &u.snapshot()["offer"]["version"], &u.snapshot()["offer"]["critical"]), ("available", &json!("2.0.0"), &json!(true)));
        u.handle(Request::Postpone).unwrap();
        u.check(false);
        assert_eq!(phase(&u), "idle"); // pospuesta: solo vuelve a salir si se pide
        u.check(true);
        assert_eq!(phase(&u), "available");
        assert!(u.handle(Request::History).unwrap()[0]["result"].as_str().unwrap().contains("2.0.0"));
    }

    #[test]
    fn never_offers_the_same_an_older_or_a_failed_version() {
        let site = site(json!([release("v2.0.0")]), MANIFEST);
        for current in ["2.0.0", "3.0.0"] {
            let u = updates(&tempfile::tempdir().unwrap(), current, &site);
            u.check(true);
            assert_eq!(phase(&u), "idle");
        }
        let dir = tempfile::tempdir().unwrap();
        updates(&dir, "1.0.0", &site).rolled_back("2.0.0");
        let u = updates(&dir, "1.0.0", &site);
        u.check(true);
        assert_eq!(phase(&u), "idle");
        assert!(!site.served.lock().unwrap().iter().any(|p| p == "/latest.json"));
    }

    #[test]
    fn a_tampered_or_mismatched_manifest_is_refused() {
        let tampered: &'static str = Box::leak(MANIFEST.replace("2.0.0", "2.0.1").into_boxed_str());
        for (tag, manifest, why) in [("v2.0.1", tampered, "firma"), ("v5.0.0", MANIFEST, "no corresponde")] {
            let u = updates(&tempfile::tempdir().unwrap(), "1.0.0", &site(json!([release(tag)]), manifest));
            u.check(true);
            assert!(phase(&u) == "error" && u.snapshot()["error"].as_str().unwrap().contains(why), "{}", u.snapshot());
        }
    }

    #[test]
    fn only_an_installer_signed_for_that_version_is_accepted() {
        let config: tauri::utils::config::Config = serde_json::from_str(include_str!("../tauri.conf.json")).unwrap();
        let mut context = tauri::test::mock_context(tauri::test::noop_assets());
        context.config_mut().plugins = config.plugins;
        let app = tauri::test::mock_builder().plugin(tauri_plugin_updater::Builder::new().build()).build(context).unwrap();
        let check = |manifest: &Value, bytes: &[u8]| signed_package(app.handle(), KEY.trim(), manifest, bytes, || {}).map(|u| u.version);
        let manifest: Value = serde_json::from_str(MANIFEST).unwrap();
        assert_eq!(check(&manifest, INSTALLER), Ok("2.0.0".into()));
        assert!(check(&manifest, b"otro instalador").is_err());
        let mut renamed = manifest;
        renamed["version"] = json!("2.0.1"); // un instalador antiguo, bien firmado, anunciado como nuevo
        assert!(check(&renamed, INSTALLER).is_err());
    }

    #[test]
    fn a_downloaded_update_survives_a_restart_and_disappears_once_installed() {
        let dir = tempfile::tempdir().unwrap();
        let site = site(json!([]), MANIFEST);
        let mut manifest: Value = serde_json::from_str(MANIFEST).unwrap();
        manifest["sha256"] = json!(Sha256::digest(INSTALLER).iter().map(|b| format!("{b:02x}")).collect::<String>());
        let u = updates(&dir, "1.0.0", &site);
        fs::create_dir_all(&u.folder).unwrap();
        fs::write(installer(&u.folder, &manifest), INSTALLER).unwrap();
        manifest["size"] = json!(INSTALLER.len());
        u.change(|s| (s.phase, s.manifest) = (Phase::Available, Some(manifest)));
        u.download();
        assert_eq!(phase(&u), "ready");
        u.handle(serde_json::from_value(json!({ "op": "set_settings", "autoCheck": true, "autoInstall": true })).unwrap()).unwrap();
        assert!(updates(&dir, "1.0.0", &site).should_install_now());
        let after = updates(&dir, "2.0.0", &site);
        assert!(phase(&after) == "idle" && !after.should_install_now() && !after.folder.exists());
    }
}
