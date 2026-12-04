# -*- coding: utf-8 -*-
"""Incrusta core/modelo_el.py en template_app.html y produce app_modelo_enfermedad_laboral.html (archivo único)."""
from pathlib import Path

HERE = Path(__file__).resolve().parent
core = (HERE.parent / "core" / "modelo_el.py").read_text(encoding="utf-8")
assert "</script" not in core.lower(), "El núcleo no puede contener '</script>'"
tpl = (HERE / "template_app.html").read_text(encoding="utf-8")
out = tpl.replace("__PY_CORE__", core, 1)
dst = HERE / "app_modelo_enfermedad_laboral.html"
dst.write_text(out, encoding="utf-8")
print(f"OK → {dst} ({dst.stat().st_size/1024:.0f} KB)")
