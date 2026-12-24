# Estado del plan del proyecto

Compara el plan del titular con lo que hay en el código. «Hecho» exige una prueba que se pueda repetir. Actualizado el 2026-12-24.

## Objetivo

Una aplicación de traducción de manga, cómic y manhwa **rápida, eficaz, limpia y fácil de usar**. Ante dos opciones, gana la que más se acerque a eso.

## Base tecnológica

| Pedido | Estado |
|---|---|
| React + TypeScript + Vite | Hecho |
| **Tauri + Rust** | Hecho como capa de escritorio, con instalador propio (flujo `tauri`). Falta el actualizador (fase 8) para poder retirar Electron |
| **SQLite** | Hecho en escritorio, gestionado por Rust: `starblitz.db` guarda series, proyectos, páginas, ejecuciones y ajustes. Android sigue con IndexedDB |
| Motor Python como servicio local, sin exigir Python instalado | Hecho: el instalador incluye Python |

Electron se conserva solo hasta que Tauri haga lo mismo con pruebas. Después se retira.

## Fases

| Fase | Estado | Falta |
|---|---|---|
| 0. Auditoría | Hecho | — |
| 1. Fundación | Hecho, salvo la prueba en el PC del titular | Abrir el instalador en Windows 11 con la RTX 4060 |
| 2. OCR | Parcial | Guardar por separado la lectura original y la corregida; medir con páginas reales |
| 3. Traducción | Parcial | Memoria de traducción con lo aprobado; medir con páginas reales |
| 4. Reconstrucción y rotulado | Parcial | Aviso de reconstrucción con baja confianza |
| 5. Editor | Parcial | Historial de traducciones |
| 6. Modelos | Parcial | Conservar la versión anterior hasta comprobar la nueva |
| 7. Upstream Sync | Parcial: vigila a diario y avisa | Descarga aislada, licencia y hash, vulnerabilidades, pruebas, versión de prueba y propuesta de cambio |
| 8. Actualizador | Programado con Tauri Updater: canales, firmas, descarga reanudable y vuelta atrás ([guía](updates/ACTUALIZADOR.md)) | Clave de firma del titular; publicar con Tauri y retirar Electron |
| 9. Optimización | Parcial | Gestor común de VRAM; medir en la RTX 4060 |
| 10. Distribución | Parcial | Instalador de Tauri, SBOM, exportación CBZ |

## Decisiones

- **Tauri 2.x, no 3.x**: la 3 está en fase alfa.
- **La interfaz solo puede usar nueve órdenes propias** (`build.rs` y `capabilities/main.json`); ninguna de Tauri.
- **SQLite es de Rust** (`storage.rs`): la app abre la base, la copia, la recupera y escribe en ella. El motor Python pide operaciones con nombre
  (`core/storage.py`) por un canal local con contraseña; no escribe SQL. Sin la app (pruebas, herramientas y la versión con Electron mientras
  exista), el motor usa `core/database.py`, con el mismo esquema; una prueba comprueba que no se separen.
- **Cola de trabajos en Rust** (`jobs.rs`): orden, estados, pausa, cancelación e historial en SQLite. Lo que queda a medias al cerrar la app aparece en
  Inicio y se puede reintentar; nunca vuelve a empezar solo.
- **Modelos en Rust**: descargas reanudables con SHA-256 y solo dentro de la carpeta de modelos (`downloads.rs`), y arranque, vigilancia, liberación de
  memoria y cierre de `llama-server` (`model_server.rs`).
- **En Python quedan** detección, OCR, traducción y reconstrucción, y lo que depende de ellas: el catálogo de modelos, qué modelo conviene a cada
  equipo y con qué opciones se arranca. Android comparte ese catálogo.
- **Dos implementaciones mientras exista Electron**: el motor suelto conserva las suyas en Python. Se eliminarán al retirarlo, salvo la base de datos que
  usan las pruebas.
- **Los archivos JSON anteriores no se borran** al importarlos. Desde entonces mandan los datos de SQLite.
- **Una base de datos dañada se recupera sola** de la última copia (`backups/`, cinco como mucho) y la app avisa. La dañada se conserva.
- **Misma carpeta de datos que Electron**: los proyectos existentes aparecen sin moverlos.
