# -*- coding: utf-8 -*-
"""
Servidor opcional del Modelo predictivo de enfermedad laboral (FastAPI + SQLite).

Qué hace:
  1. Sirve la app (app/app_modelo_enfermedad_laboral.html) en "/".
  2. Guarda y lee las corridas (resultados) por empresa, para que todo el equipo las comparta.
  3. /api/interpretar: pide a Claude la lectura ejecutiva de una corrida. La clave de la API
     (ANTHROPIC_API_KEY) vive únicamente aquí, en el servidor; el navegador nunca la ve.

La app funciona sin este servidor (guarda en el navegador y, dentro de claude.ai, en la nube de Claude).
Este servidor agrega: almacenamiento central por empresa + interpretación con IA fuera de claude.ai.

Variables de entorno (ver .env.example):
  DATA_DIR            carpeta de la base de datos SQLite (por defecto ./datos)
  API_TOKEN           si se define, todas las rutas /api/* exigen "Authorization: Bearer <token>"
  CORS_ORIGINS        orígenes permitidos separados por coma (por defecto "*"); p. ej. https://usuario.github.io
  ANTHROPIC_API_KEY   clave de la API de Claude (solo para /api/interpretar)
  CLAUDE_MODEL        modelo a usar (por defecto claude-opus-5-5)
  APP_HTML            ruta del HTML de la app (por defecto ../app/app_modelo_enfermedad_laboral.html)
  MAX_BODY_MB         tamaño máximo de una corrida en MB (por defecto 80)
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import unicodedata
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

VERSION = "1.1.0"
HERE = Path(__file__).resolve().parent
APP_HTML = Path(os.environ.get("APP_HTML", HERE.parent / "app" / "app_modelo_enfermedad_laboral.html"))
DATA_DIR = Path(os.environ.get("DATA_DIR", HERE / "datos"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "corridas.db"
API_TOKEN = os.environ.get("API_TOKEN", "").strip()
CORS_ORIGINS = [o.strip() for o in os.environ.get("CORS_ORIGINS", "*").split(",") if o.strip()] or ["*"]
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
MAX_BODY_MB = float(os.environ.get("MAX_BODY_MB", "80"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("modelo_el")

app = FastAPI(title="Modelo predictivo de enfermedad laboral · servidor", version=VERSION, docs_url="/api/docs", openapi_url="/api/openapi.json")
app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_credentials=False, allow_methods=["*"], allow_headers=["*"])

# --------------------------------------------------------------------------- utilidades
def slugify(v: Any) -> str:
    s = unicodedata.normalize("NFD", str(v or ""))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn").lower().strip()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return (s or "sin-empresa")[:60]


def ahora_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_db_lock = threading.Lock()


def _conectar() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    return con


@contextmanager
def db():
    with _db_lock:
        con = _conectar()
        try:
            yield con
            con.commit()
        finally:
            con.close()


def iniciar_db() -> None:
    with db() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS corridas (
              id TEXT PRIMARY KEY,
              empresa TEXT NOT NULL,
              empresa_slug TEXT NOT NULL,
              fecha TEXT NOT NULL,
              fecha_corte TEXT,
              notas TEXT,
              poblacion INTEGER,
              horizontes TEXT,
              kpis TEXT,
              resumen TEXT,
              interpretacion TEXT,
              meta TEXT,
              resultados TEXT,
              creado_en TEXT NOT NULL,
              actualizado_en TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS ix_corridas_empresa ON corridas(empresa_slug, fecha DESC);
            CREATE INDEX IF NOT EXISTS ix_corridas_fecha ON corridas(fecha DESC);
            """
        )


iniciar_db()

CAMPOS_META = ["version_registro", "app_version", "motor_version", "ventana_datos", "fuentes", "config", "roles_usados", "origen_importacion"]


def fila_a_compacto(r: sqlite3.Row) -> dict:
    meta = json.loads(r["meta"] or "{}")
    out = {
        "id": r["id"], "empresa": r["empresa"], "empresa_slug": r["empresa_slug"], "fecha": r["fecha"], "fecha_corte": r["fecha_corte"],
        "notas": r["notas"], "poblacion": r["poblacion"], "horizontes": json.loads(r["horizontes"] or "[]"), "kpis": json.loads(r["kpis"] or "{}"),
        "resumen": json.loads(r["resumen"] or "null"), "interpretacion": r["interpretacion"], "creado_en": r["creado_en"], "actualizado_en": r["actualizado_en"],
    }
    out.update(meta)
    return out


# --------------------------------------------------------------------------- seguridad
def verificar_token(authorization: Optional[str] = Header(default=None)) -> None:
    if not API_TOKEN:
        return
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Falta el token de acceso (Authorization: Bearer …)")
    if authorization.split(" ", 1)[1].strip() != API_TOKEN:
        raise HTTPException(status_code=403, detail="Token de acceso inválido")


# --------------------------------------------------------------------------- modelos de entrada
class Interpretacion(BaseModel):
    interpretacion: str = Field(min_length=1, max_length=200_000)


