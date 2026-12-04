# -*- coding: utf-8 -*-
"""
Prepara la carpeta pyodide/ que se publica junto a la app dentro de un artefacto de claude.ai.

Por qué: dentro de claude.ai la política de seguridad del artefacto solo permite descargar datos de la propia
procedencia del artefacto (no del CDN), y el servicio de artefactos solo sirve ciertas extensiones (.js, .json,
.wasm, .txt…): rechaza .zip y .whl. Por eso:
  * la biblioteca estándar se publica como python_stdlib.wasm (la app la indica con stdLibURL);
  * cada paquete (.whl / .zip) se publica renombrado a .wasm y en pyodide-lock.json su file_name queda como
    "<nombre>.wasm?x=.whl" (o ?x=.zip): la URL llega al servidor sin la consulta y Pyodide sigue reconociendo
    el formato del archivo por el sufijo. Los bytes no cambian, así que las sumas sha256 del lock siguen válidas.

Uso:
  python app/preparar_pyodide_artefacto.py --origen /ruta/a/pyodide-0.27.7/ --destino /ruta/salida/pyodide
  python app/preparar_pyodide_artefacto.py --descargar --destino /ruta/salida/pyodide   # baja los archivos del CDN

Luego publique index.html (la app construida) y la carpeta pyodide/ como archivos del artefacto.
"""
import argparse
import json
import shutil
import sys
import urllib.request
from pathlib import Path

PYODIDE_VERSION = "0.27.7"
CDN = f"https://cdn.jsdelivr.net/pyodide/v{PYODIDE_VERSION}/full/"
BASE = ["pyodide.js", "pyodide.asm.js", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json"]
PAQUETES = ["pandas", "scikit-learn"]


def cerradura(lock: dict, raices: list[str]) -> list[str]:
    pk = lock["packages"]; need: list[str] = []; stack = list(raices)
    while stack:
        n = stack.pop(); key = n if n in pk else n.lower().replace("_", "-")
        if key in need:
            continue
        need.append(key); stack.extend(pk[key]["depends"])
    return sorted(need)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--origen", help="carpeta con la distribución de Pyodide (full)")
    ap.add_argument("--descargar", action="store_true", help="descargar los archivos necesarios del CDN")
    ap.add_argument("--destino", required=True, help="carpeta pyodide/ de salida")
    a = ap.parse_args()
    dst = Path(a.destino); dst.mkdir(parents=True, exist_ok=True)

    def obtener(nombre: str) -> bytes:
        if a.origen:
            return (Path(a.origen) / nombre).read_bytes()
        if a.descargar:
            print("descargando", nombre); return urllib.request.urlopen(CDN + nombre, timeout=120).read()
        sys.exit("indique --origen o --descargar")

    lock = json.loads(obtener("pyodide-lock.json"))
    if lock["info"]["version"] != PYODIDE_VERSION:
        print(f"AVISO: el lock es de Pyodide {lock['info']['version']}, la app espera {PYODIDE_VERSION}")
    need = cerradura(lock, PAQUETES)
    total = 0
    for f in ["pyodide.js", "pyodide.asm.js", "pyodide.asm.wasm"]:
        data = obtener(f); (dst / f).write_bytes(data); total += len(data)
    data = obtener("python_stdlib.zip"); (dst / "python_stdlib.wasm").write_bytes(data); total += len(data)
    for k in need:
        p = lock["packages"][k]; orig = p["file_name"]; raiz, ext = orig.rsplit(".", 1)
        nuevo = f"{raiz}.wasm"
        data = obtener(orig); (dst / nuevo).write_bytes(data); total += len(data)
        p["file_name"] = f"{nuevo}?x=.{ext}"
    (dst / "pyodide-lock.json").write_text(json.dumps(lock, ensure_ascii=False), encoding="utf-8")
    print(f"OK → {dst} · {len(need)} paquetes ({', '.join(need)}) · {total/1e6:.1f} MB")


if __name__ == "__main__":
    main()
