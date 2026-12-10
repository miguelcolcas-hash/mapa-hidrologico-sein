#!/usr/bin/env python3
"""Descarga los datos en línea del SENAMHI y los guarda en data/datos.json.

Lo ejecuta GitHub Actions cada 30 minutos (ver .github/workflows/actualizar.yml).
Solo usa la biblioteca estándar de Python.

Fuentes:
  - Observatorio SENAMHI (API): estaciones hidrológicas, reporte diario de caudales,
    pronóstico a 5 días, embalses.
  - IDESEP (GeoServer WFS): aviso de lluvias intensas 24 h y activación de quebradas.
Con los polígonos de avisos y quebradas calcula, para cada central, si está dentro de un
aviso o cerca de una quebrada activada; así los polígonos no se guardan en el repositorio.

Código de salida 1 si no se pudo obtener la lista de estaciones (no se modifica datos.json).
"""
import datetime as dt, json, os, pathlib, re, sys, time, urllib.error, urllib.request

RAIZ = pathlib.Path(__file__).resolve().parent.parent
API = os.environ.get("SENAMHI_API", "https://servicios.senamhi.gob.pe/api/")
GEO = os.environ.get("SENAMHI_GEO", "https://idesep.senamhi.gob.pe/geoserver/")
WFS_AVISO = ("g_prono_pp_24h/ows?service=WFS&version=1.0.0&request=GetFeature"
             "&typeName=g_prono_pp_24h:view_aviso24h&outputFormat=application/json")
WFS_QUEBR = ("g_acti_quebrada/ows?service=WFS&version=1.0.0&request=GetFeature"
             "&typeName=g_acti_quebrada:view_av_activ_qdra&outputFormat=application/json"
             "&propertyName=nivel,nombdep,nombprov,nombdist,geom")
QUEBRADA_KM = 2.0
UA = {"User-Agent": "Mozilla/5.0 (compatible; MapaSEIN/1.0)", "Accept": "application/json,*/*", "Accept-Encoding": "gzip"}


def log(*a):
    print(*a, flush=True)


def get(url, timeout=60, intentos=3):
    ultimo = None
    for k in range(intentos):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding", "").lower() == "gzip":
                    import gzip
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8"))
        except Exception as e:                                   # noqa: BLE001
            ultimo = e
            log("  intento %d/%d falló: %s -> %s" % (k + 1, intentos, url[:110], e))
            time.sleep(4 * (k + 1))
    raise ultimo


def api(ruta):
    j = get(API + ruta)
    if j.get("status") is False:
        raise RuntimeError(j.get("message") or "error de API")
    return j["data"]


# ---------------------------------------------------------------- geometría
def recorrer(coords, f):
    if coords and isinstance(coords[0], (int, float)):
        f(coords)
    else:
        for c in coords:
            recorrer(c, f)


def bbox(geom):
    b = [1e9, 1e9, -1e9, -1e9]

    def f(p):
        b[0] = min(b[0], p[0]); b[2] = max(b[2], p[0]); b[1] = min(b[1], p[1]); b[3] = max(b[3], p[1])
    recorrer(geom["coordinates"], f)
    return b


def anillo_contiene(r, x, y):
    dentro = False
    j = len(r) - 1
    for i in range(len(r)):
        xi, yi, xj, yj = r[i][0], r[i][1], r[j][0], r[j][1]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            dentro = not dentro
        j = i
    return dentro


def poligono_contiene(p, x, y):
    return anillo_contiene(p[0], x, y) and not any(anillo_contiene(h, x, y) for h in p[1:])


def geom_contiene(g, x, y):
    if g["type"] == "Polygon":
        return poligono_contiene(g["coordinates"], x, y)
    if g["type"] == "MultiPolygon":
        return any(poligono_contiene(p, x, y) for p in g["coordinates"])
    return False


import math


def km(lat1, lon1, lat2, lon2):
    r = math.pi / 180
    a = math.sin((lat2 - lat1) * r / 2) ** 2 + math.cos(lat1 * r) * math.cos(lat2 * r) * math.sin((lon2 - lon1) * r / 2) ** 2
    return 12742 * math.asin(math.sqrt(a))


def min_vertice_km(g, lat, lon):
    m = [1e9]

    def f(p):
        d = km(lat, lon, p[1], p[0])
        if d < m[0]:
            m[0] = d
    recorrer(g["coordinates"], f)
    return m[0]


def num_nivel(txt):
    m = re.search(r"\d+", txt or "")
    return int(m.group()) if m else 1


def calcular_ext(centrales, avisos, quebradas):
    """{indice_central: {"a": "Nivel N", "q": {"n","km","d"}}}"""
    ext = {}
    for f in (avisos or {}).get("features", []):
        if f.get("geometry"):
            f["_bb"] = bbox(f["geometry"])
    for f in (quebradas or {}).get("features", []):
        if f.get("geometry"):
            f["_bb"] = bbox(f["geometry"])
    pad = QUEBRADA_KM / 100.0
    for i, c in enumerate(centrales):
        x, y = c["lon"], c["lat"]
        e = {}
        mejor = None
        for f in (avisos or {}).get("features", []):
            b = f.get("_bb")
            if not b or x < b[0] or x > b[2] or y < b[1] or y > b[3]:
                continue
            if geom_contiene(f["geometry"], x, y):
                n = (f.get("properties") or {}).get("nivel")
                if mejor is None or num_nivel(n) > num_nivel(mejor):
                    mejor = n
        if mejor:
            e["a"] = mejor
        q = None
        for f in (quebradas or {}).get("features", []):
            b = f.get("_bb")
            if not b or x < b[0] - pad or x > b[2] + pad or y < b[1] - pad or y > b[3] + pad:
                continue
            d = 0.0 if geom_contiene(f["geometry"], x, y) else min_vertice_km(f["geometry"], y, x)
            if d <= QUEBRADA_KM:
                p = f.get("properties") or {}
                cand = (num_nivel(p.get("nivel")), -d, p)
                if q is None or cand[:2] > q[:2]:
                    q = cand
        if q:
            e["q"] = {"n": q[2].get("nivel"), "km": round(-q[1], 1), "d": q[2].get("nombdist") or ""}
        if e:
            ext[str(i)] = e
    return ext


