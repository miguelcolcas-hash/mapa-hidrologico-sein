#!/usr/bin/env python3
"""Prueba rápida de conexión con el SENAMHI. Ejecute:  python scripts/probar_conexion.py
Copie y pegue todo lo que imprime si necesita ayuda. Solo usa la biblioteca estándar."""
import os, platform, sys, time, urllib.request

PRUEBAS = [
    ("API estado",      "https://servicios.senamhi.gob.pe/api/hydrology/widgets/monitoring"),
    ("API estaciones",  "https://servicios.senamhi.gob.pe/api/hydrology/stations?product=MONITORING"),
    ("API pronóstico",  "https://servicios.senamhi.gob.pe/api/hydrology/forecasts"),
    ("Avisos 24 h",     "https://idesep.senamhi.gob.pe/geoserver/g_prono_pp_24h/ows?service=WFS&version=1.0.0&request=GetFeature"
                        "&typeName=g_prono_pp_24h:view_aviso24h&outputFormat=application/json&maxFeatures=1"),
]
print("Python", sys.version.split()[0], "|", platform.platform())
print("Proxy detectado por Python:", urllib.request.getproxies() or "ninguno")
print("Variables HTTP(S)_PROXY:", {k: v for k, v in os.environ.items() if k.upper() in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY")} or "ninguna")
print()
ok = 0
for nombre, url in PRUEBAS:
    for gz in (True, False):
        t0 = time.time()
        try:
            h = {"User-Agent": "Mozilla/5.0 (compatible; MapaSEIN/1.0)", "Accept": "application/json,*/*"}
            if gz:
                h["Accept-Encoding"] = "gzip"
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=25) as r:
                cuerpo = r.read()
                print("%-15s %-9s OK   %s  %.1f s  %d KB  codificación=%s" % (nombre, "con gzip" if gz else "sin gzip", r.status,
                      time.time() - t0, len(cuerpo) // 1024, r.headers.get("Content-Encoding", "ninguna")))
            ok += 1
        except Exception as e:                                   # noqa: BLE001
            print("%-15s %-9s FALLA tras %.0f s: %s" % (nombre, "con gzip" if gz else "sin gzip", time.time() - t0, e))
print("\nResultado: %d de %d pruebas correctas" % (ok, len(PRUEBAS) * 2))
