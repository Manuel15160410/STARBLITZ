"""Medición de un capítulo real (tools/medir_capitulo.py): lectura de registros, privacidad del resumen y revisión a ciegas."""

import io
import json
import re
import sys
import zipfile
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import medir_capitulo as mc  # noqa: E402

LLAMA_LOG = """
load_tensors: offloaded 28/33 layers to GPU
prompt eval time =     100.00 ms /   200 tokens (    0.50 ms per token,  2000.00 tokens per second)
       eval time =     500.00 ms /    50 tokens (   10.00 ms per token,   100.00 tokens per second)
prompt eval time =     300.00 ms /   200 tokens (    1.50 ms per token,   666.67 tokens per second)
       eval time =    1500.00 ms /    50 tokens (   30.00 ms per token,    33.33 tokens per second)
"""


def test_llama_log_gives_weighted_speed_and_gpu_layers():
    assert mc.parse_llama_log(LLAMA_LOG) == {"capas_gpu": "28/33", "tokens_salida": 100, "tokens_s": 50.0, "tokens_entrada": 400,
                                             "entrada_tokens_s": 1000.0}


def test_llama_log_without_data_does_not_invent_numbers():
    assert mc.parse_llama_log("nada") == {"capas_gpu": None, "tokens_salida": 0, "tokens_s": None, "tokens_entrada": 0,
                                          "entrada_tokens_s": None}


def test_onnx_providers_are_read_from_the_engine_log():
    log = "INFO x: Sesión ONNX a.onnx con DmlExecutionProvider\nINFO x: Sesión ONNX b.onnx con CPUExecutionProvider\n"
    assert mc.parse_onnx_providers(log) == {"a.onnx": "DmlExecutionProvider", "b.onnx": "CPUExecutionProvider"}


def test_spread_covers_the_whole_chapter():
    assert mc.spread(list(range(10)), 4) == [0, 3, 6, 9]
    assert mc.spread([1, 2], 5) == [1, 2]
    assert mc.spread([1, 2, 3], 1) == [1]
    assert mc.spread([], 3) == []


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (200, 200), "white").save(buf, "PNG")
    return buf.getvalue()


def _items():
    return [{"pagina": 1, "recorte": "data:x", "ocr": "SECRETO-JA", "textos": {"modelo-1": "uno", "modelo-2": "dos"}} for _ in range(40)]


def test_review_is_blind_and_balanced():
    html = mc.review_html(_items(), [], [], seed=7)
    visible = re.sub(r"<script.*?</script>", "", html, flags=re.S)
    assert "modelo-1" not in visible and "modelo-2" not in visible  # quien revisa no ve qué modelo es cada uno
    data = json.loads(re.search(r'<script id="datos" type="application/json">(.*?)</script>', html, re.S).group(1))
    first = [i["opciones"][0]["texto"] for i in data["textos"]]
    assert 10 <= first.count("uno") <= 30


def test_review_escapes_text_from_the_comic():
    items = [{"pagina": 1, "recorte": "data:x", "ocr": "</script><img src=x onerror=alert(1)>", "textos": {"a": "<b>x</b>"}}]
    html = mc.review_html(items, [], [], seed=1)
    assert "</script><img" not in html and "<b>x</b>" not in html


def test_shareable_summary_has_no_text_names_or_paths():
    results = {"equipo": {"gpu": "RTX"}, "capitulo": {"origen": r"C:\mangas\Secreto.zip", "paginas": 3, "idioma": "ja"},
               "detectores": [{"id": "default", "segundos": 1.0, "textos": 5}],
               "traduccion": [{"id": "m", "tokens_s": 9.0, "lineas": [{"ocr": "SECRETO-JA", "es": "SECRETO-ES"}]}],
               "avisos": [r"falló C:\mangas\Secreto.zip"]}
    shared = json.dumps(mc.shareable(results), ensure_ascii=False)
    assert "ecreto" not in shared and "SECRETO" not in shared and "mangas" not in shared
    assert mc.shareable(results)["traduccion"][0]["tokens_s"] == 9.0 and mc.shareable(results)["avisos"] == 1


def test_folder_source_keeps_natural_page_order(tmp_path):
    for n in ("10.png", "2.png", "1.png", "notas.txt"):
        (tmp_path / n).write_bytes(_png())
    name, data = mc.load_source(tmp_path)
    assert name == "capitulo.zip"
    assert zipfile.ZipFile(io.BytesIO(data)).namelist() == ["1.png", "2.png", "10.png"]


def test_missing_source_is_explained(tmp_path):
    with pytest.raises(SystemExit, match="No existe"):
        mc.load_source(tmp_path / "nada.zip")


def test_download_with_wrong_hash_is_discarded(tmp_path):
    src = tmp_path / "x.bin"
    src.write_bytes(b"manipulado")
    with pytest.raises(RuntimeError, match="SHA-256"):
        mc.fetch(src.as_uri(), tmp_path / "out.bin", "0" * 64)
    assert not (tmp_path / "out.bin").exists() and not (tmp_path / "out.bin.part").exists()


def test_never_deletes_projects_it_did_not_create(tmp_path):
    (tmp_path / "projects" / "p1").mkdir(parents=True)
    with pytest.raises(SystemExit, match="no es de una medición"):
        mc.prepare_data_dir(tmp_path)  # p. ej. alguien pasa la carpeta de datos de su aplicación
    assert (tmp_path / "projects" / "p1").is_dir()


def test_clears_projects_from_previous_measurements_and_keeps_models(tmp_path):
    mc.prepare_data_dir(tmp_path)
    (tmp_path / "projects" / "viejo").mkdir(parents=True)
    (tmp_path / "models").mkdir()
    mc.prepare_data_dir(tmp_path)
    assert not (tmp_path / "projects").exists() and (tmp_path / "models").is_dir()
