#!/usr/bin/env python3
"""Descarga los datos en línea del SENAMHI y los guarda en data/datos.json.

Lo ejecuta GitHub Actions cada 30 minutos (ver .github/workflows/actualizar.yml).
Solo usa la biblioteca estándar de Python.

Fuentes:
  - Observatorio SENAMHI (API): estaciones hidrológicas, reporte diario de caudales,
    pronóstico a 5 días, embalses.
  - Observatorio SENAMHI (API) + IDESEP: aviso de lluvia a muy corto plazo (ahora, +1 h y +2 h),
    que el SENAMHI emite cada 10 minutos.
  - IDESEP (GeoServer WFS): aviso de lluvias intensas 24 h y activación de quebradas.
Con los polígonos de avisos y quebradas calcula, para cada central, si está dentro de un
aviso o cerca de una quebrada activada; así esos polígonos no se guardan en el repositorio.
Los polígonos de lluvia a muy corto plazo sí se guardan (recortados a Perú y simplificados)
porque el mapa los dibuja.

Modos:
  (sin opciones)  descarga todo.
  --rapido        solo la lluvia a muy corto plazo; reutiliza lo demás de data/datos.json.
  --auto          hace una descarga completa si pasaron 25 min desde la última; si no, --rapido.

Código de salida 1 si no se pudo obtener la lista de estaciones (no se modifica datos.json).
"""
import datetime as dt, json, os, pathlib, re, sys, time, urllib.error, urllib.parse, urllib.request

RAIZ = pathlib.Path(__file__).resolve().parent.parent
API = os.environ.get("SENAMHI_API", "https://servicios.senamhi.gob.pe/api/")
GEO = os.environ.get("SENAMHI_GEO", "https://idesep.senamhi.gob.pe/geoserver/")
WFS_AVISO = ("g_prono_pp_24h/ows?service=WFS&version=1.0.0&request=GetFeature"
             "&typeName=g_prono_pp_24h:view_aviso24h&outputFormat=application/json")
WFS_QUEBR = ("g_acti_quebrada/ows?service=WFS&version=1.0.0&request=GetFeature"
             "&typeName=g_acti_quebrada:view_av_activ_qdra&outputFormat=application/json"
             "&propertyName=nivel,nombdep,nombprov,nombdist,geom")
QUEBRADA_KM = 2.0
WFS_NC = ("g_nowcasting/ows?service=WFS&version=2.0.0&request=GetFeature&outputFormat=application/json"
          "&srsName=EPSG:4326&typeNames=g_nowcasting:view_nowcasting&cql_filter=%s&viewparams=%s")
NC_PRODUCTOS = (("actual", "currentConditions", "Ahora"), ("h1", "oneHourForecast", "+1 h"), ("h2", "twoHourForecast", "+2 h"))
PERU_BBOX = (-82.5, -18.8, -67.8, 0.8)          # lon_min, lat_min, lon_max, lat_max (con margen)
SIMPLIFICAR_GRADOS = 0.004                       # ~450 m: solo para dibujar; el cálculo usa los polígonos completos
COMPLETO_CADA_MIN = 25
ESTADO_LOCAL = RAIZ / "data" / "_estado_local.json"   # no se sube al repositorio
UA = {"User-Agent": "Mozilla/5.0 (compatible; MapaSEIN/1.0)", "Accept": "application/json,*/*", "Accept-Encoding": "gzip"}


def log(*a):
    print(*a, flush=True)


