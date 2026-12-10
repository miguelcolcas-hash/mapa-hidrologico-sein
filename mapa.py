"""Arma el HTML del mapa incrustando las centrales y los datos descargados del SENAMHI."""
import json, pathlib

RAIZ = pathlib.Path(__file__).resolve().parent


def _js(obj):
    # JSON seguro dentro de <script>
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def armar_html(raiz=RAIZ):
    raiz = pathlib.Path(raiz)
    plantilla = (raiz / "plantilla_mapa.html").read_text(encoding="utf-8")
    centrales = json.loads((raiz / "data" / "centrales.json").read_text(encoding="utf-8"))
    archivo = raiz / "data" / "datos.json"
    datos = json.loads(archivo.read_text(encoding="utf-8")) if archivo.exists() else None
    if datos is None:
        return None
    html = plantilla.replace("/*__CENTRALES__*/[]", _js(centrales))
    html = html.replace("/*__BUILT__*/", "streamlit").replace("/*__EMBED__*/null", _js(datos))
    return html


def firma_datos(raiz=RAIZ):
    archivo = pathlib.Path(raiz) / "data" / "datos.json"
    return archivo.stat().st_mtime_ns if archivo.exists() else 0
