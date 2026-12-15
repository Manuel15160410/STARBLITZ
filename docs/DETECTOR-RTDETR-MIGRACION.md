# Migración del detector: comic-text-detector → RT-DETRv2 (plan de integración)

> Plan producido en la Fase 0/2 de auditoría (14-dic-2026) y verificado contra el código del motor y las fuentes upstream. Estado: PLAN APROBADO, sin implementar. El clásico sigue siendo el «default»; nada se retira con este cambio. Licencias: clásico GPL-3.0 (upstream eliminado), RT-DETRv2 Apache-2.0 con procedencia verificada (sha256 = LFS oids de Hugging Face).

---

# Plan de integración: sustituir el detector clásico de STARBLITZ por RT-DETRv2 (`ogkalu/comic-text-and-bubble-detector`)

**Alcance**: diseño solamente; no se ha modificado ningún archivo. Toda afirmación lleva su ruta local o URL. Fecha de verificación: 14-dic-2026.

**Veredicto previo**: la integración es viable con un adaptador de postprocesado nuevo y sin tocar el motor clásico, porque (a) el pipeline ya tiene un mecanismo de selección de detector (`"default" | "manga-det"`), (b) ya existe un precedente interno (`manga_det.py`) de un detector que solo da cajas/líneas y sintetiza máscara con Otsu, y (c) el contrato ONNX de RT-DETRv2 está documentado en el código de inferencia de comic-translate. La pieza nueva de mayor riesgo es la **máscara de píxeles para inpainting**, que el clásico da y RT-DETRv2 no.

---

## 1. Mapa del flujo actual (qué toca el detector y qué consume su salida)

### 1.1 Núcleo del detector clásico
| Pieza | Archivo | Detalle verificado |
|---|---|---|
| Detector de texto | `engine/starblitz_engine/vision/detector.py` | Clase `TextDetector` (:43). Un solo ONNX con **tres cabezas** separadas por forma de salida (`_split_outputs`, :196-207): YOLO de bloques (ndim=3), máscara U-Net (ndim=4, shape[1]==1) y mapa DBNet de líneas (ndim=4, shape[1]==2). |
| Constantes | `detector.py` :19-25 | `INPUT_SIZE=1024`, `CONF_THRESH=0.4`, `NMS_THRESH=0.35`, `LINE_BIN_THRESH=0.3`, `LINE_SCORE_THRESH=0.6`, `UNCLIP_RATIO=1.5`, `MASK_THRESH=0.3`. |
| Preprocesado | `detector.py` `_letterbox` :183-193 | Letterbox RGB a 1024², padding negro, tensor float32 `/255`, CHW+batch. |
| Postprocesado bloques | `_yolo_postprocess` :228-243 | conf = obj×cls, umbral 0.4, NMS propio (:210-225) 0.35, `/ratio`, clip. |
| Postprocesado líneas | `_db_lines` :246-272 | Binariza 0.3, contornos, score medio ≥0.6, unclip 1.5 → cuadriláteros (4,2) `int32`. |
| Máscara | `detect()` :75 | `prob > 0.3` → `uint8 0/255` **a resolución original**. |
| Agrupación en bloques | `_group` :338-388 | Asigna líneas a bloques; huérfanas → párrafos (`_cluster_lines` :302); `vertical` por geometría (:362-366); `line_size` = mediana del grosor (:367); `lang_hint` de las 2 clases YOLO = `("eng","ja")` (:44, :340). |
| Páginas alargadas (webtoon) | `tile_spans` :99-121 + `_merge_parts` :164-176 | Trocea si aspecto >1,6 (tramo = 1,4× lado corto, solape 40 %); dedupe por contención 0,7 entre tramos. |

### 1.2 Punto de integración del pipeline
| Pieza | Archivo | Detalle |
|---|---|---|
| Selección de detector | `engine/starblitz_engine/pipeline/processor.py` :71, :99-111 | `self._detector_kind = settings.value.processing.detector`; `detector()` instancia `TextDetector(models.path("text-detector","comictextdetector.onnx"))` o `MangaLineDetector(models.path("text-detector-manga","manga_det.onnx"))`, con `ModelMissingError` si no instalado. `refresh_settings` (:85-97) invalida la caché al cambiar. |
| Ajuste | `engine/starblitz_engine/core/settings.py` :75-76 | `detector: Literal["default","manga-det"] = "default"` (etiquetado EXPERIMENTAL). |
| Sesión ONNX | `engine/starblitz_engine/core/onnx.py` :24-70 | Cadena CUDA → DirectML (`performance_preference: high_performance`) → CPU; DirectML exige `enable_mem_pattern=False` + `ORT_SEQUENTIAL` (:56-59); fallback CPU si el provider GPU falla (:63-68); `denormal-as-zero` para el clásico (:42-47). **Reutilizable tal cual para RT-DETRv2.** |

