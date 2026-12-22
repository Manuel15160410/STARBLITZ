"""Camino «en texto plano» de Hy-MT: plantillas oficiales, controles de calidad e hiperparámetros del servidor.

Con clientes y servidor SIMULADOS (patrón de `test_plain.py`): se comprueba el protocolo y las decisiones del motor,
no la calidad real del modelo. Complementa `test_plain.py` sin tocarlo.
"""

import re
from pathlib import Path

import pytest

from starblitz_engine.core.hardware import GPUInfo, HardwareInfo
from starblitz_engine.core.settings import LLMSettings, Settings, TranslationSettings
from starblitz_engine.llm import runtime as runtime_mod
from starblitz_engine.llm.runtime import LlamaRuntime
from starblitz_engine.projects.schema import Character, GlossaryEntry, Page, Project, Region
from starblitz_engine.translate.llm import BuiltinClient, ChatMessage, LLMClient, OpenAICompatibleClient
from starblitz_engine.translate.plain import Pair, PlainTranslator, build_plain_request, parse_plain


class FakeClient(LLMClient):
    """Contesta a las llamadas de texto plano; `reply` fuerza la respuesta (None = numerar lo que viene en el mensaje)."""

    def __init__(self, reply=None):
        super().__init__(LLMSettings())
        self.calls = []
        self.reply = reply

    def chat_plain(self, messages, *, model, temperature=0.0, max_tokens=1024, extra=None, cancel=None):
        self.calls.append({"messages": messages, "extra": extra or {}, "max_tokens": max_tokens, "temperature": temperature})
        if self.reply:
            custom = self.reply(messages, extra or {}, len(self.calls))
            if custom is not None:
                return custom
        user = messages[-1].content
        numbered = [m for m in (re.match(r"^\[(\d+)\] (.*)$", ln) for ln in user.split("\n")) if m]
        return "\n".join(f"[{m.group(1)}] {m.group(2)}" for m in numbered) if numbered else user.split("\n\n")[-1]

    def health(self):
        return {"ok": True}

    def _chat(self, *a, **k):  # noqa: B018 - el camino plano no usa JSON
        raise AssertionError("no debe haber llamadas con JSON")


def _region(i, text, status="pending", translation="", max_chars=200):
    return Region(id=f"r{i}", order=i, bbox=(0, 0, 100, 100), layout_box=(0, 0, 100, 100), source_text=text,
                  max_chars=max_chars, status=status, translation=translation)


def _page(*texts):
    return Page(id="p1", index=0, filename="1.png", ext="png", width=800, height=1200, sha1="", dhash="0",
                regions=[_region(i, t) for i, t in enumerate(texts)])


def _project(**kw):
    return Project(id="proj", name="Prueba", source_lang="en", page_ids=["p1"], **kw)


def _translate(page, reply, **project_kw):
    client = FakeClient(reply=reply)
    tr = PlainTranslator(client, "hy-mt2-1.8b-q4km", "hymt", TranslationSettings())
    res = tr.translate_page(_project(**project_kw), page, prev_page=None, next_page=None, story=[], image_jpeg=None)
    return res, client


# -- plantillas oficiales de Hy-MT -----------------------------------------------------------------


def test_hymt_usa_las_plantillas_oficiales_de_terminologia_y_de_fondo():
    base = dict(lang="ja", texts=["おはよう", "待って"], glossary=[Pair("先輩", "senpai")],
                history=[Pair("ありがとう", "Gracias")], batch=True, variant="es-419")
    u = build_plain_request("hymt", **base).messages[0].content
    # Plantilla oficial de terminología (bloque y línea por término, tal cual).
    assert "Reference the following translations:\n先輩 translates to senpai\n\n" in u
    # Plantilla oficial de «Background Information» (el historial SÍ se envía).
    assert "*[Background Information]*\nありがとう → Gracias\n\n" in u
    assert ("Please translate the following text into Latin American Spanish, taking the provided background information "
            "into consideration.") in u
    assert "[Source Text]\n[1] おはよう\n[2] 待って" in u


