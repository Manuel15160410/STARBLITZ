# Hoja de ruta

Leyenda de estado: 🔨 compilado · 🧪 pruebas automáticas o simuladas · ✅ verificado en hardware real · ⏳ pendiente.
**Hoy no hay nada marcado como ✅.** Esta página no promete fechas.

## Estado actual (v0.0.2, pre-release publicada el 2026-12-15)

| Área | Estado |
|---|---|
| Motor Python (importación, visión, OCR, traducción, reconstrucción) | 🧪 + capítulo real en PC (CPU) con Hy-MT2-1.8B: [EVALUACION-CORPUS-USM](EVALUACION-CORPUS-USM.md) |
| Desktop: versión portátil | 🔨 compilada y **publicada** en las Releases v0.0.1 y v0.0.2 |
| Desktop: instalador NSIS | 🔨 generado e instalado/desinstalado en el runner Windows de CI (`windows.yml` #1, `a35c252`) y **publicado** en las Releases v0.0.1 y v0.0.2; ⏳ en un PC real |
| Desktop en Windows con GPU y modelos reales | ⏳ |
| Mobile: motor TypeScript, E2E en Chromium | 🧪 |
| Mobile: APK compilado | 🔨 compilado y **publicado** en las Releases v0.0.1 y v0.0.2 (arm64-v8a); ⏳ instalado en un teléfono real |
| Mobile: `llama-server` arm64 en teléfono real | ⏳ |
| Calidad de traducción con modelos reales | ⏳ sin evaluación humana (revisión preliminar no nativa en [EVALUACION-CORPUS-USM](EVALUACION-CORPUS-USM.md)) |
| Repositorio de código | **público**; rama por defecto `main`; Releases **v0.0.1** y **v0.0.2** (pre-release) con APK, instalador y portátil de Windows, y SHA-256 |

## Próximos hitos de entrega

1. ⏳ Ejecutar la lista de [PRUEBAS-HARDWARE](PRUEBAS-HARDWARE.md) en equipos reales y documentar los resultados.
2. 🔨 APK, instalador y portátil de Windows publicados con SHA-256 (v0.0.1 y v0.0.2; ver [COMPILAR](COMPILAR.md)).
3. ⏳ Medir calidad de traducción con material propio y modelos reales (herramienta lista: [MEDICION-CAPITULO](MEDICION-CAPITULO.md)).
4. ⏳ Capturas verificadas de la interfaz para el README.
5. ⏳ Entregar el logo oficial del repositorio (la licencia MIT ya está confirmada).
6. ⏳ Decidir la firma de código del ejecutable de Windows.

## Mejora del motor de traducción (en curso)

Detalle y estado por etapa en [MOTOR-AUDITORIA](MOTOR-AUDITORIA.md), [MODELOS-INVESTIGACION](MODELOS-INVESTIGACION.md) y
[DISENO-FASES-5-7](DISENO-FASES-5-7.md).

| Etapa | Estado |
|---|---|
| Protección de diálogos (no borrar sin traducción válida; OCR vacío visible) | 🧪 implementada y probada con piezas simuladas; ⏳ falta en el teléfono |
| Medición por etapa y por página + informe JSON exportable | 🧪 implementada; ⏳ falta medir en el Redmi Note 8 Pro ([protocolo](VALIDACION-FASE4-ANDROID.md)) |
| Cola persistente, caché de OCR y de traducciones, concurrencia por RAM, liberación de memoria (móvil) | 🧪 implementada y probada con piezas simuladas; ⏳ sin medir en el teléfono; ⏳ aviso de la cola en la interfaz |
| Control térmico adaptativo (estado/margen térmico de Android) | 🧪 implementado y probado con señales simuladas; ⏳ sin calibrar ni medir en el teléfono ([protocolo](VALIDACION-TERMICA-ANDROID.md)) |
| Auditoría de la visión (cuello de botella: detector de texto) | 🧪 medida en PC; ⏳ falta el desglose en el Redmi ([OPTIMIZACION-ANDROID](OPTIMIZACION-ANDROID.md)) |
| Detector ligero PP-OCRv6 Manga (**experimental**, desactivado por defecto) | 🧪 integrado detrás de un ajuste y comparado con un capítulo real en PC ([DETECTOR-EXPERIMENTAL](DETECTOR-EXPERIMENTAL.md)); ⏳ manga/manhwa reales (ja/ko) |
| Escritorio en CPU: números desnormalizados en el detector por defecto | ✅ corregido (salida idéntica bit a bit, ~100× más rápido en CPU; ver [EVALUACION-CORPUS-USM](EVALUACION-CORPUS-USM.md)) |
| PLaMo 3 Translate | retirado del código (D3: no autorizado) |
| Calidad de traducción: eco, desalineación, invención, es-419, nombres, una llamada de reparación | 🧪 implementado (PC y móvil, con paridad) y medido con el capítulo real ([EVALUACION-CORPUS-USM](EVALUACION-CORPUS-USM.md) §11) |
| Rotulado: globos ajustados, cajas sin solapes, letra mínima relativa, tipografía condensada, original restaurado si no cabe | 🧪 implementado y medido (146 → 51 textos que no caben; 77 → 21 solapes) |
| Recuperación ante JSON inválido (rescate + textos uno a uno; ya no falla la página ni se detiene el capítulo en el móvil) | 🧪 implementado (PC y móvil, con paridad) y medido en ejecuciones reales: 6 respuestas cortadas, 0 textos perdidos ([EVALUACION-CORPUS-USM](EVALUACION-CORPUS-USM.md) §12) |
| Globos llenos de texto, color de la letra, encaje con métricas reales de las tipografías y reformulación breve | 🧪 implementado y medido (§12) |
| Modelo de traducción para PC con GPU | 🔨 catálogo actualizado a la familia Hy-MT (Hy-MT3, dedicada; Qwen y Gemma fuera del catálogo el 2026-12-14); ⏳ medir Hy-MT3-7B en la RTX 4060 y revisión humana antes de recomendarlo |
| Segundo plano en Android (servicio en primer plano) | ⏳ diseño (no implementado) |
| Estilo visual del texto | ⏳ diseño |
| Actualizador integrado (escritorio) | 🧪 firma, descarga reanudable, SHA-256 e instalación con confirmación ([ACTUALIZADOR](updates/ACTUALIZADOR.md)); ⏳ no encontrará versiones mientras solo haya pre-releases (`releases/latest` responde 404); ⏳ recuperación de la versión anterior |
| Comparativa de modelos de traducción | 🧪 medida en PC (CPU) con corpus propio, 4 familias; ⏳ sin medir en el teléfono ni evaluada por personas; sin modelo por defecto nuevo ([BENCHMARK](BENCHMARK-TRADUCCION.md)) |
| Traducción en texto plano por lotes (modelos dedicados) | 🧪 implementada (móvil y PC) y probada con modelo simulado; ⏳ falta medir en el teléfono |
| Comparativa de modelos de OCR | ⏳ metadatos recopilados; sin mediciones |

## Limitaciones conocidas que podrían abordarse

Tomadas de [LIMITACIONES](LIMITACIONES.md); no son compromisos:

- Onomatopeyas (SFX): hoy se detectan y se pueden traducir como nota, pero no se borran por defecto.
- Rotulación sin texto curvo ni formas en espiral.
- Historial persistente de correcciones por texto.
- Android: servicio en primer plano para procesar con la app en segundo plano; aceleración por GPU.
- Evaluación con páginas reales de chino, coreano, inglés y lenguas latinas.
- Almacenamiento cifrado del token opcional de Hugging Face.