def get(url, timeout=60, intentos=3):
    """GET con reintentos. Alterna con y sin compresión gzip por si algún intermediario falla con una de las dos."""
    ultimo = None
    for k in range(intentos):
        cabeceras = dict(UA)
        if k % 2 == 1:
            cabeceras.pop("Accept-Encoding", None)
        t0 = time.time()
        try:
            req = urllib.request.Request(url, headers=cabeceras)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding", "").lower() == "gzip":
                    import gzip
                    raw = gzip.decompress(raw)
                datos = json.loads(raw.decode("utf-8"))
            log("  ok %.1f s, %d KB  %s" % (time.time() - t0, len(raw) // 1024, url.split("?")[0].split("/")[-1]))
            return datos
        except Exception as e:                                   # noqa: BLE001
            ultimo = e
            log("  intento %d/%d falló tras %.0f s (%s): %s -> %s" % (k + 1, intentos, time.time() - t0,
                "gzip" if k % 2 == 0 else "sin gzip", url[:100], e))
            time.sleep(3 * (k + 1))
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
    """{nombre_en_el_reporte: {"a": "Nivel N", "q": {"n","km","d"}}}"""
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
            ext[clave(c)] = e
    return ext


def clave(c):
    return c.get("rn") or c["n"]


# ---------------------------------------------------------------- lluvia a muy corto plazo
def parse_local(txt):
    """'11/12/2026 08:40 horas' (hora de Perú) -> '2026-12-11T08:40:00-05:00'"""
    m = re.search(r"(\d{2})/(\d{2})/(\d{4})\s+(\d{2}):(\d{2})", txt or "")
    return "%s-%s-%sT%s:%s:00-05:00" % (m.group(3), m.group(2), m.group(1), m.group(4), m.group(5)) if m else None


def simplificar_anillo(pts, tol):
    """Douglas-Peucker iterativo; conserva el anillo cerrado."""
    n = len(pts)
    if n <= 5:
        return pts
    marca = [False] * n
    marca[0] = marca[-1] = True
    pila = [(0, n - 1)]
    while pila:
        a, b = pila.pop()
        ax, ay, bx, by = pts[a][0], pts[a][1], pts[b][0], pts[b][1]
        dx, dy = bx - ax, by - ay
        lon2 = dx * dx + dy * dy
        mx, mi = -1.0, -1
        for i in range(a + 1, b):
            px, py = pts[i][0], pts[i][1]
            if lon2 == 0:
                d = math.hypot(px - ax, py - ay)
            else:
                t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / lon2))
                d = math.hypot(px - (ax + t * dx), py - (ay + t * dy))
            if d > mx:
                mx, mi = d, i
        if mx > tol and mi > 0:
            marca[mi] = True
            pila.append((a, mi))
            pila.append((mi, b))
    return [p for p, k in zip(pts, marca) if k]


def geom_dibujo(g, tol=SIMPLIFICAR_GRADOS):
    """Geometría simplificada y con 3 decimales, solo para dibujar. None si queda vacía."""
    def anillo(r):
        r = simplificar_anillo(r, tol)
        r = [[round(p[0], 3), round(p[1], 3)] for p in r]
        return r if len(r) >= 4 else None
    polys = [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]
    res = []
    for poly in polys:
        ext = anillo(poly[0])
        if not ext:
            continue
        res.append([ext] + [h for h in (anillo(h) for h in poly[1:]) if h])
    if not res:
        return None
    return {"type": "Polygon", "coordinates": res[0]} if len(res) == 1 else {"type": "MultiPolygon", "coordinates": res}


def en_peru(b):
    return not (b[2] < PERU_BBOX[0] or b[0] > PERU_BBOX[2] or b[3] < PERU_BBOX[1] or b[1] > PERU_BBOX[3])


def descargar_nowcasting():
    """Devuelve {'emision', 'prod': [...], 'completo': {k: [feature con geometría completa]}}"""
    rep = api("risks/nowcasting/report")
    prod, completo = [], {}
    for k, clave_api, etiqueta in NC_PRODUCTOS:
        p = rep.get(clave_api)
        if not p or not p.get("file"):
            raise RuntimeError("el reporte de muy corto plazo no trae %s" % clave_api)
        url = GEO + WFS_NC % (urllib.parse.quote("nivel>=1", safe=""), urllib.parse.quote("fichero:" + p["file"], safe=""))
        j = get(url, 90)
        feats = []
        for f in j.get("features", []):
            g, pr = f.get("geometry"), f.get("properties") or {}
            if not g or not pr.get("nivel"):
                continue
            b = bbox(g)
            if en_peru(b):
                feats.append({"n": int(pr["nivel"]), "a": pr.get("ppmin"), "b": pr.get("ppmax"), "g": g, "_bb": b})
        completo[k] = feats
        prod.append({"k": k, "t": etiqueta, "valido": parse_local(p.get("validDate")), "file": p["file"]})
    return {"emision": parse_local(rep.get("emissionDate")), "prod": prod, "completo": completo}