def test_hymt_glosario_sin_historial_usa_la_instruccion_only_output_y_lote_los_delimitadores():
    u = build_plain_request("hymt", lang="ja", texts=["おはよう"], glossary=[Pair("先輩", "senpai")], history=[],
                            batch=False, variant="es-419").messages[0].content
    assert "you must ONLY output the translated result without any additional explanation" in u
    lote = build_plain_request("hymt", lang="ja", texts=["おはよう", "待って"], glossary=[], history=[], batch=True,
                               variant="es-419").messages[0].content
    assert ("You must retain the exact same number of delimiters in the translation. Strictly do not omit, escape, or "
            "translate these symbols") in lote
    assert "Keep exactly one line per [n] marker" in lote and "[1] おはよう\n[2] 待って" in lote


def test_hymt_perfil_anade_la_plantilla_de_estilo_y_sin_perfil_no_la_fuerza():
    con = build_plain_request("hymt", lang="ja", texts=["おはよう"], glossary=[], history=[], batch=False,
                              variant="es-419", profile="fiel").messages[0].content
    assert ("Please translate the following text into Latin American Spanish. Note that the translation style must "
            "strictly conform to [faithful to the source, preserving structure and nuance]:" in con)
    for perfil, descriptor in (("natural", "natural and idiomatic Spanish"), ("coloquial", "colloquial and natural spoken Spanish"),
                               ("formal", "formal register"), ("adaptacion", "narrative adaptation prioritising effect over literalness")):
        u = build_plain_request("hymt", lang="ja", texts=["x"], glossary=[], history=[], batch=False,
                                variant="es-419", profile=perfil).messages[0].content
        assert f"conform to [{descriptor}]" in u
    sin = build_plain_request("hymt", lang="ja", texts=["おはよう"], glossary=[], history=[], batch=False,
                              variant="es-419", profile="").messages[0].content
    assert "translation style must strictly conform" not in sin
    # El historial manda sobre el estilo (las dos plantillas no se encadenan).
    ambos = build_plain_request("hymt", lang="ja", texts=["x"], glossary=[], history=[Pair("a", "b")], batch=False,
                                variant="es-419", profile="fiel").messages[0].content
    assert "taking the provided background information into consideration" in ambos
    assert "translation style must strictly conform" not in ambos


def test_hymt_fondo_con_personajes_solo_con_lo_que_existe():
    characters = [Character(source="愛子", target="Aiko", gender="f", speech="informal"),
                  Character(source="魔王", target="", gender="?", speech="")]  # sin ficha: no se inventa nada
    u = build_plain_request("hymt", lang="ja", texts=["おはよう"], glossary=[], history=[Pair("先輩", "Senpai")],
                            batch=False, variant="es-419", characters=characters).messages[0].content
    assert "先輩 → Senpai\n愛子 → Aiko, female, speech: informal" in u
    assert "魔王" not in u
    # Sin historial ni personajes con ficha no se abre el bloque de fondo.
    plano = build_plain_request("hymt", lang="ja", texts=["x"], glossary=[], history=[], batch=False, variant="es-419",
                                characters=[Character(source="魔王", target="", gender="?", speech="")]).messages[0].content
    assert "Background Information" not in plano


def test_variante_de_espanol_en_el_prompt_de_destino():
    latam = build_plain_request("hymt", lang="en", texts=["Where are you going?"], glossary=[], history=[], batch=False,
                                variant="es-419").messages[0].content
    assert "into Latin American Spanish" in latam and "Peninsular" not in latam and "vosotros" not in latam.lower()
    es = build_plain_request("hymt", lang="en", texts=["Where are you going?"], glossary=[], history=[], batch=False,
                             variant="es-ES").messages[0].content
    assert "into Peninsular Spanish" in es
    # Sin variante conocida: «Spanish» a secas.
    assert "into Spanish." in build_plain_request("hymt", lang="en", texts=["x"], glossary=[], history=[], batch=False,
                                                  variant="").messages[0].content


