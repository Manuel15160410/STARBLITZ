# Upstream Sync Manager (FASE 7): vigilancia de repositorios upstream

Estado: ✅ **herramienta de detección implementada y probada** (`tools/upstream_sync/`, Python stdlib) ·
📐 el **proceso de integración** es manual/CI revisado (los 15 pasos de abajo). Documento de 2026-12-14.

> ## 🔒 Regla de oro
>
> **NUNCA se integra automáticamente nada de upstream.** La herramienta de vigilancia
> (`tools/upstream_sync/sync.py`) **solo detecta y reporta**: no descarga artefactos, no ejecuta
> código de upstream, no toca el código de producción y no hace commit de nada. La incorporación
> de cualquier novedad upstream (release, tag, modelo) exige el **procedimiento manual de 15 pasos**
> de este documento, ejecutado por el titular o por el lead con revisión humana. Nada de esto
> es opcional ni negociable.

## 1. Qué vigila

La matriz vive en [`tools/upstream_sync/repos.json`](../../tools/upstream_sync/repos.json) (única fuente de
verdad del vigilante). Para cada repositorio GitHub consulta: ficha (`/repos/<org>/<name>` →
`license.spdx_id`, `pushed_at`, `archived`), última release (`/releases/latest`) y/o último tag
(`/tags?per_page=1`) según el campo `vigilar`. Para modelos de Hugging Face consulta
`https://huggingface.co/api/models/<repo>` (campo `lastModified` y licencia declarada), **sin token**.

Licencias verificadas en la **auditoría de Fase 0 del 2026-12-14** (registro en
[`docs/LICENCIAS-TERCEROS.md`](../LICENCIAS-TERCEROS.md) y
[`docs/MODELOS-INVESTIGACION.md`](../MODELOS-INVESTIGACION.md)); las licencias de los repos marcados
como verificados se re-confirmaron vía API pública ese día. Son las **declaradas por quien publica**;
no son asesoramiento legal.

