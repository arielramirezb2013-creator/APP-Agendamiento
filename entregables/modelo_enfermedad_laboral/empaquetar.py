# -*- coding: utf-8 -*-
"""
Arma el ZIP listo para subir a GitHub (repositorio independiente) con la app construida, el motor, la consola,
los datos de ejemplo, el servidor opcional, los workflows de GitHub y la guía de despliegue.

Uso:  python empaquetar.py [--out ruta/del/paquete.zip]
"""
import argparse
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
RAIZ_ZIP = "modelo-enfermedad-laboral"
EXCLUIR_DIRS = {"__pycache__", ".pytest_cache", "datos", ".venv", "venv"}
EXCLUIR_EXT = {".pyc", ".pyo", ".zip", ".log", ".db"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(HERE / "modelo_enfermedad_laboral_v1.1.zip"))
    ap.add_argument("--sin-construir", action="store_true", help="no vuelve a ejecutar app/build_app.py")
    a = ap.parse_args()
    if not a.sin_construir:
        subprocess.run([sys.executable, str(HERE / "app" / "build_app.py")], check=True)
    app_html = HERE / "app" / "app_modelo_enfermedad_laboral.html"
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        def add(path: Path, arc: str):
            nonlocal n
            z.write(path, f"{RAIZ_ZIP}/{arc}")
            n += 1

        for carpeta in ["app", "core", "cli", "datos_sinteticos", "servidor", "docs"]:
            for p in sorted((HERE / carpeta).rglob("*")):
                if p.is_dir() or any(part in EXCLUIR_DIRS for part in p.relative_to(HERE).parts) or p.suffix in EXCLUIR_EXT:
                    continue
                add(p, p.relative_to(HERE).as_posix())
        add(HERE / "README.md", "README.md")
        add(HERE / "empaquetar.py", "empaquetar.py")
        add(app_html, "index.html")  # la app lista en la raíz del repositorio
        for wf in sorted((HERE / "despliegue" / "github" / "workflows").glob("*.yml")):
            add(wf, f".github/workflows/{wf.name}")
        add(HERE / "despliegue" / "render.yaml", "render.yaml")
        add(HERE / "despliegue" / "gitignore.txt", ".gitignore")
    print(f"OK → {out} ({out.stat().st_size/1024/1024:.1f} MB, {n} archivos)")


if __name__ == "__main__":
    main()