class PedidoInterpretacion(BaseModel):
    resumen: dict
    empresa: Optional[str] = None


# --------------------------------------------------------------------------- app estática
@app.get("/", include_in_schema=False)
@app.get("/app", include_in_schema=False)
def servir_app():
    if not APP_HTML.exists():
        return PlainTextResponse(
            "La app no está construida. Ejecute `python app/build_app.py` o defina APP_HTML.", status_code=404
        )
    return FileResponse(APP_HTML, media_type="text/html")


# --------------------------------------------------------------------------- API
@app.get("/api/salud", dependencies=[Depends(verificar_token)])
def salud():
    with db() as con:
        n = con.execute("SELECT COUNT(*) FROM corridas").fetchone()[0]
        e = con.execute("SELECT COUNT(DISTINCT empresa_slug) FROM corridas").fetchone()[0]
    return {"ok": True, "version": VERSION, "corridas": n, "empresas": e, "interpretacion_disponible": bool(os.environ.get("ANTHROPIC_API_KEY")), "modelo": CLAUDE_MODEL, "app_disponible": APP_HTML.exists()}


@app.get("/api/empresas", dependencies=[Depends(verificar_token)])
def empresas():
    with db() as con:
        rows = con.execute(
            "SELECT empresa_slug, MAX(empresa) AS empresa, COUNT(*) AS n_corridas, MAX(fecha) AS ultima_fecha FROM corridas GROUP BY empresa_slug ORDER BY ultima_fecha DESC"
        ).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/resultados", dependencies=[Depends(verificar_token)])
def listar(empresa: Optional[str] = Query(default=None, description="slug de la empresa"), limit: int = Query(default=200, ge=1, le=2000)):
    with db() as con:
        if empresa:
            rows = con.execute("SELECT * FROM corridas WHERE empresa_slug = ? ORDER BY fecha DESC LIMIT ?", (slugify(empresa), limit)).fetchall()
        else:
            rows = con.execute("SELECT * FROM corridas ORDER BY fecha DESC LIMIT ?", (limit,)).fetchall()
    return [fila_a_compacto(r) for r in rows]


@app.get("/api/empresas/{empresa}/resultados", dependencies=[Depends(verificar_token)])
def listar_empresa(empresa: str, limit: int = Query(default=200, ge=1, le=2000)):
    return listar(empresa=empresa, limit=limit)