| Repositorio upstream | Origen | Se vigila | Licencia SPDX (declarada) | Rol para STARBLITZ |
|---|---|---|---|---|
| [koharu-rs/koharu](https://github.com/koharu-rs/koharu) | GitHub | release + tags | MIT OR Apache-2.0 | Referencia de arquitectura (solo lectura) |
| [dmMaze/BallonsTranslator](https://github.com/dmMaze/BallonsTranslator) | GitHub | release | GPL-3.0 | Solo lectura; nada se redistribuye ni deriva |
| [zyddnys/manga-image-translator](https://github.com/zyddnys/manga-image-translator) | GitHub | release + tags | GPL-3.0 | Pesos del detector comic-textdetector (descarga del usuario) |
| [kha-white/manga-ocr](https://github.com/kha-white/manga-ocr) | GitHub | release + tags | Apache-2.0 | Componente OCR actual |
| [PaddlePaddle/PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) | GitHub | release | Apache-2.0 | OCR multilingüe (base de PP-OCR) |
| [advimman/lama](https://github.com/advimman/lama) | GitHub | release + tags | Apache-2.0 | Inpainting |
| [tencent/Hy-MT3-1.8B](https://huggingface.co/tencent/Hy-MT3-1.8B) | Hugging Face | lastModified | Apache-2.0 | Modelo de traducción: pesos originales |
| [tencent/Hy-MT3-1.8B-GGUF](https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF) | Hugging Face | lastModified | Apache-2.0 | Modelo de traducción: GGUF oficiales |
| [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp) | GitHub | tags | MIT | Motor de inferencia (llama-server, hoy b12017) |
| [RapidAI/RapidOCR](https://github.com/RapidAI/RapidOCR) | GitHub | release + tags | Apache-2.0 | Runtime OCR incluido (APK y escritorio) |
| [ogkalu/comic-text-and-bubble-detector](https://huggingface.co/ogkalu/comic-text-and-bubble-detector) | Hugging Face | lastModified | Apache-2.0 | Detector candidato de texto y globos |

La herramienta compara cada consulta contra `tools/upstream_sync/state.json` (estado conocido) y
reporta como **novedades**: nueva release, nuevo tag, cambio de licencia SPDX (alerta
«LICENCIA CAMBIADA»), repositorio archivado, release/tag conocida que desaparece, y actualización de
`lastModified` en Hugging Face. La primera observación de un repo se registra como **base** sin
marcar novedades (evita falsos positivos al añadirlo a la matriz).

## 2. Frecuencias y cómo ejecutarla

| Canal | Frecuencia | Cómo |
|---|---|---|
| CI programado | **Diaria, 03:17 UTC** (hora poco concurrida; minuto 17 para evitar los picos de las ejecuciones en punto) | [`.github/workflows/upstream-sync.yml`](../../.github/workflows/upstream-sync.yml), cron + `workflow_dispatch` manual |
| Local (lead) | Cuando se quiera, antes de actualizar `state.json` | `python tools/upstream_sync/sync.py --out informe-upstream.md` |

Comandos locales útiles (desde la raíz del repositorio):

```bash
# Ver qué pasaría sin escribir NADA en disco:
python tools/upstream_sync/sync.py --dry-run

# Informe completo y, si te convence lo que reporta, actualizar el estado conocido (explícito):
python tools/upstream_sync/sync.py --out informe-upstream.md --update-state

# Solo unos pocos repos (p. ej. para comprobar la red):
python tools/upstream_sync/sync.py --dry-run --only kha-white/manga-ocr,tencent/Hy-MT3-1.8B-GGUF --max-requests 6
```

El flujo en CI es: checkout → Python 3.12 → restaurar caché ETag → `sync.py --ci --cache-dir
.cache/upstream-sync --out informe-upstream.md` → subir el informe como artifact → **solo si hay
novedades**, crear o actualizar el issue único «**Upstream: novedades detectadas**» (etiqueta
`upstream`). El issue **lista las novedades y enlaza a este documento**; nunca menciona descargar ni
integrar automáticamente: **solo se notifica**. El CI **no** actualiza `state.json` ni hace commit:
tras procesar las novedades, el lead actualiza el estado en local con `--update-state` y lo sube
revisado como cualquier otro archivo.

## 3. Límites de la API y eficiencia

- **GitHub, sin token:** límite anónimo de **60 peticiones/hora** por IP. Con el `GITHUB_TOKEN`
  del repositorio (el workflow se lo pasa): límite autenticado, muy superior. La herramienta no
  pide ningún token de usuario: como mucho usa el `GITHUB_TOKEN` efímero del runner.
- **Hugging Face:** se consulta sin token (endpoint público de modelos).
- **Gasto por ejecución:** hoy la matriz completa cuesta 24 peticiones (8 repos GitHub × 2-3
  endpoints + 3 modelos HF × 1). El tope `--max-requests` (por defecto 40) lo acota: lo no
  consultado queda registrado en el informe como «límite de peticiones», nunca inventado.
- **Caché ETag:** cada respuesta se guarda en `--cache-dir` (por defecto `.cache/upstream-sync/`,
  ignorado por Git) con su cabecera `ETag`. La siguiente ejecución envía `If-None-Match`; si nada
  cambió, la API responde **304 sin cuerpo** y la herramienta reutiliza el cuerpo guardado (el 304
  sí cuenta como petición para la cuota, pero no re-descarga datos).
- **Reintentos:** ante 403/429/5xx y fallos de red, hasta 3 reintentos con backoff de 1 s, 2 s, 4 s.
  Un 403 con cuota agotada (`X-RateLimit-Remaining: 0`) no se reintenta (esperar no consigue cuota).
- **Errores aislados no corrompen el estado:** un repo que falla conserva su entrada previa de
  `state.json` (no se fabrican «cambios de licencia» por un corte de red).
- `User-Agent` propio en todas las peticiones. La herramienta nunca envía credenciales a Hugging Face.

## 4. Canales STABLE / BETA / DEV

Los tres canales de **salida** de STARBLITZ (qué llega a cada tipo de Release) se alimentan así:

| Canal | Qué es | Cómo llega desde upstream |
|---|---|---|
| **STABLE** | Solo versiones **verificadas por el proceso completo**: los 15 pasos cerrados (pruebas, rendimiento, validación humana y aprobación explícita del titular) | El lead incorpora upstream ya validado y se etiqueta `vX.Y.Z`; la Release nace como **PRE-RELEASE** hasta tener pruebas contundentes en hardware real (ver [`docs/DISTRIBUCION-PUBLICA.md`](../DISTRIBUCION-PUBLICA.md) §6) |
| **BETA** | Versiones **probadas** (automatización verde + revisión del lead) pero sin validación humana/hardware completa | Etiqueta con sufijo (p. ej. `vX.Y.Z-beta.1`); Release marcada *prerelease*; nunca contiene upstream sin los pasos 1-12 |
| **DEV** | **Experimentales**: novedades detectadas, aún sin probar | Estado natural de **toda** novedad al ser detectada: solo existe en el informe y en el issue; nada se construye ni se publica con ella |

Mapeo de flujo: **novedad upstream → (detección) DEV → (pasos 1-12 superados) candidata BETA →
(15 pasos + aprobación del titular) STABLE**. Retroceder de canal es siempre posible; saltarse
pasos, nunca.

## 5. Procedimiento de integración (15 pasos, manual)

Lo ejecuta el titular o el lead, **con revisión humana en cada puerta**. La herramienta de vigilancia
cubre únicamente el paso 1.

1. **Detectar.** Novedad del informe/issue (o revisión manual). Se registra la fecha y la fuente.
2. **Descargar.** Manualmente, **solo desde la fuente oficial original** del upstream (GitHub
   Releases/etiqueta o Hugging Face del publicador verificado). Nunca desde espejos ni enlaces de terceros.
3. **Verificar procedencia.** Confirmar repositorio/autor oficial (URL canónica, firma o historial
   de publicaciones) y que la versión descargada es la que el upstream publicó.
4. **Verificar licencia.** Comparar el SPDX vigente con la matriz de arriba y con
   `docs/LICENCIAS-TERCEROS.md`. **Cualquier cambio o ausencia de licencia detiene el proceso**
   hasta re-auditar (alerta «LICENCIA CAMBIADA» del informe).
5. **Hashes.** Calcular SHA-256 de cada archivo descargado y compararlo con el publicado por el
   upstream (o con una segunda descarga independiente si no publica hashes).
6. **Analizar cambios.** Leer changelog/diff entre la versión conocida y la nueva: API rota,
   comportamiento nuevo, cambios de pesos, advertencias del autor.
7. **Dependencias.** Identificar dependencias nuevas o cambiadas y sus licencias (y su peso, si
   afectan al APK/instalador).
8. **Pruebas de compatibilidad.** Integrar en una rama de trabajo y ejecutar las pruebas
   automáticas (`ci.yml`: motor, paridad, interfaz, E2E).
9. **Pruebas de seguridad.** Revisar binarios/pesos (origen, tamaño esperado, sin ejecución
   arbitraria), escaneo de dependencias y confirmación de que nada añade redes ni permisos inesperados.
10. **Rendimiento.** Medir en el PC de referencia (tiempo, RAM/VRAM) y, si afecta al móvil, en el
    Redmi Note 8 Pro (tiempo/página, RAM, batería, temperatura). Sin simulaciones de hardware.
11. **Construir prueba.** Generar el artefacto de prueba (APK/instalador) con el upstream nuevo.
12. **Validar.** Pruebas automáticas verdes + capítulo real de punta a punta con modelos reales +
    revisión humana (calidad de OCR/traducción sobre el corpus propio).
13. **Registrar procedencia.** Actualizar `docs/LICENCIAS-TERCEROS.md` (y la matriz de arriba si
    cambió la licencia o la versión de referencia), con fecha y fuente.
14. **Aprobar.** Decisión explícita del titular (o del lead si el titular lo delegó), registrada en
    la conversación/issue. Sin aprobación no hay paso 15.
15. **Incorporar → release.** Commit y PR revisados a `main` (los hace el lead; nunca un flujo
    automático) y, si procede, etiqueta → `release.yml` crea el **borrador** de Release que el
    titular publica a mano, como PRE-RELEASE según la política vigente.

## 6. Qué NO hace la herramienta (por diseño)

- No descarga artefactos, pesos ni binarios de upstream (solo consulta metadatos de las API).
- No ejecuta código de upstream ni de terceros.
- No modifica código de producción, workflows ni documentación: **solo** escribe el informe
  (`--out`), `state.json` (`--update-state`, siempre explícito) y la caché ETag (`--cache-dir`).
- No hace commit, push ni PR; no abre ni cierra issues ella misma (los abre el workflow, con el
  token del repositorio, solo si el informe trae novedades).
- No integra nada «en segundo plano»: no existe ningún camino automático de upstream a `main`.

## 7. Referencias

- [`docs/DISTRIBUCION-PUBLICA.md`](../DISTRIBUCION-PUBLICA.md) — política de releases, firma y PRE-RELEASE.
- [`docs/LICENCIAS-TERCEROS.md`](../LICENCIAS-TERCEROS.md) — registro de procedencia y licencias.
- [`docs/MODELOS.md`](../MODELOS.md) y [`docs/MODELOS-INVESTIGACION.md`](../MODELOS-INVESTIGACION.md) — catálogo e investigación de modelos.
- [`.github/workflows/upstream-sync.yml`](../../.github/workflows/upstream-sync.yml) — vigilancia programada.
- [`tools/upstream_sync/`](../../tools/upstream_sync/) — matriz (`repos.json`), herramienta (`sync.py`) y estado (`state.json`).