### 1.3 Consumo de la salida `(blocks, mask)`
1. **Análisis** — `processor.analyze_page` :366-414: `blocks, mask = detector().detect(img)`; `detect_panels` + `reading_order` (`vision/layout.py`, solo usa bboxes); OCR con `engine.recognize(img, block, mask)` (:377, contrato en `vision/ocr/base.py` :25); **la máscara se persiste** con `write_png(mask_path, mask)` (:404).
2. **Regiones** — `_make_region` :416-452: `find_bubble_exclusive(img, mask, block, others)`; `text_ring_stats`/`text_tone` (usan máscara, `vision/bubbles.py` :28-97); `Region(lines=block.lines, vertical, line_size, …)` :447. La asociación texto↔globo es **clásica y determinista** (segmentación de fondo, `vision/bubbles.py`), no neuronal: RT-DETRv2 no la sustituye.
3. **Idioma** — `processor._detect_language` :330-363 → `vision/langid.py` `guess_from_blocks` :100-129, que pondera `b.lang_hint` ("ja"/"eng") y `b.vertical`; el OCR confirma por escritura (:127). Con RT-DETRv2 el `lang_hint` pasará a "unknown" y pesará solo `vertical` + OCR (degradación parcial, ver §3).
4. **Re-OCR manual** — `processor.reocr_region` :454-487: `_split_lines(img, mask, bbox, vertical)` sobre la máscara persistida.
5. **Limpieza/inpainting** — `processor.clean_page` :525-553: lee la máscara del disco, `EraseTarget(bbox, lines, line_size, bubble_polygon, fill, uniform)` :533-536, `Inpainter.erase(img, mask, targets)` → `render/inpaint.py`: `_region_mask` :132-161 usa `t.lines` (fillPoly + dilate `reach=line_size*0.6`) como **zona permitida** y, si la máscara dentro del bbox cubre <5 %, **cae a los polígonos de línea** (:157-158: «la segmentación falló: se usan los polígonos de línea»). Relleno plano con grano de papel (:97-103), LaMa 512² (:49-61), `cv2.inpaint` TELEA como último recurso (:126-127).

### 1.4 Benches existentes
- `tools/bench/detector_ab.py`: **solo tiempo**, intercalado y con orden alterno (:30-38), mínimo de reps, CPU forzada (:24); los dos detectores están **hardcodeados** a `TextDetector` y `MangaLineDetector` (:17-18, :24).
- `tools/bench/manga_det_compare.py`: patrón de comparación de calidad: emparejamiento voraz de líneas por IoU ≥ 0,5 (:35-50), nº de líneas/bloques y `mask_iou` (:70-75).
- `tools/bench/corpus_eval.py`: evalúa el **pipeline completo** contra la API real del motor (FastAPI en proceso), con cronómetros por etapa (detección, viñetas, OCR, globos, traducción, reconstrucción) y muestreo RAM/CPU; admite `--detector` (:7, :18-19 del docstring).

---

## 2. Contrato de E/S: clásico vs RT-DETRv2

### 2.1 Lo verificado del candidato en Hugging Face
- Árbol del repo (`https://huggingface.co/api/models/ogkalu/comic-text-and-bubble-detector/tree/main`): `detector.onnx` **168.481.531 B** (LFS oid `065744e9…`), `detector_int8.onnx` **43.838.857 B** (`1d617ca3…`), `detector-v4-s_int8.onnx` **11.120.765 B** (`5fe9e4f5…`), `model.safetensors` 171.5 MB, `config.json`, `preprocessor_config.json`, `README.md` (396 B). **No hay variante fp16 en el repo** (corrección al enunciado: solo fp32 + dos int8).
- Card (`https://huggingface.co/ogkalu/comic-text-and-bubble-detector/raw/main/README.md`): `license: apache-2.0`; RT-DETR-v2 **r50vd** fine-tuned sobre ~11 k imágenes manga/webtoon/manhua/cómic occidental; tamaño de entrenamiento **640** (resize, no crop); webtoons partidos en vertical; clases **0: bubble, 1: text_bubble, 2: text_free**.
- `config.json`: `RTDetrV2ForObjectDetection`, backbone ResNet (stages 2-4), `num_queries: 300`, `decoder_layers: 6`, `use_focal_loss: true`, `torch_dtype: float32`, transformers 4.49.0.
- `preprocessor_config.json`: `RTDetrImageProcessor`, 640×640, `do_rescale` 1/255, **`do_normalize: false`** (declara mean/std ImageNet pero NO los aplica), resample bilinear.

