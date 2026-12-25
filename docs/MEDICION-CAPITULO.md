# Medir un capítulo real en tu PC (etapa 2)

Responde con datos a tres preguntas antes de cambiar nada más: qué **detector** funciona mejor, si compensa **Hy-MT3 7B** frente a
1.8B en tu GPU y si **CUDA** es más rápido que Vulkan para traducir.

> **Privacidad:** el capítulo no sale de tu equipo. Los resultados quedan en `.cache/medicion/`, que Git ignora.

## Antes de empezar

- STARBLITZ 0.0.2 instalado (o la versión portátil, indicando su carpeta en la variable `STARBLITZ_APP`).
- Unos **12 GB libres**: modelos de traducción (7,1 GB), visión (0,8 GB), CUDA (0,7 GB de descarga, más lo que ocupa descomprimido) y resultados.
- Un capítulo en ZIP, CBZ, PDF o carpeta de imágenes, **en su idioma original**.
- El portátil enchufado y sin juegos ni otros programas que usen la GPU.

## Pasos

1. Descarga el código (en GitHub, *Code → Download ZIP*) y **extráelo** en una carpeta normal.
2. Prueba corta: abre una consola en esa carpeta y ejecuta `scripts\Medir-Capitulo-Windows.bat --rapida`. Mide 3 páginas y deja los modelos descargados.
3. Medición real: doble clic en `scripts\Medir-Capitulo-Windows.bat`. Pregunta el capítulo y el idioma, y mide las 20 primeras páginas.
   Para otra cantidad: `scripts\Medir-Capitulo-Windows.bat "C:\mangas\cap1.zip" --idioma ja --paginas 40`.
4. Abre `revision.html` y valora. Las opciones están mezcladas y sin nombre. Al terminar guarda `revision.json`.

## Qué obtienes

| Archivo | Contenido | ¿Se puede compartir? |
|---|---|---|
| `resumen.json` | Solo cifras y nombres de modelos y hardware | **Sí** |
| `revision.json` | Recuento de tus valoraciones, sin textos | **Sí** |
| `informe.md` | Tablas y todas las traducciones | No: contiene textos del capítulo |
| `revision.html` | Viñetas y traducciones | No: contiene imágenes del capítulo |

## Cómo se decide

| Pregunta | Se mira | Regla |
|---|---|---|
| Detector | Textos sin caja y cajas de más (revisión), lecturas vacías | Cambia solo si deja sin caja **no más** textos que el actual y no aumenta las lecturas vacías |
| 7B o 1.8B | Traducciones «mal», preferencia a ciegas, s/página y VRAM | 7B se recomienda si gana con claridad en la revisión y no hay páginas con error por memoria |
| CUDA | tokens/s con el mismo modelo | Se añade como descarga opcional si mejora al menos un 25 % |

## Límites

- El 7B se mide en Q4 y el 1.8B en Q8: es la mejor opción de cada uno para 8 GB, no una comparación a igual cuantización.
- La app estima que el 7B no cabe entero en 8 GB junto a la visión; la columna «Capas en GPU» dice qué pasó de verdad.
- La VRAM incluye lo que ya usen Windows y otros programas (el valor inicial queda anotado).
- La visión usa DirectML. CUDA en la visión no se mide: solo merecería la pena si la visión pesa mucho en el tiempo total.
- El tiempo por página no incluye cargar los modelos (columna aparte).
- Con un solo capítulo, los resultados valen para ese estilo e idioma.