# ---------------------------------------------------------------- principal
def main():
    centrales = json.loads((RAIZ / "data" / "centrales.json").read_text(encoding="utf-8"))
    destino = RAIZ / "data" / "datos.json"
    previo = {}
    if destino.exists():
        try:
            previo = json.loads(destino.read_text(encoding="utf-8"))
        except Exception:                                        # noqa: BLE001
            previo = {}
    estado, nuevo = {}, {}

    def intentar(clave, nombre_prev, fn):
        try:
            v = fn()
            estado[clave] = True
            return v
        except Exception as e:                                   # noqa: BLE001
            estado[clave] = False
            log("[!] %s no disponible: %s" % (clave, e))
            return previo.get(nombre_prev)

    log("Descargando estaciones…")
    try:
        estaciones = api("hydrology/stations?product=MONITORING")
        estado["sta"] = True
    except Exception as e:                                       # noqa: BLE001
        log("[ERROR] No se pudo obtener la lista de estaciones: %s" % e)
        log("Posible bloqueo del SENAMHI hacia los servidores de GitHub (EE. UU.) o caída del servicio.")
        sys.exit(1)

    wid = intentar("wid", "wid", lambda: api("hydrology/widgets/monitoring"))
    pron = intentar("fc", "pronostico", lambda: api("hydrology/forecasts"))
    emb = intentar("res", "embalses", lambda: api("hydrology/reservoirs"))
    base = dt.datetime.fromisoformat(wid["updatedAt"]) if wid and wid.get("updatedAt") else dt.datetime.now()

    def diario():
        for h in range(3):
            d = base - dt.timedelta(hours=h)
            datos = api("hydrology/reports/daily?date=%s&time=%02d:00" % (d.strftime("%Y-%m-%d"), d.hour))
            if datos:
                return datos
        raise RuntimeError("reporte diario vacío")
    diar = intentar("daily", "diario", diario)

    # río de las estaciones en alerta que no lo traen en ninguna fuente
    conocidos = {d.get("stationId") for d in (diar or []) if d.get("waterBody")}
    conocidos |= {f.get("code") for f in ((pron or {}).get("stations") or []) if f.get("waterBody")}
    for s in estaciones:
        if s.get("alertLevel") != "NORMAL" and not s.get("waterBody") and s["code"] not in conocidos:
            try:
                s["waterBody"] = api("hydrology/stations/" + s["code"]).get("waterBody")
            except Exception as e:                               # noqa: BLE001
                log("  sin detalle de %s: %s" % (s["code"], e))

    log("Descargando avisos de lluvia 24 h…")
    avisos = intentar("aviso", "_", lambda: get(GEO + WFS_AVISO, 90))
    log("Descargando activación de quebradas (puede tardar)…")

    def quebr():
        try:
            return get(GEO + WFS_QUEBR, 120, intentos=2)
        except Exception:                                        # noqa: BLE001
            return get(GEO + WFS_QUEBR.replace("&propertyName=nivel,nombdep,nombprov,nombdist,geom", ""), 120, intentos=2)
    quebradas = intentar("qdr", "_", quebr)

    if avisos is not None and quebradas is not None and estado["aviso"] and estado["qdr"]:
        ext = calcular_ext(centrales, avisos, quebradas)
    else:                                                        # si falla alguna, conserva lo previo de esa parte
        ext = calcular_ext(centrales, avisos if estado["aviso"] else None, quebradas if estado["qdr"] else None)
        for k, v in (previo.get("ext") or {}).items():
            e = ext.setdefault(k, {})
            if not estado["aviso"] and "a" in v:
                e["a"] = v["a"]
            if not estado["qdr"] and "q" in v:
                e["q"] = v["q"]
        ext = {k: v for k, v in ext.items() if v}

    out = {
        "actualizado": (wid or {}).get("updatedAt") or base.strftime("%Y-%m-%dT%H:%M:%S"),
        "estado": estado, "wid": wid, "estaciones": estaciones, "diario": diar,
        "pronostico": pron, "embalses": emb, "ext": ext,
    }
    comparable = json.dumps(out, sort_keys=True, ensure_ascii=False)
    if previo:
        p = {k: v for k, v in previo.items() if k != "generado"}
        if json.dumps(p, sort_keys=True, ensure_ascii=False) == comparable:
            log("Sin cambios respecto a la descarga anterior.")
            return
    out["generado"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    destino.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    niv = {}
    for s in estaciones:
        niv[s.get("alertLevel")] = niv.get(s.get("alertLevel"), 0) + 1
    log("Guardado %s · estaciones %d %s · avisos/quebradas en %d centrales · estado %s"
        % (destino.name, len(estaciones), niv, len(ext), estado))


if __name__ == "__main__":
    main()