### 2.2 Lo verificado del código de inferencia upstream (comic-translate, Apache-2.0)
Cadena: `pipeline/block_detection.py` → `modules/detection/processor.py` (`TextBlockDetector`, por defecto `'RT-DETR-v2'`) → `modules/detection/factory.py` → **`modules/detection/rtdetr_v2_onnx.py`** (`RTDetrV2ONNXDetection`). Fuentes: `https://raw.githubusercontent.com/ogkalu2/comic-translate/main/modules/detection/rtdetr_v2_onnx.py` (y `base.py`, `factory.py`, `utils/slicer.py`, `utils/download.py`).

- Preprocesado: resize directo (PIL) a **640×640** — distorsiona el aspecto, sin letterbox —, `/255.0`, RGB→NCHW float32. Sin normalización ImageNet (coherente con `do_normalize:false`).
- Entradas ONNX: `"images"` (1,3,640,640) y `"orig_target_sizes"` (1,2) `int64` = [w,h] original.
- Salidas ONNX: `labels, boxes, scores = outputs[:3]`; las cajas llegan **ya reescaladas a XYXY en píxeles absolutos** del tamaño original (el export hace el rescale con `orig_target_sizes`). **No hay decodificación CXCYWH ni NMS** en el código (DETR emite una caja por objeto).
- Umbral de confianza: `0.3`. Clase 0 → globo; 1/2 → texto.
- Webtoon: `ImageSlicer` — corta si h/w > 3,5; trozo alto = 3,0× ancho; solape vertical 20 %; dedupe: contención ≥0,85 → queda la mayor; IoU ≥0,5 → duplicado, queda la mayor; merge entre trozos con solape horizontal >0,2, `size_ratio` >0,3 y unión limitada a 3× área.
- comic-translate usa por defecto **`detector-v4-s_int8.onnx`** (la variante S de ~10 M parámetros), no la R50: `ModelID.RTDETR_INT8_ONNX` en `modules/utils/download.py`.
- Procedencia verificable: los sha256 que comic-translate declara (`065744e9…` para `detector.onnx`, `5fe9e4f5…` para `detector-v4-s_int8.onnx`, `modules/utils/download.py`) **coinciden con los LFS oids del árbol de HF** — sirve para poblar `registry.py` con verificación de integridad desde el día 1.

### 2.3 Tabla comparativa del contrato
| Aspecto | Clásico (`comictextdetector.onnx`) | RT-DETRv2 (`detector.onnx` / int8) |
|---|---|---|
| Entrada | 1× (1,3,1024,1024) float32, letterbox, RGB, /255 (`detector.py` :183-193) | 2× `"images"` (1,3,640,640) + `"orig_target_sizes"` (1,2) int64; resize directo, /255 (upstream `rtdetr_v2_onnx.py`) |
| Salida 1: bloques | YOLO [N, 5+2]: obj + 2 clases **eng/ja** (`_yolo_postprocess`) | `labels`/`scores`/`boxes` de 300 queries; clases **bubble/text_bubble/text_free**; cajas XYXY absolutas |
| Salida 2: líneas | Mapa DBNet 2 canales → cuadriláteros (4,2) (`_db_lines`) | **No existe** — compensar (§3) |
| Salida 3: máscara | U-Net 1 canal (prob por píxel a resolución original) | **No existe** — compensar (§3) |
| NMS | Sí, IoU 0,35 (`_nms`) | No (DETR); solo dedupe tras slicing (upstream `slicer.py`) |
| Umbral | conf 0,4 (bloques), 0,6 (líneas) | 0,3 (upstream `initialize`) |
| Tiling | Propio: aspecto >1,6, tramo 1,4×, solape 40 % (`tile_spans`) | Upstream: h/w >3,5, trozo 3,0×, solape 20 % (`ImageSlicer`); STARBLITZ puede reutilizar su propio `tile_spans` |
| Globos | No los da (los hace `bubbles.py` clásico) | **Sí** da cajas de globos (clase 0) — señal nueva, útil como prior/validación de `find_bubble_exclusive`, no como sustitución |
| Idioma por bloque | Sí (eng/ja) | No |
| Máscara píxel | Sí | No |

---

## 3. Qué se pierde y cómo compensarlo

**Lo que RT-DETRv2 no da** (respeto a lo que consume el pipeline, §1.3):
1. **Máscara de píxeles de texto** — la consumen OCR (`recognize(img, block, mask)`), `bubbles.py` (`paper_stats`, `text_tone`), y sobre todo inpainting (`_region_mask`, `clean_page`). **Crítica.**
2. **Polígonos de línea (cuadriláteros)** — consumidos por `Region.lines`, `vertical`, `line_size`, OCR por línea (`warp_line` en `ocr/base.py` :49-57) y la red de seguridad de `_region_mask` (:157-158). **Crítica.**
3. **lang_hint eng/ja por bloque** — usada por `langid.guess_from_blocks`. Menor: el OCR confirma por escritura (`processor.py` :352-354) y `vertical` sigue disponible; impacto esperado solo en la primera pasada sin OCR.