@app.post("/api/empresas/{empresa}/resultados", status_code=201, dependencies=[Depends(verificar_token)])
async def guardar(empresa: str, request: Request):
    cuerpo = await request.body()
    if len(cuerpo) > MAX_BODY_MB * 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"La corrida supera {MAX_BODY_MB:.0f} MB")
    try:
        rec = json.loads(cuerpo)
    except Exception:
        raise HTTPException(status_code=400, detail="JSON inválido")
    if not isinstance(rec, dict) or not rec.get("id") or not isinstance(rec.get("resultados"), dict):
        raise HTTPException(status_code=400, detail="La corrida debe traer 'id' y 'resultados'")
    nombre = (rec.get("empresa") or empresa or "Sin empresa").strip()[:120]
    slug = slugify(rec.get("empresa_slug") or nombre or empresa)
    meta = {k: rec.get(k) for k in CAMPOS_META if k in rec}
    R = rec["resultados"]
    horizontes = rec.get("horizontes") or sorted(int(h) for h in (R.get("horizontes") or {}).keys())
    ahora = ahora_iso()
    with db() as con:
        existe = con.execute("SELECT creado_en FROM corridas WHERE id = ?", (rec["id"],)).fetchone()
        con.execute(
            """INSERT OR REPLACE INTO corridas (id, empresa, empresa_slug, fecha, fecha_corte, notas, poblacion, horizontes, kpis, resumen, interpretacion, meta, resultados, creado_en, actualizado_en)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                str(rec["id"])[:80], nombre, slug, str(rec.get("fecha") or ahora), rec.get("fecha_corte") or R.get("fecha_corte"), (rec.get("notas") or "")[:500],
                rec.get("poblacion") or R.get("poblacion_prediccion"), json.dumps(horizontes), json.dumps(rec.get("kpis") or {}, ensure_ascii=False),
                json.dumps(rec.get("resumen"), ensure_ascii=False), rec.get("interpretacion"), json.dumps(meta, ensure_ascii=False, default=str),
                json.dumps(R, ensure_ascii=False, default=str), existe["creado_en"] if existe else ahora, ahora,
            ),
        )
        row = con.execute("SELECT * FROM corridas WHERE id = ?", (rec["id"],)).fetchone()
    log.info("corrida guardada: %s · %s · %.1f MB", rec["id"], nombre, len(cuerpo) / 1e6)
    return fila_a_compacto(row)


@app.get("/api/resultados/{id}", dependencies=[Depends(verificar_token)])
def obtener(id: str):
    with db() as con:
        row = con.execute("SELECT * FROM corridas WHERE id = ?", (id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Corrida no encontrada")
    out = fila_a_compacto(row)
    out["resultados"] = json.loads(row["resultados"])
    return out


@app.put("/api/resultados/{id}/interpretacion", dependencies=[Depends(verificar_token)])
def guardar_interpretacion(id: str, body: Interpretacion):
    with db() as con:
        cur = con.execute("UPDATE corridas SET interpretacion = ?, actualizado_en = ? WHERE id = ?", (body.interpretacion, ahora_iso(), id))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Corrida no encontrada")
    return {"ok": True}


@app.delete("/api/resultados/{id}", status_code=204, dependencies=[Depends(verificar_token)])
def eliminar(id: str):
    with db() as con:
        cur = con.execute("DELETE FROM corridas WHERE id = ?", (id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Corrida no encontrada")
    return Response(status_code=204)


# --------------------------------------------------------------------------- interpretación con Claude
SISTEMA = (
    "Eres un experto en seguridad y salud en el trabajo (SG-SST, Colombia) y en ciencia de datos. "
    "Respondes en español, en Markdown, con viñetas y cifras; no inventas datos que no estén en el JSON y aclaras cuándo una cifra es estimación o extrapolación."
)
PROMPT = """A continuación recibes, en JSON, el resumen de un modelo predictivo de enfermedad laboral y ausentismo entrenado con las bases de una empresa (planta de personal, incapacidades, PVE, accidentes de trabajo, enfermedad laboral). Redacta una interpretación ejecutiva para la gerencia y el equipo de SST con estos apartados:
1. Calidad del modelo y de los datos (qué tan confiable es cada horizonte: AUC, PR-AUC frente a prevalencia, lift, modo directo o extrapolado, avisos de la bitácora).
2. Hallazgos principales: cargos, plantas/sedes y patologías con mayor riesgo de enfermedad laboral y de ausentismo en 12, 36 y 60 meses, con los números clave (casos esperados, probabilidad media, riesgo relativo).
3. Factores que más pesan en el modelo y cómo se relacionan con la vigilancia epidemiológica.
4. Recomendaciones concretas y priorizadas para el SG-SST y los PVE (intervenciones por decil de riesgo, cargos/plantas a intervenir, exámenes y tamizajes, control de peligros, ajustes de tarea), con horizonte de implementación.
5. Limitaciones y próximos pasos (datos faltantes, sesgos, validación, actualización del modelo).

Empresa: {empresa}

JSON:
{json}"""


@app.post("/api/interpretar", dependencies=[Depends(verificar_token)])
def interpretar(pedido: PedidoInterpretacion):
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise HTTPException(status_code=503, detail="El servidor no tiene ANTHROPIC_API_KEY configurada; la interpretación con IA no está disponible")
    try:
        import anthropic
    except ImportError:
        raise HTTPException(status_code=503, detail="Falta el paquete 'anthropic' en el servidor (pip install anthropic)")
    texto_json = json.dumps(pedido.resumen, ensure_ascii=False)
    if len(texto_json) > 600_000:
        raise HTTPException(status_code=413, detail="El resumen es demasiado grande para interpretarlo")
    cliente = anthropic.Anthropic()
    t0 = time.time()
    try:
        # Streaming con mensaje final: evita tiempos de espera en respuestas largas. "fallbacks" reintenta en un
        # modelo sustituto si el modelo principal rechaza la solicitud por política.
        with cliente.beta.messages.stream(
            model=CLAUDE_MODEL,
            max_tokens=16000,
            thinking={"type": "adaptive"},
            output_config={"effort": "high"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=SISTEMA,
            messages=[{"role": "user", "content": PROMPT.format(empresa=(pedido.empresa or "no indicada"), json=texto_json)}],
        ) as stream:
            mensaje = stream.get_final_message()
    except anthropic.AuthenticationError as e:
        raise HTTPException(status_code=502, detail=f"La clave de la API de Claude no es válida: {e.message}")
    except anthropic.RateLimitError:
        raise HTTPException(status_code=429, detail="Límite de uso de la API de Claude alcanzado; intente de nuevo en unos minutos")
    except anthropic.APIStatusError as e:
        raise HTTPException(status_code=502, detail=f"Error de la API de Claude ({e.status_code}): {e.message}")
    except anthropic.APIConnectionError as e:
        raise HTTPException(status_code=502, detail=f"No se pudo conectar con la API de Claude: {e}")
    if mensaje.stop_reason == "refusal":
        raise HTTPException(status_code=502, detail="Claude declinó generar la interpretación para este contenido")
    texto = "".join(b.text for b in mensaje.content if getattr(b, "type", "") == "text")
    if mensaje.stop_reason == "max_tokens":
        texto += "\n\n[respuesta truncada]"
    log.info("interpretación generada en %.1f s (%s, %s tokens de salida)", time.time() - t0, mensaje.model, mensaje.usage.output_tokens)
    return {"texto": texto, "modelo": mensaje.model, "segundos": round(time.time() - t0, 1)}


if __name__ == "__main__":  # python main.py
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), reload=False)