def test_generico_mantiene_la_variante_de_espanol():
    g = build_plain_request("generic", lang="ja", texts=["おはよう"], glossary=[], history=[], batch=False, variant="es-ES")
    assert "Traduce del japonés al español de España:" in g.messages[1].content
    assert " Usa español de España." in g.messages[0].content
    g2 = build_plain_request("generic", lang="ja", texts=["おはよう"], glossary=[], history=[], batch=False, variant="es-419")
    assert "Traduce del japonés al español latino neutro:" in g2.messages[1].content


def test_un_solo_mensaje_de_usuario_sin_system_y_extra_vacio():
    req = build_plain_request("hymt", lang="ja", texts=["おはよう"], glossary=[], history=[], batch=False, variant="es-419")
    assert [m.role for m in req.messages] == ["user"] and req.extra == {}


# -- lectura de la respuesta y tope de tokens ------------------------------------------------------


def test_parse_quita_la_numeracion_de_un_texto_suelto():
    assert parse_plain("hymt", "[1] Hola", 1, False) == ["Hola"]
    assert parse_plain("hymt", "[1]. Hola", 1, False) == ["Hola"]
    assert parse_plain("hymt", "[1]: Hola", 1, False) == ["Hola"]
    assert parse_plain("hymt", "[1]Hola", 1, False) == ["Hola"]
    assert parse_plain("hymt", "Hola", 1, False) == ["Hola"]
    assert parse_plain("hymt", "[2] Hola", 1, False) == ["[2] Hola"]  # no es el número pedido: no se toca
    assert parse_plain("hymt", "[1] Hola\n[2] Adiós", 2, True) == ["Hola", "Adiós"]  # el lote se reparte como siempre


# Respuesta real de Hy-MT2-1.8B Q4_K_M (2026-12-22, página japonesa de 4 globos): las cuatro frases numeradas en UNA sola línea.
EN_UNA_LINEA = ("[1] No hay problema. Deja todo en mis manos. [2] ¿De verdad vas a ir? Ya no puedes regresar. "
                "[3] ¡Buenos días hoy! Hoy hace un clima maravilloso. [4] Maestro, espera un momento!! Ya estoy llegando.")
EN_CUATRO_GLOBOS = ["No hay problema. Deja todo en mis manos.", "¿De verdad vas a ir? Ya no puedes regresar.",
                    "¡Buenos días hoy! Hoy hace un clima maravilloso.", "Maestro, espera un momento!! Ya estoy llegando."]


def test_parse_reparte_varias_frases_numeradas_en_una_sola_linea():
    assert parse_plain("hymt", EN_UNA_LINEA, 4, True) == EN_CUATRO_GLOBOS


def test_parse_reparte_lineas_unidas_solo_en_parte():
    assert parse_plain("hymt", "[1] A [2] B\n[3] C", 3, True) == ["A", "B", "C"]
    assert parse_plain("hymt", "[1] A\n[2] B [3] C", 3, True) == ["A", "B", "C"]
    assert parse_plain("hymt", "[1] A [2] [3] C", 3, True) == ["A", "", "C"]  # la vacía se vuelve a pedir


@pytest.mark.parametrize("content, n, expected", [
    ("[1] Mira la nota [2] del libro\n[2] Adiós", 2, ["Mira la nota [2] del libro", "Adiós"]),  # el 2 ya tiene su línea
    ("[1] Mira la nota [2] del libro", 3, ["Mira la nota [2] del libro", "", ""]),  # la secuencia no llega a n
    ("[1] Primero [3] y luego [2]", 3, ["Primero [3] y luego [2]", "", ""]),  # desordenada
    ("[1] Nota [2] aquí [2] Adiós", 2, ["Nota [2] aquí [2] Adiós", ""]),  # repetida: no se sabe cuál es el marcador
    ("[1] Son 2. No, 3) o 2: da igual", 3, ["Son 2. No, 3) o 2: da igual", "", ""]),  # cifras sin corchetes
    ("[1] En [1999] pasó [2] Adiós", 2, ["En [1999] pasó", "Adiós"]),  # fuera de 1..n es texto
])
def test_parse_no_rompe_dialogos_con_corchetes_o_cifras(content, n, expected):
    assert parse_plain("hymt", content, n, True) == expected