**Compensación propuesta** (opciones ordenadas, con precedentes reales):

- **A. Máscara por recorte + umbral de tinta (Otsu local) — RECOMENDADA.** Es exactamente lo que ya hace `manga_det.py` porque su modelo tampoco da máscara: `line_mask` (`vision/manga_det.py` :217-242) hace Otsu dentro de cada polígono, elige la clase minoritaria (los trazos), dilata `MASK_DILATE=2` px y compone la máscara global. Para RT-DETRv2: mismo algoritmo pero dentro de cada **caja** de texto (clase 1/2), con los contornos de tinta del recorte como base de la máscara. La máscara de página se construye como hoy: `np.zeros(h,w)` + máximo acumulado por caja. Reutilización casi literal de código probado en el corpus (`manga_det.py` cita mediciones del 2026-11-09/10).
- **B. Líneas sintéticas.** Dos opciones documentadas:
  - *Interna*: descomponer la caja en líneas con el mismo Otsu de A (componentes conexas de tinta → minAreaRect → cuadriláteros → `_cluster_lines`, ya existente en `detector.py` :302-335 y reutilizada por `manga_det.py`). Da `lines`, `vertical` y `line_size` de una sola pasada.
  - *Upstream*: comic-translate tiene `modules/detection/heuristic_lines.py` (`annotate_blocks_with_heuristic_lines`, invocado en `modules/detection/base.py::create_text_blocks`) que añade líneas heurísticas a las cajas; es una referencia documentada, aunque habría que portarla (no la he leído → NO VERIFICADO el detalle).
- **C. Globos como señal adicional (no sustitución).** Las cajas clase 0 pueden validar/priorizar `find_bubble_exclusive` (p. ej., si una caja de texto clase 1 cae dentro de una caja de globo, exigir globo; si es clase 2 `text_free`, saltarse la búsqueda de globo) — pero el método clásico de `bubbles.py` sigue siendo quien produce el polígono real y el color de fondo. Esto es una mejora opcional post-migración, no un requisito.
- **D. Sin segmentación neuronal.** RT-DETRv2 es puro DETR de cajas; no tiene cabeza de segmentación ni hay mask-head en el repo. Si A/B demostrara que la máscara Otsu empeora el inpainting vs la U-Net clásica, el plan de retirada del clásico se pospone (criterio en §4, paso 6).

---

## 4. Plan de migración en pasos pequeños y verificables

> Principio: **nada se borra**; el clásico (`TextDetector`) sigue siendo el default hasta el paso 7.

**Paso 0 — Formalizar el benchmark de calidad (solo tools).**
- Añadir a `tools/bench/detector_ab.py` (o nuevo `tools/bench/detector_ab2.py`) la posibilidad de comparar N detectores arbitrarios mediante una factoría (hoy están hardcodeados en :17-18, :24) y métricas de calidad tipo `manga_det_compare.py` (IoU de cajas contra referencia, no solo tiempo).
- *Criterio de aceptación*: con `--detectors default,manga-det` reproduce los números actuales del clásico sin cambios de regresión; el JSON de salida incluye mediana/min por página y por etapa.

**Paso 1 — Registro del modelo.**
- Nueva `ModelSpec` en `engine/starblitz_engine/models/registry.py` (id propuesto `text-detector-rtdetr`), con las URLs de HF y los **sha256 verificados** del árbol: `detector_int8.onnx` `1d617ca3…` (41,8 MB, R50 int8) y/o `detector-v4-s_int8.onnx` `5fe9e4f5…` (10,6 MB, S int8). `required=False`, `license="Apache-2.0"`, `homepage` = URL de HF. La descarga SHA-256 ya la soporta `ModelFile`.
- *Criterio de aceptación*: `models.is_installed("text-detector-rtdetr")` y `models.path(...)` funcionan; un corrupto por byte falla la verificación.