def nc_para_guardar(nc):
    poly = {}
    for k, feats in nc["completo"].items():
        lista = []
        for f in feats:
            g = geom_dibujo(f["g"])
            if g:
                lista.append({"n": f["n"], "a": f["a"], "b": f["b"], "g": g})
        poly[k] = lista
    return {"emision": nc["emision"], "prod": nc["prod"], "poly": poly}


def calcular_nc(centrales, nc):
    """{central: {"n": [nivel_ahora, nivel_1h, nivel_2h], "m": [mm_max, mm_max, mm_max]}} solo donde llueve."""
    res = {}
    for c in centrales:
        x, y = c["lon"], c["lat"]
        niv, mm = [0, 0, 0], [0, 0, 0]
        for i, (k, _, _) in enumerate(NC_PRODUCTOS):
            for f in nc["completo"].get(k, []):
                b = f["_bb"]
                if x < b[0] or x > b[2] or y < b[1] or y > b[3]:
                    continue
                if f["n"] > niv[i] and geom_contiene(f["g"], x, y):
                    niv[i], mm[i] = f["n"], f["b"]
        if any(niv):
            res[clave(c)] = {"n": niv, "m": mm}
    return res


def fusionar_nc(ext, nc_ext):
    for e in ext.values():
        e.pop("n", None)
        e.pop("m", None)
    for k, v in nc_ext.items():
        ext.setdefault(k, {}).update(v)
    return {k: v for k, v in ext.items() if v}


# ---------------------------------------------------------------- principal
def leer_json(ruta):
    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        return {}


def marcar_completo():
    try:
        ESTADO_LOCAL.write_text(json.dumps({"completo": dt.datetime.now(dt.timezone.utc).isoformat()}), encoding="utf-8")
    except OSError:
        pass


def toca_completo(previo):
    """True si hace falta una descarga completa (datos previos de otro esquema, o pasaron COMPLETO_CADA_MIN)."""
    if not (previo.get("nc") and previo.get("estaciones")):
        return True
    try:
        t = dt.datetime.fromisoformat(leer_json(ESTADO_LOCAL)["completo"])
        return (dt.datetime.now(dt.timezone.utc) - t).total_seconds() >= COMPLETO_CADA_MIN * 60
    except Exception:                                            # noqa: BLE001
        return True


