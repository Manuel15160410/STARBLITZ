# Modelos, Hugging Face y calidad de traducción

## Principios

- **La traducción siempre es local.** Hugging Face es solo catálogo y origen de descarga; la API de inferencia de pago
  nunca se usa.
- **Nada se descarga solo.** La app recomienda según el dispositivo y pide confirmación; antes de descargar comprueba el
  espacio libre y, en el móvil, si el modelo cabe en la RAM (veredicto «cabe / justo / no cabe» y velocidad estimada).
- **Lo que se instala es lo que se mostró.** Se consulta el repositorio para fijar el *commit*, el tamaño y la huella
  SHA-256 (`lfs.oid`) de cada archivo, y se descarga desde `resolve/<commit>/<archivo>`. La descarga se **reanuda** si se
  corta y se **verifica** al terminar; un archivo corrupto se descarta.

## Gestor de modelos (escritorio y móvil)

| Función | Qué hace |
|---|---|
| Explorar | Catálogo curado + búsqueda libre en Hugging Face (solo repositorios con GGUF), con tamaño por archivo, cuantización, parámetros, arquitectura, contexto, idiomas y **licencia clasificada** (permisiva / con restricciones / desconocida) |
| Compatibilidad | Para cada archivo: memoria estimada (pesos + caché KV según la arquitectura + proyector de imágenes), velocidad esperada y nota; recomendados Q4/Q5 |
| Instalados | Activar, desinstalar (libera espacio), ver tamaño y licencia; el modelo activo es el que usa la traducción |
| Visión | Detector de texto, Manga OCR y LaMa: estado, tamaño, instalar/quitar |
| Comparar | Traduce un fragmento de prueba con varios modelos instalados y los muestra lado a lado, con tiempos |
| Token de Hugging Face | Opcional, para modelos con acceso restringido (se guarda en el almacenamiento privado de la app, sin cifrar) |

## Catálogo recomendado (GGUF)

**Solo modelos de traducción dedicados de Tencent Hunyuan (familia Hy-MT), todos con pesos abiertos y licencia
Apache-2.0.** Las familias generalistas (Qwen, Gemma) salieron del catálogo el 2026-12-14 por decisión del titular:
 en traducción rendían peor que un modelo dedicado de su tamaño y ninguno de sus números las acercaba. Si instalas
 un GGUF de otra familia por tu cuenta, seguirá funcionando: el catálogo solo decide qué *recomendar*.

Los tamaños son los reales de los archivos en Hugging Face (**comprobados por API el 2026-12-14**); **la app los vuelve
a consultar en el repositorio antes de instalar**.

| Modelo | Cuantización · archivo | Tamaño | Perfil recomendado |
|---|---|---|---|
| **Hy-MT3 1.8B** (`tencent/Hy-MT3-1.8B-GGUF`) | Q4_K_M · `Hy-MT3-1.8B-Q4_K_M.gguf` | 1,35 GB | **Gama baja (móvil ≤ 5 GB) y gama media (móvil 6–8 GB): el recomendado** |
| **Hy-MT3 7B** (`tencent/Hy-MT3-7B-GGUF`) | Q4_K_M · `Hy-MT3-7B-Q4_K_M.gguf` | 5,15 GB | **Gama alta (móvil ≥ 10 GB) y PC con GPU de 6 GB** |
| Hy-MT3 7B (Q8) | Q8_0 · `Hy-MT3-7B-Q8_0.gguf` | 8,73 GB | PC con ≥ 12 GB de VRAM (o 16 GB de RAM sin GPU): algo más fiel |
| Hy-MT3 30B-A3B (MoE) | Q4_K_M · `Hy-MT3-30B-A3B-Q4_K_M.gguf` | 19,5 GB | PC con GPU de 16–24 GB o 32 GB de RAM (híbrido). **Experimental** |
| Hy-MT2 1.8B | Q4_K_M · `Hy-MT2-1.8B-Q4_K_M.gguf` | 1,13 GB | Alternativa de la generación anterior, medida por STARBLITZ (39/56; ver abajo) |

