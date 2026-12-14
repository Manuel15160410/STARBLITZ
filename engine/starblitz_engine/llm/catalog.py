"""Catálogo curado de modelos de traducción y perfiles de rendimiento.

Desde el PR «motor Hy-MT» (2026-12-14) el catálogo contiene **solo modelos de traducción dedicados de
Tencent Hunyuan (familia Hy-MT)**: pesos abiertos con licencia Apache-2.0 y repositorios GGUF
cuantizados publicados por el propio autor. Las familias generalistas (Qwen, Gemma) quedaron fuera
del catálogo: rinden peor en traducción y ninguno de sus números las acercaba a un dedicado.

Todos los modelos se sirven con el formato nativo de Hy-MT (`translate/plain.py`, familia «hymt»):
una llamada por página, numeración `[n]`, glosario con la plantilla oficial «Reference the following
translations» y, si hay página anterior, la plantilla oficial de «Background Information».

Los tamaños son los reales de los archivos en Hugging Face (comprobados por API el 2026-12-14);
antes de instalar, la app vuelve a consultar el repositorio y verifica tamaño y SHA-256 del archivo.

**Calidad: ninguna medición propia.** Las cifras de Hy-MT3 («-43 % de errores de traducción,
-74 % de omisiones frente a Hy-MT2», WMT/FLORES) son **del autor** ([AUTOR], arXiv 2611.27673); la
única medida de STARBLITZ es la de Hy-MT2-1.8B en PC (39/56 segmentos ja/ko, corpus del banco de
pruebas). Nada está validado en hardware real: versión pre-release hasta las pruebas del titular.

Un modelo del catálogo no es obligatorio: el usuario puede buscar y añadir cualquier GGUF de
Hugging Face. El catálogo solo decide qué *recomendar* según el dispositivo.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Tier = Literal["low", "mid", "high", "pc-gpu"]
GIB = 1024 ** 3


@dataclass(frozen=True)
class FileRef:
    path: str
    size: int  # bytes (referencia; se verifica con el repositorio al instalar)


@dataclass(frozen=True)
class CuratedModel:
    id: str
    label: str
    family: str
    params_b: float          # parámetros totales (miles de millones)
    active_b: float          # parámetros activos por token (MoE); = params_b si es denso
    repo: str
    file: FileRef
    mmproj: FileRef | None
    quant: str
    license: str
    context_native: int
    tiers: tuple[Tier, ...]  # perfiles para los que se recomienda
    summary: str
    languages: str = "102 idiomas, incluidos japonés, coreano, chino, inglés y español"
    tags: tuple[str, ...] = field(default_factory=tuple)
    arch: str = ""           # arquitectura GGUF tal como la publica Hugging Face (factor de caché KV)

    @property
    def total_bytes(self) -> int:
        return self.file.size

    def to_dict(self) -> dict:
        return {
            "id": self.id, "label": self.label, "family": self.family, "params_b": self.params_b,
            "active_b": self.active_b, "repo": self.repo, "file": self.file.path, "size": self.file.size,
            "mmproj": self.mmproj.path if self.mmproj else None, "mmproj_size": self.mmproj.size if self.mmproj else 0,
            "quant": self.quant, "license": self.license, "context_native": self.context_native,
            "tiers": list(self.tiers), "summary": self.summary, "languages": self.languages, "tags": list(self.tags),
            "arch": self.arch,
        }


CATALOG: tuple[CuratedModel, ...] = (
    CuratedModel(
        id="hy-mt3-1.8b-q4km", label="Hy-MT3 1.8B", family="hy-mt3", params_b=1.8, active_b=1.8,
        repo="tencent/Hy-MT3-1.8B-GGUF", file=FileRef("Hy-MT3-1.8B-Q4_K_M.gguf", 1_348_432_160),
        mmproj=None, quant="Q4_K_M", license="Apache-2.0", context_native=8192, arch="hunyuan-dense",
        tiers=("low", "mid"),
        summary="El recomendado para teléfonos y equipos sin GPU: 1,35 GB de descarga. Modelo de traducción "
                "dedicado (Tencent Hunyuan), no generalista: el autor declara un 43 % menos de errores de "
                "traducción y un 74 % menos de omisiones que Hy-MT2, y lo ha optimizado para corregir errores "
                "de OCR en traducción de imágenes. **Sin medición propia todavía** (pre-release). Un modelo de "
                "1 800 M es limitado en modismos y humor: revisa más líneas.",
        tags=("ligero", "móvil", "recomendado"),
    ),
    CuratedModel(
        id="hy-mt3-7b-q4km", label="Hy-MT3 7B", family="hy-mt3", params_b=7.0, active_b=7.0,
        repo="tencent/Hy-MT3-7B-GGUF", file=FileRef("Hy-MT3-7B-Q4_K_M.gguf", 5_145_531_232),
        mmproj=None, quant="Q4_K_M", license="Apache-2.0", context_native=8192, arch="hunyuan-dense",
        tiers=("high", "pc-gpu"),
        summary="Para teléfonos de gama alta (10 GB de RAM o más) y PC con GPU: 5,15 GB. Entra entero en una "
                "GPU de 8 GB y en CPU necesita unos 8 GB de memoria. El autor lo sitúa muy por encima de los "
                "generalistas de su tamaño en traducción; **sin medición propia todavía**.",
        tags=("equilibrado", "recomendado"),
    ),
    CuratedModel(
        id="hy-mt3-7b-q8_0", label="Hy-MT3 7B (Q8, más precisión)", family="hy-mt3", params_b=7.0, active_b=7.0,
        repo="tencent/Hy-MT3-7B-GGUF", file=FileRef("Hy-MT3-7B-Q8_0.gguf", 8_725_748_608),
        mmproj=None, quant="Q8_0", license="Apache-2.0", context_native=8192, arch="hunyuan-dense",
        tiers=(),
        summary="La misma 7B sin cuantizar a 4 bits: algo más fiel, 8,73 GB de descarga y ~11 GB de memoria. "
                "Para PC con 12 GB de VRAM o más (o 16 GB de RAM sin GPU); en el teléfono no cabe.",
        tags=("precisión",),
    ),
    CuratedModel(
        id="hy-mt3-30b-a3b-q4km", label="Hy-MT3 30B-A3B (MoE)", family="hy-mt3", params_b=30.0, active_b=3.0,
        repo="tencent/Hy-MT3-30B-A3B-GGUF", file=FileRef("Hy-MT3-30B-A3B-Q4_K_M.gguf", 19_502_694_048),
        mmproj=None, quant="Q4_K_M", license="Apache-2.0", context_native=8192, arch="hy_v3",
        tiers=("pc-gpu",),
        summary="El mayor del catálogo y el más exigente: mezcla de expertos con solo 3 000 M de parámetros "
                "activos, pero 19,5 GB de descarga y ~21 GB de memoria. En un PC con GPU de 16–24 GB funciona "
                "híbrido (parte en la RAM). El autor declara el mejor resultado global de todos los modelos "
                "evaluados en modo sin razonamiento; **carga y rendimiento sin verificar en nuestra build de "
                "llama.cpp: trátalo como experimental**.",
        languages="102 idiomas, incluidos japonés, coreano, chino, inglés y español", tags=("máxima calidad", "experimental"),
    ),
    CuratedModel(
        id="hy-mt2-1.8b-q4km", label="Hy-MT2 1.8B", family="hy-mt2", params_b=1.8, active_b=1.8,
        repo="tencent/Hy-MT2-1.8B-GGUF", file=FileRef("Hy-MT2-1.8B-Q4_K_M.gguf", 1_133_080_448),
        mmproj=None, quant="Q4_K_M", license="Apache-2.0", context_native=8192, arch="hunyuan-dense",
        tiers=(),
        summary="Generación anterior, conservada como alternativa: **es el único modelo de traducción medido "
                "por STARBLITZ** (39/56 segmentos de ja/ko frente a 30/56 del mejor generalista probado, PC con "
                "CPU; banco de pruebas del 2026-11-08). Hy-MT3-1.8B es más reciente y debería ser la primera "
                "opción; esta queda para comparar en tu propio material con «Comparar modelos».",
        languages="33 idiomas (japonés, coreano, chino, inglés, español…)", tags=("medido", "alternativa"),
    ),
)

BY_ID: dict[str, CuratedModel] = {m.id: m for m in CATALOG}


# ---------------------------------------------------------------------------
# Perfiles de rendimiento
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Profile:
    id: Tier
    label: str
    description: str
    context: int            # ventana de contexto con la que se trabaja
    vision_llm: bool        # enviar la imagen de la página al modelo
    quality: Literal["max", "balanced"]   # dos pasadas (traductor + corrector) o una
    ocr_japanese: Literal["manga-ocr", "ppocr"]
    inpaint: Literal["lama", "fast"]
    default_model: str


PROFILES: dict[Tier, Profile] = {
    "low": Profile("low", "Gama baja", "Móvil con ≤ 5 GB de RAM o PC sin GPU y con poca memoria. "
                   "Una sola pasada de traducción y OCR ligero.", 4096, False, "balanced", "ppocr", "fast",
                   "hy-mt3-1.8b-q4km"),
    "mid": Profile("mid", "Gama media", "Móvil con 6–8 GB de RAM o portátil sin GPU dedicada.", 6144, False,
                   "balanced", "manga-ocr", "fast", "hy-mt3-1.8b-q4km"),
    "high": Profile("high", "Gama alta", "Móvil con 10 GB de RAM o más, o PC con mucha RAM sin GPU dedicada.",
                    8192, False, "max", "manga-ocr", "fast", "hy-mt3-7b-q4km"),
    "pc-gpu": Profile("pc-gpu", "PC con GPU dedicada", "Equipo con tarjeta gráfica de 6 GB de VRAM o más.",
                      12288, True, "max", "manga-ocr", "lama", "hy-mt3-7b-q4km"),
}


def classify(ram_gb: float, vram_gb: float, *, mobile: bool = False) -> Tier:
    """Perfil de un dispositivo a partir de su memoria.

    En móviles se usa la RAM total que informa Android (un teléfono de «8 GB» informa ~7,4 GB;
    de «12 GB», ~11,2 GB). En PC cuenta la VRAM de la GPU dedicada y, sin ella, la RAM.
    """
    if mobile:
        if ram_gb >= 10.5:
            return "high"
        if ram_gb >= 6.5:
            return "mid"
        return "low"
    if vram_gb >= 5.5:
        return "pc-gpu"
    if ram_gb >= 24:
        return "high"
    if ram_gb >= 11:
        return "mid"
    return "low"


def pick_default(tier: Tier, vram_gb: float = 0.0) -> str:
    """Modelo recomendado para el perfil; en PC con mucha VRAM sube de escalón."""
    if tier == "pc-gpu":
        if vram_gb >= 18:
            return "hy-mt3-30b-a3b-q4km"
        if vram_gb >= 10:
            return "hy-mt3-7b-q4km"
    return PROFILES[tier].default_model


# ---------------------------------------------------------------------------
# Compatibilidad con el dispositivo
# ---------------------------------------------------------------------------

# Fracción de caché KV respecto a un transformador denso clásico (la fórmula de
# ``estimate_memory_gb`` supone 0,018 GB por 1 000 tokens y por 1 000 M de parámetros).
# Valores deducidos de las ``config.json`` publicadas (capas × cabezas KV × dimensión):
#   - hunyuan-dense (Hy-MT 1.8B y 7B): 32 capas; 1.8B = 4 cabezas KV (KV real ≈ 0,40 GB a 6 k tokens →
#     factor 2,0); 7B = 8 cabezas KV (≈ 1,6 GB a 12 k → factor 1,0). Se usa 2,0, el del modelo pequeño,
#     que es el que más aprieta la memoria; la sobreestimación en la 7B no cambia ningún veredicto.
#   - hy_v3 (Hy-MT3-30B-A3B, MoE): 48 capas y 4 cabezas KV → ≈ 1,2 GB a 12 k tokens.
#   - llama (referencia para lo que instale el usuario a mano): transformer clásico, factor 1,0.
# Cualquier otra arquitectura usa el valor por defecto 1,0 (estimación conservadora).
ARCH_KV_FACTOR = {"llama": 1.0, "hunyuan-dense": 2.0, "hy_v3": 1.0}


def estimate_memory_gb(size_bytes: int, params_b: float, context: int, mmproj_bytes: int = 0,
                        arch: str = "") -> float:
    """Memoria necesaria: pesos + caché KV (aprox. proporcional a parámetros y contexto) + búferes de cálculo."""
    weights = size_bytes / GIB
    kv = (context / 1000) * 0.018 * max(params_b, 0.5) * ARCH_KV_FACTOR.get(arch, 1.0)
    return weights + kv + mmproj_bytes / GIB + 0.6


def fit_model(need_gb: float, ram_gb: float, vram_gb: float, *, mobile: bool = False) -> dict:
    """¿Cabe y con qué velocidad? ``fits`` ∈ gpu | hybrid | cpu | no, con una explicación para el usuario."""
    reserve = 2.5 if mobile else 4.0  # sistema operativo, interfaz y modelos de visión
    usable_ram = max(0.0, ram_gb - reserve)
    base = {"need_gb": round(need_gb, 1), "tight": False}
    if not mobile and vram_gb > 0 and need_gb <= vram_gb - 0.4:
        return {**base, "fits": "gpu", "speed": "fast", "tight": need_gb > (vram_gb - 0.4) * 0.92,
                "note": "Cabe entero en la memoria de la GPU: velocidad máxima."}
    if not mobile and vram_gb >= 3 and need_gb <= vram_gb + usable_ram:
        return {**base, "fits": "hybrid", "speed": "medium",
                "note": "Parte del modelo irá a la RAM del sistema: funciona, pero más lento que en GPU."}
    if need_gb <= usable_ram:
        slow = need_gb > 3.5
        where = "el procesador del teléfono" if mobile else "el procesador"
        return {**base, "fits": "cpu", "speed": "slow" if slow else "medium", "tight": need_gb > usable_ram * 0.85,
                "note": f"Se ejecutará en {where}" + (": cada página tardará varios minutos." if slow else ".")}
    have = usable_ram + (0.0 if mobile else max(vram_gb, 0.0))
    return {**base, "fits": "no", "speed": "none",
            "note": f"Necesita ~{need_gb:.1f} GB y este dispositivo dispone de ~{have:.1f} GB utilizables."}


# ---------------------------------------------------------------------------
# Licencias
# ---------------------------------------------------------------------------

_PERMISSIVE = ("apache-2.0", "mit", "bsd-3-clause", "bsd-2-clause", "isc", "unlicense", "cc0-1-0", "cc-by-4.0", "openrail++")
_WITH_TERMS = ("gemma", "llama", "openrail", "bigscience", "cc-by-sa", "mistral", "other", "creativeml", "deepseek", "qwen")
_RESTRICTED = ("nc", "research", "non-commercial", "noncommercial")


def license_info(license_id: str) -> dict:
    """Clasifica la licencia de un modelo: permisiva, con condiciones de uso o restringida/desconocida.

    Clasifica licencias de repositorios de Hugging Face que el usuario puede instalar por su cuenta
    (el catálogo ya no ofrece Qwen ni Gemma; esas palabras solo reconocen su licencia, no los modelos).
    """
    lic = (license_id or "").lower().strip()
    if not lic or lic == "desconocida":
        return {"id": license_id or "desconocida", "class": "unknown",
                "note": "El repositorio no declara su licencia: revisa la ficha del modelo antes de usarlo."}
    if any(k in lic for k in _RESTRICTED):
        return {"id": license_id, "class": "restricted",
                "note": "Licencia con restricciones (p. ej. no comercial o solo investigación). Válida para uso personal; no para publicar de forma comercial."}
    if lic in _PERMISSIVE:
        return {"id": license_id, "class": "permissive", "note": "Licencia permisiva: uso libre, también comercial."}
    if any(k in lic for k in _WITH_TERMS):
        return {"id": license_id, "class": "terms",
                "note": "Pesos abiertos con condiciones de uso propias del autor: lee los términos en su ficha."}
    return {"id": license_id, "class": "unknown", "note": "Licencia poco habitual: revisa la ficha del modelo."}
