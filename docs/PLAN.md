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
| 1. Fundación | En curso | Cola de trabajos y gestor de modelos en Rust; abrir el instalador en el PC del titular |
| 2. OCR | Parcial | Guardar por separado la lectura original y la corregida; medir con páginas reales |
| 3. Traducción | Parcial | Memoria de traducción con lo aprobado; medir con páginas reales |
| 4. Reconstrucción y rotulado | Parcial | Aviso de reconstrucción con baja confianza |
| 5. Editor | Parcial | Historial de traducciones |
| 6. Modelos | Parcial | Conservar la versión anterior hasta comprobar la nueva |
| 7. Upstream Sync | Parcial: vigila a diario y avisa | Descarga aislada, licencia y hash, vulnerabilidades, pruebas, versión de prueba y propuesta de cambio |
| 8. Actualizador | Parcial: firma y SHA-256 en Electron, sin clave configurada | Tauri Updater, canales, comprobación tras actualizar y recuperación |
| 9. Optimización | Parcial | Gestor común de VRAM; medir en la RTX 4060 |
| 10. Distribución | Parcial | Instalador de Tauri, SBOM, exportación CBZ |

## Decisiones

- **Tauri 2.x, no 3.x**: la 3 está en fase alfa.
- **La interfaz solo puede usar ocho órdenes propias** (`build.rs` y `capabilities/main.json`); ninguna de Tauri.
- **SQLite es de Rust** (`storage.rs`): la app abre la base, la copia, la recupera y escribe en ella. El motor Python pide operaciones con nombre
  (`core/storage.py`) por un canal local con contraseña; no escribe SQL. Sin la app (pruebas, herramientas y la versión con Electron mientras
  exista), el motor usa `core/database.py`, con el mismo esquema; una prueba comprueba que no se separen.
- **Lo que el plan asigna a Rust pasa a Rust.** Siguientes: cola de trabajos y gestor de modelos. En Python quedan detección, OCR, traducción y
  reconstrucción.
- **Los archivos JSON anteriores no se borran** al importarlos. Desde entonces mandan los datos de SQLite.
- **Una base de datos dañada se recupera sola** de la última copia (`backups/`, cinco como mucho) y la app avisa. La dañada se conserva.
- **Misma carpeta de datos que Electron**: los proyectos existentes aparecen sin moverlos.