def guardar(out, previo, destino):
    """Escribe datos.json solo si cambió algo además de la marca 'generado'. Devuelve True si escribió."""
    comparable = json.dumps(out, sort_keys=True, ensure_ascii=False)
    if previo:
        p = {k: v for k, v in previo.items() if k != "generado"}
        if json.dumps(p, sort_keys=True, ensure_ascii=False) == comparable:
            return False
    out["generado"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    destino.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return True


def modo_rapido(centrales, previo, destino):
    log("Modo rápido: solo lluvia a muy corto plazo…")
    estado = dict(previo.get("estado") or {})
    try:
        nc = descargar_nowcasting()
    except Exception as e:                                       # noqa: BLE001
        log("[ERROR] No se pudo obtener la lluvia a muy corto plazo: %s" % e)
        sys.exit(1)
    estado["nc"] = True
    nombres = {clave(c) for c in centrales}
    ext = fusionar_nc({k: dict(v) for k, v in (previo.get("ext") or {}).items() if k in nombres}, calcular_nc(centrales, nc))
    out = dict(previo)
    out.pop("generado", None)
    out.update({"estado": estado, "ext": ext, "nc": nc_para_guardar(nc)})
    if guardar(out, previo, destino):
        log("Guardado %s · lluvia a muy corto plazo de %s · %d centrales con lluvia" % (
            destino.name, nc["emision"], sum(1 for v in ext.values() if "n" in v)))
    else:
        log("Sin cambios respecto a la descarga anterior.")


def main():
    argv = sys.argv[1:]
    centrales = json.loads((RAIZ / "data" / "centrales.json").read_text(encoding="utf-8"))
    destino = RAIZ / "data" / "datos.json"
    previo = leer_json(destino) if destino.exists() else {}
    if "--rapido" in argv or ("--auto" in argv and not toca_completo(previo)):
        if previo.get("nc") and previo.get("estaciones"):
            return modo_rapido(centrales, previo, destino)
        log("No hay datos previos completos; se hace la descarga completa.")
    nombres = {clave(c) for c in centrales}
    prev_ext = {k: v for k, v in (previo.get("ext") or {}).items() if k in nombres}   # ignora el formato antiguo (por número)
    estado = {}

    def intentar(clave_estado, nombre_prev, fn):
        try:
            v = fn()
            estado[clave_estado] = True
            return v
        except Exception as e:                                   # noqa: BLE001
            estado[clave_estado] = False
            log("[!] %s no disponible: %s" % (clave_estado, e))
            return previo.get(nombre_prev)

    log("Descargando estaciones…")
    try:
        estaciones = api("hydrology/stations?product=MONITORING")
        estado["sta"] = True
    except Exception as e:                                       # noqa: BLE001
        log("[ERROR] No se pudo obtener la lista de estaciones: %s" % e)
        if os.environ.get("GITHUB_ACTIONS"):
            log("Posible bloqueo del SENAMHI hacia los servidores de GitHub (EE. UU.) o caída del servicio.")
        else:
            log("Revise la conexión a internet, el proxy o el cortafuegos de esta PC. Para un diagnóstico ejecute: python scripts/probar_conexion.py")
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

    log("Descargando lluvia a muy corto plazo (ahora, +1 h, +2 h)…")
    nc = intentar("nc", "_", descargar_nowcasting)
    if estado["nc"]:
        nc_ext, nc_out = calcular_nc(centrales, nc), nc_para_guardar(nc)
    else:                                                        # conserva lo previo de esa parte
        nc_ext = {k: {"n": v["n"], "m": v["m"]} for k, v in prev_ext.items() if "n" in v}
        nc_out = previo.get("nc")

    ext = calcular_ext(centrales, avisos if estado["aviso"] else None, quebradas if estado["qdr"] else None)
    for k, v in prev_ext.items():                                # si falla alguna fuente, conserva lo previo de esa parte
        e = ext.setdefault(k, {})
        if not estado["aviso"] and "a" in v:
            e["a"] = v["a"]
        if not estado["qdr"] and "q" in v:
            e["q"] = v["q"]
    ext = fusionar_nc(ext, nc_ext)

    out = {
        "actualizado": (wid or {}).get("updatedAt") or base.strftime("%Y-%m-%dT%H:%M:%S"),
        "estado": estado, "wid": wid, "estaciones": estaciones, "diario": diar,
        "pronostico": pron, "embalses": emb, "ext": ext, "nc": nc_out,
    }
    escrito = guardar(out, previo, destino)
    marcar_completo()
    if not escrito:
        log("Sin cambios respecto a la descarga anterior.")
        return
    niv = {}
    for s in estaciones:
        niv[s.get("alertLevel")] = niv.get(s.get("alertLevel"), 0) + 1
    log("Guardado %s · estaciones %d %s · avisos/quebradas/lluvia en %d centrales · estado %s"
        % (destino.name, len(estaciones), niv, len(ext), estado))


if __name__ == "__main__":
    main()
