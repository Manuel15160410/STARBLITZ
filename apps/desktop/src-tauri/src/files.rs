//! Guardado de exportaciones y apertura de enlaces y carpetas: lo único del sistema que la interfaz puede pedir.

use std::path::{Path, PathBuf};

use url::Url;

const EXTERNAL_ALLOW: [&str; 4] = ["ollama.com", "github.com", "huggingface.co", "lmstudio.ai"];

/// Enlace externo permitido: solo https y solo dominios conocidos.
pub fn allowed_external(url: &str) -> Option<Url> {
    let url = Url::parse(url).ok()?;
    let host = url.host_str()?;
    let known = EXTERNAL_ALLOW.iter().any(|d| host == *d || host.strip_suffix(d).is_some_and(|rest| rest.ends_with('.')));
    (url.scheme() == "https" && known).then_some(url)
}

/// Nombre de archivo sin carpetas: lo que mande la interfaz nunca puede salir de la carpeta elegida.
pub fn file_name(name: &str) -> Option<String> {
    let base = name.rsplit(['/', '\\']).next()?.trim();
    (!base.is_empty() && base != "." && base != ".." && !base.contains(':')).then(|| base.to_owned())
}

/// Destinos que la persona eligió en el diálogo. La interfaz solo escribe en ellos, por posición, y una vez cada uno.
#[derive(Default)]
pub struct SavePlan {
    targets: Vec<Option<PathBuf>>,
    saved: Vec<PathBuf>,
}

impl SavePlan {
    pub fn single(path: PathBuf) -> Self {
        Self { targets: vec![Some(path)], saved: vec![] }
    }

    pub fn folder(dir: &Path, names: &[String]) -> Self {
        Self { targets: names.iter().map(|n| file_name(n).map(|n| dir.join(n))).collect(), saved: vec![] }
    }

    pub fn write(&mut self, index: usize, data: &[u8]) -> Result<(), String> {
        let path = self.targets.get_mut(index).and_then(Option::take).ok_or("Destino de guardado no válido.")?;
        std::fs::write(&path, data).map_err(|e| format!("No se pudo guardar «{}» ({e}).", path.file_name().unwrap_or_default().to_string_lossy()))?;
        self.saved.push(path);
        Ok(())
    }

    pub fn finish(self) -> Vec<PathBuf> {
        self.saved
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_https_links_to_known_domains() {
        for ok in ["https://github.com/a/b", "https://docs.github.com/", "https://huggingface.co/x"] {
            assert!(allowed_external(ok).is_some(), "{ok}");
        }
        for bad in ["http://github.com", "https://evilgithub.com", "https://github.com.evil.io", "file:///etc/passwd", "javascript:alert(1)", ""] {
            assert!(allowed_external(bad).is_none(), "{bad}");
        }
    }

    #[test]
    fn names_cannot_leave_the_folder() {
        assert_eq!(file_name("../../a/pag 1.png").as_deref(), Some("pag 1.png"));
        assert_eq!(file_name("..\\..\\x.png").as_deref(), Some("x.png"));
        for bad in ["", "..", "a/..", "C:", "x.png:oculto"] {
            assert_eq!(file_name(bad), None, "{bad}");
        }
    }

    #[test]
    fn writes_only_to_chosen_targets_and_once() {
        let dir = tempfile::tempdir().unwrap();
        let mut plan = SavePlan::folder(dir.path(), &["../1.png".into(), "..".into()]);
        plan.write(0, b"uno").unwrap();
        assert!(plan.write(0, b"dos").is_err() && plan.write(1, b"x").is_err() && plan.write(9, b"x").is_err());
        assert_eq!(std::fs::read(dir.path().join("1.png")).unwrap(), b"uno");
        assert_eq!(plan.finish(), vec![dir.path().join("1.png")]);
    }
}