Ventajas de la familia, todas **declaradas por su autor** ([Hy-MT3, arXiv 2611.27673](https://arxiv.org/abs/2611.27673);
 [Hy-MT2, arXiv 2605.22064](https://arxiv.org/abs/2605.22064)) y con una sola medición propia, del 1.8B en PC (46/56 segmentos ja/ko, sin revisión humana): 102 idiomas (ja, ko, zh,
 en, es…); frente a Hy-MT2, un 43 % menos de errores de traducción, un 74 % menos de omisiones/adiciones y un 40 % menos
 de fallos al seguir instrucciones; Hy-MT3 está optimizada además para **tolerar errores de OCR** en la traducción de
 imágenes en cascada (nuestro caso de uso). Ninguno usa proyector de imágenes: los modelos del catálogo no llevan
 `mmproj`, así que la visión-LLM queda sin modelo soportado (el detector y el OCR sí se ejecutan).

Hy-MT2-1.8B es la excepción con datos **nuestros**: en el banco de pruebas del 2026-11-08 (56 segmentos ja/ko, PC con
 CPU) acertó 39/56 frente a 30/56 del mejor generalista probado. Es una medida automática, no una revisión humana.

## Perfiles de dispositivo

| Perfil | Cuándo | Contexto | Visión en el LLM | Calidad | OCR japonés | Reconstrucción |
|---|---|---|---|---|---|---|
| Gama baja | Móvil ≤ 5 GB RAM, PC sin GPU y poca RAM | 4 096 | No | Equilibrada (1 pasada) | PP-OCR | Relleno |
| Gama media | Móvil 6–8 GB, portátil sin GPU | 6 144 | No | Equilibrada | Manga OCR | Relleno |
| Gama alta | Móvil ≥ 10 GB, PC con mucha RAM | 8 192 | No | Máxima (2 pasadas) | Manga OCR | Relleno |
| PC con GPU | GPU dedicada ≥ 6 GB | 12 288 | Sí | Máxima | Manga OCR | LaMa |

El perfil se detecta midiendo el dispositivo y puede forzarse en Ajustes.

## Modelos de visión

| Modelo | Uso | Tamaño | Origen (SHA-256 verificado) | Licencia |
|---|---|---|---|---|
| comic-text-detector (ONNX) | Bloques, líneas y máscara de texto | 95 MB | GitHub (manga-image-translator, beta‑0.3) | **GPL‑3.0** (pesos) |
| Manga OCR (ONNX) | OCR japonés de manga (opcional) | 460 MB | Hugging Face `onnx-community/manga-ocr-base-ONNX` | Apache‑2.0 |
| LaMa (ONNX fp32, 512 px) | Reconstrucción sobre dibujo y tramas (opcional) | 208 MB | Hugging Face `Carve/LaMa-ONNX` | Apache‑2.0 |
| PP-OCRv6 small | OCR multilingüe, **incluido en la app** | 21 MB | Paquete `rapidocr` 3.10.0 (huella fijada) | Apache‑2.0 |
| PP-OCRv5 coreano | OCR coreano (solo escritorio, descarga automática al primer uso) | ~15 MB | ModelScope vía RapidOCR | Apache‑2.0 |

El detector no se incluye en el instalador ni en el APK (licencia GPL‑3.0): lo descarga el usuario desde su
publicación original. Sin Manga OCR se usa PP-OCR; sin LaMa, el relleno de papel (más Telea de OpenCV) deja manchas
visibles sobre dibujo complejo, no en globos lisos.

## Idiomas

Origen: japonés, inglés, coreano, chino simplificado y tradicional, francés, italiano, portugués y alemán, o
detección automática. Destino: español latinoamericano neutro o español de España. Con páginas reales solo se ha
probado el japonés (ver [LIMITACIONES](LIMITACIONES.md)).

## Cómo se cuida la calidad de traducción

1. **Contexto**: ficha de la obra, personajes (género y forma de hablar), glosario obligatorio, resumen acumulado,
   página anterior traducida y siguiente en original. Con los modelos del catálogo (Hy-MT) el contexto se envía con las
   plantillas oficiales del autor: terminología («Reference the following translations») e **información de fondo**
   («Background Information») con los últimos diálogos de la página anterior y la ficha de los personajes que aparecen.
2. **Perfil de traducción** (por proyecto o por defecto): *Natural* (por defecto), *Fiel* (lo más cercano al original),
   *Coloquial*, *Formal* y *Adaptación narrativa*; se inyecta en el prompt del traductor y del corrector.
3. **Diccionario personal** global (≤ 500 términos, siempre bloqueados) + glosario del proyecto (gana en conflicto).
   Los términos del diccionario no se vuelven a proponer como «términos nuevos».
4. **Instrucciones**: no añadir, no omitir, no inventar; adaptar modismos y bromas. Los modelos Hy-MT usan una
   **llamada por página con líneas numeradas `[n]`** (formato nativo del autor; lo que falte se pide de uno en uno y
   nunca se inventa); un modelo generalista que instales tú seguiría usando el formato JSON con corrección automática
   si la respuesta llega mal.
5. **Corrector** (segunda pasada, «Calidad máxima»): compara original y traducción; se conserva la confianza más prudente.
6. **Control de calidad**: líneas con confianza < umbral (72 % por defecto), ambiguas, con juego de palabras, con posible
   error de OCR (también se marcan las regiones cuya confianza de OCR es baja), demasiado largas para el globo o con
   formas de España en un proyecto latinoamericano («vosotros»…) quedan **marcadas para revisión** con una nota; una
   respuesta del modelo que parezca una negativa («no puedo ayudar…») se trata como fallo y se marca.
7. **Memoria fijada por el usuario** (personajes y glosario con candado) que la IA no puede cambiar; textos aprobados o
   editados a mano nunca se retraducen.

No hay medición automática de calidad con modelos reales en esta sesión: la calidad de cada modelo debe valorarse con
«Comparar» sobre tu propio material.

## Alternativas evaluadas y descartadas

- **Argos / Bergamot / OPUS‑MT / NLLB**: traducen frase a frase, sin contexto ni glosario y (ja→es) pasando por el inglés.
- **TranslateGemma**: buenas métricas por frase, pero ~2 K tokens de ventana y formato rígido (sin glosario ni JSON).
- **Tesseract**: precisión muy baja con texto vertical japonés y tipografías de cómic.
- **PyTorch + CUDA**: +3 GB y dependencia de una versión de CUDA; ONNX Runtime con DirectML sirve en cualquier GPU de Windows.