**Paso 2 — Adaptador de inferencia (sin tocar el clásico).**
- Nuevo `engine/starblitz_engine/vision/rtdetr.py` con clase `RtdetrTextDetector` que implemente **la misma interfaz que `TextDetector.detect`**: `(img_bgr) -> (list[DetectedBlock], np.ndarray máscara uint8 0/255)`.
  - Preprocesado upstream: resize a 640² + `/255` + `orig_target_sizes` (documentado en §2.2). Preferir letterbox+pad si el resize-distorsión penaliza en las páginas de prueba (A/B lo decidirá); ambos son compatibles con `orig_target_sizes`.
  - Postprocesado nuevo: umbral 0,3, split por clase (0=globo, 1/2=texto), **sin NMS**; dedupe estilo `_dedupe_across` reutilizando `tile_spans` propio para webtoons (no portar `ImageSlicer`).
  - Compensación: máscara Otsu por caja (§3-A, reutilizando `line_mask` de `manga_det.py`) y líneas sintéticas (§3-B) → `DetectedBlock(bbox, lines, vertical, confidence, line_size, lang_hint="unknown")`.
  - Sesión vía `create_session` existente (`core/onnx.py`) para DirectML/CPU idéntico al resto del motor.
- *Criterio de aceptación*: sobre 5-10 páginas variadas (manga, webtoon largo, cómic occidental) devuelve bloques con `lines` no vacíos y máscara con área >0 en cada caja; `detect_panels`/`reading_order`/OCR se ejecutan sin error con esos bloques.

**Paso 3 — Flag de selección.**
- Extender `ProcessingSettings.detector` (`core/settings.py` :76) a `Literal["default","manga-det","rtdetr"]`, y añadir la rama en `processor.detector()` (`processor.py` :99-111) con su `ModelMissingError`. El TypeScript/UI solo necesita el nuevo valor en el enum compartido.
- *Criterio de aceptación*: cambiar el ajuste en caliente (via `refresh_settings` :85-97) reconstruye el detector; con `rtdetr` y modelo ausente, el error de UI es el estándar "modelo no instalado".

**Paso 4 — A/B de tiempo con `tools/bench/detector_ab.py`.**
- Runt `default` vs `rtdetr` (ambas variantes: `detector_int8` y `detector-v4-s_int8`) sobre páginas de prueba (`tools/bench/make_bench_pages.py` genera páginas) en CPU y en DirectML.
- *Criterio de aceptación*: informe JSON con mediana/min por detector y ratio; decisivo para elegir variante. Referencia de partida: el clásico tarda ~1,9 s/inferencia en CPU con denormal-as-zero (`core/onnx.py` :42-45).

**Paso 5 — A/B de calidad sobre corpus real.**
- Usar `tools/bench/corpus_eval.py --detector rtdetr` (pipeline completo: OCR, globos, traducción, reconstrucción con cronómetros por etapa) y comparar contra `--detector default` con `report_md.py`/`corpus_compare.py`.
- Métricas concretas:
  1. **Cobertura de globos vs capa de texto del PDF** (ground truth barato cuando el PDF lleva capa de texto: fracción de spans del PDF dentro de alguna caja/región detectada; falsos positivos = cajas sin span).
  2. **Cobertura de líneas OCR**: nº de lecturas no vacías y `ocr_confidence` media por página.
  3. **Caja-vs-máscara para inpainting**: para cada región, ratio de píxeles de tinta dentro de la máscara sintética vs `lines_mask` del fallback (`inpaint.py` :157-158) y vs la máscara del clásico como referencia; nº de veces que `_region_mask` activa el fallback (<5 % de cobertura :157).
  4. Métrica de emparejamiento de bloques IoU≥0,5 entre detectores (patrón de `manga_det_compare.py` :35-50).
- *Criterio de aceptación*: informe MD con las 4 métricas en ≥2 capítulos reales (1 manga JP + 1 cómic occidental, con webtoon si existe).

**Paso 6 — Decisión de promoción (gate).**
- *Criterio para que `rtdetr` pase a default*: cobertura de texto no inferior al clásico (±2 %) en ambos idiomas de prueba; `ocr_empty` no mayor; inpainting con nº de revisiones manuales no mayor (fallback `_region_mask` activado en < del mismo umbral que el clásico); latencia por página ≤ clásico en el hardware de referencia; DirectML sin regresión (VRAM, §5). Si falla el criterio de inpainting pero el resto pasa, mantener el clásico solo para la máscara sería una tercera variante híbrida (cajas RT-DETR + máscara U-Net clásica) — se deja como opción documentada, no como plan por defecto.

**Paso 7 — Retirada (futuro, fuera de este plan).**
- Solo tras varios ciclos sin regresión: mover `text-detector` a `required=False`/deprecado en `registry.py` :50-66, avisar a usuarios instalados y eliminar el aviso de licencia GPL-3.0 del sobre. **Nunca en el mismo PR que la introducción.**

---

## 5. Riesgos y costes

