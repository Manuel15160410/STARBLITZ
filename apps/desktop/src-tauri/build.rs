fn main() {
    // Cada orden que puede invocar la interfaz se declara aquí y se concede en capabilities/main.json; el resto se rechaza.
    let commands = &["engine_info", "app_info", "open_external", "open_data_dir", "save_pick", "save_write", "save_done", "app_flushed", "updater"];
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(tauri_build::AppManifest::new().commands(commands)))
        .expect("no se pudo preparar la compilación de Tauri");
}