def test_pagina_respondida_en_una_linea_se_traduce_en_una_sola_llamada():
    res, client = _translate(_page("問題ない。全部俺に任せろ。", "本当に行くの？もう戻れないよ。",
                                    "おはよう！今日はいい天気だね。", "先生、ちょっと待って！今行きます。"),
                              lambda *a: EN_UNA_LINEA)
    assert [r.translation for r in res.updated] == EN_CUATRO_GLOBOS
    assert len(client.calls) == 1


def test_tope_de_tokens_de_salida_nunca_pasa_de_1024():
    corto = build_plain_request("hymt", lang="ja", texts=["おはよう"], glossary=[], history=[], batch=False)
    largo = build_plain_request("hymt", lang="ja", texts=["あ" * 80] * 200, glossary=[], history=[], batch=True)
    assert corto.max_tokens == 96 + max(24, 4 * 3) and corto.max_tokens < 1024
    assert largo.max_tokens == 1024


# -- controles de calidad en el camino plano -------------------------------------------------------


def test_vosotros_en_proyecto_latinoamericano_marca_variant_y_revision():
    res, _ = _translate(_page("WHERE ARE YOU GOING?"), lambda *a: "¿Adónde vais vosotros?")
    r = res.updated[0]
    assert r.translation == "¿ADÓNDE VAIS VOSOTROS?"  # el original va rotulado en mayúsculas: la traducción también
    assert "variant" in r.flags and r.status == "review" and "vosotros" in (r.review_note or "")


def test_garbled_incompleto_e_inventada_marcan_y_revisan():
    res, _ = _translate(_page("Hello my friend, how are you today?"), lambda *a: "¡¡¡¡")
    assert "garbled" in res.updated[0].flags and res.updated[0].status == "review"
    res2, _ = _translate(_page("MAKE SURE IT'S DONE"), lambda *a: "ASEGÚRATE DE QUE")
    assert "incomplete" in res2.updated[0].flags and res2.updated[0].status == "review"
    res3, _ = _translate(_page("Hi."), lambda *a: "Buenos días, me alegro mucho de volver a verte por aquí otra vez")
    assert "invented" in res3.updated[0].flags and res3.updated[0].status == "review"


def test_match_case_rotula_las_mayusulas_del_original():
    res, _ = _translate(_page("WHAT ARE YOU DOING HERE?!"), lambda *a: "¿Qué haces aquí?")
    assert res.updated[0].translation == "¿QUÉ HACES AQUÍ?"
    res2, _ = _translate(_page("What are you doing here?!"), lambda *a: "¿QUÉ HACES AQUÍ?")
    assert res2.updated[0].translation == "¿QUÉ HACES AQUÍ?"  # sin rótulo en el original se deja como venga


def test_traduccion_sana_sigue_quedando_traducida_sin_marcas():
    res, _ = _translate(_page("Good morning.", "Thank you."),
                        lambda *a: "[1] Buenos días.\n[2] Gracias.")
    assert [r.translation for r in res.updated] == ["Buenos días.", "Gracias."]
    assert all(r.status == "translated" and not r.flags for r in res.updated)


# -- hiperparámetros del cliente integrado ---------------------------------------------------------