| Riesgo | Análisis | Mitigación |
|---|---|---|
| **VRAM/latencia** | `detector.onnx` fp32 (~168 MB pesos, ~42 M params r50vd) es mayor que el clásico (~94,7 MB, `registry.py` :63). En DirectML, RT-DETR (transformer con deformable attention) suele ser más pesado que el YOLOv5+DBNet+U-Net clásico; en CPU, comic-translate ajusta `intra_op_num_threads=4` + secuencial (upstream `rtdetr_v2_onnx.py`). La variante **S int8 (10,6 MB)** es la apuesta de comic-translate como default por una razón. | A/B paso 4 antes de decidir variante; empezar por `detector-v4-s_int8.onnx`; mantener `create_session` con fallback CPU. Cifras exactas de VRAM/latencia: **NO VERIFICADO** (no hay benchmark publicado; se miden en paso 4). |
| **Máscara peor para inpainting** | El Otsu por caja (§3-A) no separa furigana/tramas tan bien como la U-Net; `_region_mask` ya tiene red de seguridad con polígonos (:157-158) y absorción de residuos (:186-211), lo que reduce el riesgo. | Métrica 3 del paso 5; criterio duro en paso 6; opción híbrida documentada. |
| **Licencia de los pesos** | La card declara **apache-2.0** (HF README) y el repo upstream comic-translate es Apache-2.0 (LICENSE de 11.324 B en la raíz, consistente; contenido exacto no leído → matiz en §6). El clásico es GPL-3.0 y su repo upstream está eliminado (404, dato del enunciado; STARBLITZ baja el binario desde manga-image-translator beta-0.3, `registry.py` :61). | Registro Apache-2.0 en `registry.py`; conservar hashes; **procedencia**: los sha256 declarados por comic-translate coinciden con los LFS oids de HF (verificado §2.2). |
| **Licencia/origen de los exports int8** | Los ONNX int8 (y la S) los exportó **ogkalu** (tercero); HF no publica qué calibración ni qué toolkit usó, y `model.safetensors` es el punto de partida visible. La licencia de la card cubre el repo, pero la fidelidad int8 vs fp32 no está documentada. | Validar int8 contra fp32 en el paso 5 (misma página, diff de cajas); si la S int8 se queda corta, probar `detector_int8.onnx` (R50 int8) antes que el fp32. |
| **Procedencia de datos de entrenamiento** | La card dice "~11k imágenes manga/webtoon/manhua/western" sin citar datasets concretos (¿Manga109? ¿scrapes?). No consta licencia de los datos. | Declararlo en la model card interna de STARBLITZ; asumir solo uso Apache-2.0 de los pesos tal cual. |
| **Resize a 640² distorsiona** | El código upstream hace resize directo (no letterbox) — en dobles páginas anchas el texto se aplasta. | A/B letterbox vs resize en paso 2 (ambos caben en el mismo contrato con `orig_target_sizes`). |
| **lang_hint "unknown"** | `langid.guess_from_blocks` pierde la pista eng/ja del detector; con texto vertical sigue pesando "ja" (:116-117) y el OCR confirma (:352-354). Riesgo bajo, mayor para bloque con texto latino vertical. | Medir en paso 5 la tasa de `detected_lang` erróneo; si sube, dar `lang_hint` heurístico por aspecto/escritura de los crops (OCR ya disponible). |
| **Cajas de globos solapadas con el método propio** | La clase 0 puede contradecir a `find_bubble_exclusive`; usarla como sustitución rompería el diseño determinista. | Uso opcional tipo validación (§3-C) tras estabilizar los pasos 2-6. |

---

## 6. NO VERIFICADO

1. **Formas exactas de los tensores del ONNX real** (`detector.onnx`, `detector_int8.onnx`, `detector-v4-s_int8.onnx`): no he descargado los binarios; los nombres `images`/`orig_target_sizes` y salidas `labels/boxes/scores` vienen del **código upstream** (`rtdetr_v2_onnx.py`), no de inspeccionar el modelo. Si el export fuese estático (batch fijo, sin entrada `orig_target_sizes`), el adaptador del paso 2 cambia.
2. **Compatibilidad de los int8 con DirectML EP**: el motor actual solo confirma DirectML para el clásico (`core/onnx.py`); no hay evidencia de que las exportaciones int8 de ogkalu corran bien bajo `DmlExecutionProvider`. Se prueba en paso 4.
3. **Rendimiento (latencia/VRAM) de RT-DETRv2 en hardware objetivo**: sin medir (comic-translate no publica cifras en los archivos leídos).
4. **Contenido exacto del LICENSE de comic-translate** (11.324 B en la raíz del repo; consistente con Apache-2.0 pero no leído byte a byte) y de la licencia de `model.safetensors` fuera de la metadata de la card.
5. **Datasets de entrenamiento y su licencia** (la card no los cita).
6. **Diferencia de calidad fp32 vs int8, y R50 vs S** en páginas de STARBLITZ: pendiente del A/B del paso 5.
7. **`modules/detection/heuristic_lines.py`** (upstream): existente en el árbol de GitHub, pero no leído; su algoritmo exacto de líneas heurísticas queda como referencia sin verificar.
8. **Uso que hace comic-translate de la máscara para inpainting** (`pipeline/inpainting.py`, 46 KB): no leído; si STARBLITZ quisiera otra técnica de máscara, ahí hay material sin examinar.
9. **Herramientas restantes de `tools/bench/`** (`make_bench_pages.py`, `report_md.py`, `corpus_compare.py`, `compare_versions.py`, `run_matrix.py`): listadas pero no leídas en detalle; el plan asume que `report_md.py`/`corpus_compare.py` consumen el JSON de `corpus_eval.py` (a confirmar al implementar el paso 5).
10. **UI/TypeScript**: no inspeccioné el frontend; el enum del ajuste `detector` seguramente vive también en el esquema compartido TS (el comentario de `processor.py` :49 menciona «esquema compartido con TypeScript») — hay que localizarlo al implementar el paso 3.

