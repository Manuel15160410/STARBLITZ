# Estado del plan del proyecto

Compara el plan del titular con lo que hay en el código. «Hecho» exige una prueba que se pueda repetir. Actualizado el 2026-12-24.

## Base tecnológica

| Pedido | Estado |
|---|---|
| React + TypeScript + Vite | Hecho |
| **Tauri + Rust** | **En curso**: `apps/desktop/src-tauri` abre la interfaz, arranca y vigila el motor, exporta y cierra. Falta empaquetarlo, el instalador y el actualizador |
| **SQLite** | **Falta**: los proyectos son archivos JSON |
| Motor Python como servicio local, sin exigir Python instalado | Hecho en la versión con Electron; falta en el paquete de Tauri |

Electron se conserva solo hasta que Tauri haga lo mismo con pruebas. Después se retira.

## Fases

| Fase | Estado | Falta |
|---|---|---|
| 0. Auditoría | Hecho | — |
| 1. Fundación | En curso | Paquete e instalador de Tauri; SQLite con migración de los proyectos existentes |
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
- **La cola de trabajos y el gestor de modelos siguen en Python**: ya funcionan y tienen pruebas.
- **Misma carpeta de datos que Electron**: los proyectos existentes aparecen sin moverlos.