class _CapturaBuiltin(BuiltinClient):
    """Cliente integrado que no llega al servidor: guarda el cuerpo que habría enviado."""

    def __init__(self):
        super().__init__(LLMSettings(), None, None)
        self.payloads: list[dict] = []

    def _stream(self, payload, model, cancel):
        self.payloads.append(payload)
        return "[1] Hola"


class _RespuestaFalsa:
    status_code = 200

    @staticmethod
    def json():
        return {"choices": [{"message": {"content": "Hola"}}]}


class _CapturaOpenAI(OpenAICompatibleClient):
    def __init__(self):
        super().__init__(LLMSettings(provider="openai", base_url="http://127.0.0.1:1/v1"))
        self.payloads: list[dict] = []

    def _post(self, url, payload, *, headers=None, cancel=None):
        self.payloads.append(payload)
        return _RespuestaFalsa()


def test_cliente_integrado_manda_la_penalizacion_de_repeticion_recomendada():
    c = _CapturaBuiltin()
    c.chat_plain([ChatMessage("user", "hola")], model="hy-mt2-1.8b-q4km")
    p = c.payloads[-1]
    assert p["repetition_penalty"] == 1.05 and p["temperature"] == 0.0  # deterministic dentro del capítulo
    # El cliente OpenAI-compatible genérico NO la manda: no es un campo estándar.
    o = _CapturaOpenAI()
    o.chat_plain([ChatMessage("user", "hola")], model="m")
    assert "repetition_penalty" not in o.payloads[-1] and "repeat_penalty" not in o.payloads[-1]


# -- opciones de llama-server ----------------------------------------------------------------------


class _Modelo:
    size = 2_000_000_000
    params_b = 1.8
    arch = "llama"
    context_native = 8192


class _Biblioteca:
    def get(self, model_id):
        return _Modelo()

    def model_path(self, model_id):
        return Path("m.gguf")

    def mmproj_path(self, model_id):
        return None


class _Ajustes:
    value = Settings()


HW = HardwareInfo("test", "cpu", 8, 16, 32 * 1024, [GPUInfo("RTX 4070 Laptop", 8192, "nvidia")])


@pytest.fixture
def comando(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_mod, "detect_hardware", lambda: HW)
    rt = LlamaRuntime(_Biblioteca(), _Ajustes(), tmp_path / "logs", tmp_path / "bin")
    return lambda level: [c for c in rt._command(Path("llama-server"), "hy-mt2-1.8b", 8080, "clave", level)]


def test_hilos_calculados_desde_el_hardware():
    assert runtime_mod.server_threads(HW) == 8  # min(max(4, 8), 16)
    assert runtime_mod.server_threads(HardwareInfo("t", "c", 2, 4, 8 * 1024)) == 4  # nunca menos de 4
    assert runtime_mod.server_threads(HardwareInfo("t", "c", 32, 64, 64 * 1024)) == 16  # nunca más de 16
    assert runtime_mod.server_threads(HardwareInfo("t", "c", 0, 12, 8 * 1024)) == 6  # sin físicos: la mitad de los lógicos


def test_nivel_full_lleva_kv_cuantizado_y_prefill(comando):
    full = comando("full")
    assert "-t" in full and full[full.index("-t") + 1] == "8"
    assert "--cache-type-k" in full and full[full.index("--cache-type-k") + 1] == "q8_0"
    assert "--cache-type-v" in full and full[full.index("--cache-type-v") + 1] == "q8_0"
    assert "-ub" in full and full[full.index("-ub") + 1] == "512"
    # Los niveles de reintento las descartan (builds antiguos sin esas opciones) y el resto no cambia.
    basic, bare = comando("basic"), comando("bare")
    assert "--cache-type-k" not in basic and "-ub" not in basic and "--jinja" in basic
    assert "--cache-type-k" not in bare and "--jinja" not in bare and "-ub" not in bare
    assert "--parallel" in full and full[full.index("--parallel") + 1] == "1"
    assert "--no-webui" in full and "--reasoning-budget" in full and full[full.index("--reasoning-budget") + 1] == "0"