---

## 7. Estado de implementación (2026-12-15, detector-impl)

Alcance ejecutado: **pasos 0 (infra, sin ejecución), 1, 2 y 3**. Pasos 4–7 NO ejecutados. Sin commit (pendiente de revisión del lead). El detector clásico sigue siendo el default y no se tocó su comportamiento.

### Paso 0 — Bench generalizado (sin ejecutar benchmarks)
- `tools/bench/detector_ab.py` reescrito: N detectores vía `--detectors default,manga-det,rtdetr`, factoría `DETECTORS`, intercalado con orden alterno y mínimo de N repeticiones (como antes), y **métricas de calidad** contra un detector de referencia (`--reference`, por defecto el primero): emparejamiento voraz de cajas por IoU ≥ 0,5 (patrón de `manga_det_compare.py`), precisión/cobertura aproximada e IoU de máscara por página. JSON de salida con mediana/min por detector y bloque de calidad.
- Rutas de pesos: `--model nombre=ruta` o `~/models/<archivo>` por defecto.
- **Verificado**: `--help` OK, import del módulo OK. **No ejecutado** contra pesos reales (no hay modelos descargados; ver paso 4). `tools/bench/corpus_eval.py` ahora acepta `--detector rtdetr` (queda listo para el paso 5).

### Paso 1 — Registro del modelo (hecho, con matiz en hashes)
- Nuevos specs en `engine/starblitz_engine/models/registry.py` (todos `required=False`, `license="Apache-2.0"`, `homepage` = HF):
  - `text-detector-rtdetr` → `detector-v4-s_int8.onnx` (10,6 MB, la variante por defecto de comic-translate). **SHA-256 verificado**: `5fe9e4f576e49d4e7e8b0e029d6d3cdc252abd4694113e1cae120e62c931ea79`.
  - `text-detector-rtdetr-r50` → `detector_int8.onnx` (41,8 MB, R50 int8). **SHA-256**: `b5022ad46416b6fe4f88b0cc082cfd2ff5b1cfc624088c2f19879485493f5913` (ver discrepancia abajo).
  - `text-detector-rtdetr-fp32` → `detector.onnx` (160,7 MB). **SHA-256**: `065744e91c0594ad8663aa8b870ce3fb27222942eded5a3cc388ce23421bd195`.
- Los tres hashes son los **LFS oids** (= sha256 del blob) del árbol `https://huggingface.co/api/models/ogkalu/comic-text-and-bubble-detector/tree/main`, consultado el 2026-12-15 (el documento solo trae prefijos truncados; **no se inventó ningún valor**).
- **Discrepancia detectada en el doc**: el prefijo `1d617ca3…` asignado en §2.2/§4-paso-1 a `detector_int8.onnx` coincide con el **xetHash** del archivo, **no** con su sha256/LFS oid (`b5022ad4…`). Los otros dos prefijos del doc sí coinciden con los LFS oids (`065744e9…`, `5fe9e4f5…`). Se registró el LFS oid (lo que verifica `sha256_file` al descargar) y queda pendiente la decisión del lead.
- Sincronizado `apps/mobile/src/engine/models/vision-registry.json` con `tools/export_vision_registry.py` (el test `engine/tests/test_vision_registry_export.py` lo exige) y actualizada la lista de ids esperada en `apps/mobile/test/unit/models.test.ts`. Aviso: la app móvil **no** implementa RT-DETRv2 (no hay inferencia TS); los modelos aparecen en su registro pero son inutilizables allí — ver «Pendiente».

### Paso 2 — Adaptador `engine/starblitz_engine/vision/rtdetr.py` (hecho)
- `RtdetrTextDetector` implementa la interfaz de `TextDetector.detect`: `(img_bgr) -> (blocks, mask uint8 0/255 a resolución original)`.
- Preprocesado upstream: resize directo 640×640 + /255 + `orig_target_sizes` int64 `[w,h]`; sin normalización ImageNet; sin letterbox (documentado; el A/B letterbox vs resize queda para el paso 4).
- Post-procesado: umbral 0,3; **sin NMS**; clase 0 (globo) descartada de los bloques (el pipeline sigue resolviendo globos con `bubbles.py`); cajas XYXY en píxeles del tamaño original, recortadas a la página. Salidas localizadas por nombre con respaldo posicional (`labels, boxes, scores`).
- Webtoon: reutiliza `tile_spans` + dedupe inter-tramo `_dedupe_across` (contención ≥ 0,7), con filtro de propiedad por centro como el clásico. Las líneas se sintetizan **tras** fusionar tramos (evita duplicados).
- Líneas sintéticas dentro de cada caja: Otsu minoritaria sobre la caja, dilatación a lo largo del eje largo (≈8 % del lado) para fundir caracteres en líneas, componentes → `minAreaRect` → cuadriláteros ordenados. Fallback: la caja entera como una línea.
- Máscara: Otsu por caja vía `manga_det.line_mask` (dilatada 2 px, misma técnica que el adaptador manga-det; plan §3-A).
- `lang_hint="unknown"` siempre (degradación aceptada, ver §3/§5). `line_size` = mediana del grosor de las líneas. `vertical` por orientación de las líneas (o aspecto de la caja si no hay líneas elongadas).
- Bloques con `confidence ≥ 0,3` de clases 1/2; área mínima 4 px de lado; sin NMS intra-trama (fiel a DETR, igual que upstream).
- Pruebas (`engine/tests/test_rtdetr.py`, sesión ONNX simulada, sin pesos): umbral y filtro de clases, recorte a página, contrato de preprocesado (`images`/`orig_target_sizes`), máscara no vacía y ceñida a trazos, líneas sintéticas, caja vertical → `vertical=True`, dedupe entre tramos, página solo-globos → sin bloques, `ModelMissingError` estándar con el modelo ausente, selección por `detector="rtdetr"` con sesión simulada. 12/12 OK.

### Paso 3 — Flag de selección (hecho)
- `core/settings.py`: `detector: Literal["default", "manga-det", "rtdetr"] = "default"` (el clásico sigue por defecto).
- `pipeline/processor.py`: rama `rtdetr` en `detector()` con `ModelMissingError("text-detector-rtdetr", …)`; `refresh_settings` la invalida como las demás.
- `apps/shared/src/types.ts`: `DetectorKind = 'default' | 'manga-det' | 'rtdetr'`; `npm run typecheck` (3 workspaces) OK; `npm test -w @starblitz/shared` 45/45 OK.
- NO se tocó la UI (el toggle de Ajustes sigue ofreciendo solo default/manga-det); el valor nuevo es válido en el enum y lo honra el backend.

### Paso 4 — A/B de tiempo: PREPARADO, NO EJECUTADO
Requiere descargar pesos (S int8, 10,6 MB) y páginas de prueba; no se descargó nada (fuera de alcance de esta tarea). Comando listo:
`PYTHONPATH=engine python tools/bench/detector_ab.py <carpeta_paginas> out.json --detectors default,rtdetr --model rtdetr=/ruta/detector-v4-s_int8.onnx`
Criterios pendientes: latencia mediana/min por página en CPU y DirectML, y estabilidad DirectML con int8 (NO VERIFICADO, §6.2).

### Pendiente / riesgos abiertos
1. **Paso 4** (A/B de tiempo) y **pasos 5–7** (A/B de calidad, gate de promoción, retirada) — sin ejecutar.
2. **Hash del R50 int8**: discrepancia doc-vs-API explicada arriba; confirmar con comic-translate `modules/utils/download.py` o aceptar el LFS oid.
3. **Móvil**: `apps/mobile` no implementa RT-DETRv2; el JSON de registro se sincronizó (test lo exige) pero la app no puede usarlo. `apps/mobile/src/engine/core/settings.ts` sigue validando solo `default|manga-det` (fuera del alcance: solo se pidió el enum compartido).
4. **UI de escritorio**: sin toggle para `rtdetr` (el enum compartido ya lo admite).
5. **DirectML con int8**: sin probar; `create_session` ya aplica `enable_mem_pattern=False` + secuencial, pero no hay evidencia RT-DETRv2-en-DML.
6. **Máscara Otsu vs U-Net**: calidad pendiente de medir (paso 5); `_region_mask` conserva su red de seguridad con polígonos.
7. `corpus_eval.py --detector rtdetr` acepta el valor pero **no se ejecutó** (no hay corpus real ni pesos).
