# -*- coding: utf-8 -*-
"""
modelo_el.py · Núcleo del modelo predictivo de enfermedad laboral y ausentismo
=============================================================================

Motor independiente del entorno (corre en CPython y en Pyodide/navegador).
Generaliza la lógica del estudio Postobón (features en ventanas <= fecha de corte,
etiquetas por horizonte, Random Forest balanceado) a cualquier empresa:

  * Detecta automáticamente el rol de cada base (planta de personal, incapacidades,
    PVE, accidentes de trabajo, enfermedad laboral) y el significado de cada columna.
  * Construye cohortes temporales (fecha de corte t0) con features calculadas SOLO con
    información <= t0 y etiquetas observadas en (t0, t0 + horizonte].
  * Entrena modelos para 12, 36 y 60 meses:
        - Enfermedad laboral (objetivo principal)
        - Ausentismo alto por incapacidad
        - Patologías (grupos CIE-10) que generan incapacidad
  * Agrega el riesgo por cargo, planta, área y patología, y arma tablas listas
    para Excel y datos listos para graficar.

Sin dependencias fuera de numpy / pandas / scikit-learn.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
import warnings
from datetime import datetime

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

VERSION = "1.0.0"
HORIZONTES = [12, 36, 60]
ROLES = ["planta", "incapacidades", "pve", "accidentes", "enfermedad_laboral"]
ROL_LABELS = {
    "planta": "Planta de personal",
    "incapacidades": "Incapacidades / ausentismo",
    "pve": "PVE (vigilancia epidemiológica)",
    "accidentes": "Accidentes de trabajo",
    "enfermedad_laboral": "Enfermedad laboral calificada",
}

# ---------------------------------------------------------------------------
# 1. Utilidades de texto, fechas y columnas
# ---------------------------------------------------------------------------

def norm_text(s) -> str:
    """Minúsculas, sin tildes, solo [a-z0-9_]."""
    if s is None or (isinstance(s, float) and math.isnan(s)):
        return ""
    s = str(s)
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    s = s.strip().lower()
    s = re.sub(r"[^a-z0-9]+", "_", s)
    return re.sub(r"_+", "_", s).strip("_")


def norm_cols(df: pd.DataFrame) -> pd.DataFrame:
    seen = {}
    new = []
    for c in df.columns:
        b = norm_text(c) or "col"
        if b in seen:
            seen[b] += 1
            b = f"{b}_{seen[b]}"
        else:
            seen[b] = 0
        new.append(b)
    df = df.copy()
    df.columns = new
    return df


def upcat(s: pd.Series) -> pd.Series:
    out = s.astype(object).where(s.notna(), None)
    out = out.map(lambda v: re.sub(r"\s+", " ", str(v)).strip().upper() if v is not None else None)
    out = out.replace({"": None, "NAN": None, "NONE": None, "NULL": None, "N/A": None, "NA": None})
    return out


def normalize_id(s: pd.Series) -> pd.Series:
    out = s.astype(object).where(s.notna(), None)

    def _f(v):
        if v is None:
            return None
        t = str(v).strip()
        t = re.sub(r"\.0$", "", t)
        t = re.sub(r"[^0-9A-Za-z]", "", t)
        return t.upper() if t else None

    return out.map(_f)


def _excel_serial_to_datetime(num: pd.Series) -> pd.Series:
    return pd.to_datetime(num, unit="D", origin="1899-12-30", errors="coerce")


def parse_dates(s: pd.Series):
    """Devuelve (serie datetime, tasa de parseo). Prueba dd/mm, mm/dd y seriales Excel."""
    if pd.api.types.is_datetime64_any_dtype(s):
        d = pd.to_datetime(s, errors="coerce")
        return d, float(d.notna().mean())
    raw = s.copy()
    asnum = pd.to_numeric(raw, errors="coerce")
    frac_num = float(asnum.notna().mean())
    cands = []
    txt = raw.astype(object).where(raw.notna(), None).map(lambda v: None if v is None else str(v).strip())
    for dayfirst in (True, False):
        try:
            d = pd.to_datetime(txt, errors="coerce", dayfirst=dayfirst, format="mixed")
        except Exception:
            d = pd.to_datetime(txt, errors="coerce", dayfirst=dayfirst)
        cands.append((float(d.notna().mean()), d))
    if frac_num > 0.5:
        ok = asnum.between(20000, 80000)  # 1954..2119 aprox.
        if ok.mean() > 0.5:
            d = _excel_serial_to_datetime(asnum.where(ok))
            cands.append((float(d.notna().mean()), d))
    cands.sort(key=lambda x: x[0], reverse=True)
    rate, d = cands[0]
    d = d.where((d.dt.year >= 1950) & (d.dt.year <= 2100))
    return d, float(d.notna().mean())


def months_between(a: pd.Series, b) -> pd.Series:
    """Meses (float) entre a y b (b puede ser escalar)."""
    delta = (pd.to_datetime(b) - pd.to_datetime(a)).dt.days
    return delta / 30.4375


def add_months(ts: pd.Timestamp, m: int) -> pd.Timestamp:
    return pd.Timestamp(ts) + pd.DateOffset(months=int(m))


def detect_header_row(rows, max_scan=15):
    """Recibe lista de listas (crudo) y devuelve el índice de la fila encabezado."""
    best, best_score = 0, -1
    for i, r in enumerate(rows[:max_scan]):
        cells = [c for c in r if c is not None and str(c).strip() != ""]
        if not cells:
            continue
        n_text = sum(1 for c in cells if not re.fullmatch(r"[-+]?\d+(\.\d+)?", str(c).strip()))
        n_unique = len(set(str(c).strip().lower() for c in cells))
        score = n_text * 2 + n_unique + len(cells)
        # penalizar filas con pocas celdas respecto a la fila más ancha
        if score > best_score:
            best, best_score = i, score
    return best


def table_from_rows(rows) -> pd.DataFrame:
    """Construye DataFrame a partir de lista de listas detectando encabezado."""
    rows = [list(r) for r in rows if r is not None]
    if not rows:
        return pd.DataFrame()
    h = detect_header_row(rows)
    header = [str(c).strip() if c is not None and str(c).strip() != "" else f"col_{j+1}" for j, c in enumerate(rows[h])]
    width = len(header)
    data = []
    for r in rows[h + 1:]:
        r = list(r)[:width] + [None] * max(0, width - len(r))
        if all(c is None or str(c).strip() == "" for c in r):
            continue
        data.append(r)
    df = pd.DataFrame(data, columns=header)
    df = df.replace({"": None})
    df = df.dropna(axis=1, how="all")
    return norm_cols(df)


def read_any(path, sheet=None) -> pd.DataFrame:
    """Lector para CPython: Excel (todas las hojas → la de más filas) o CSV."""
    p = str(path)
    if p.lower().endswith((".csv", ".txt")):
        for enc in ("utf-8-sig", "latin-1"):
            try:
                raw = pd.read_csv(p, header=None, dtype=object, encoding=enc, sep=None, engine="python")
                break
            except Exception:
                raw = None
        if raw is None:
            raise ValueError(f"No se pudo leer {p}")
        return table_from_rows(raw.where(raw.notna(), None).values.tolist())
    xls = pd.ExcelFile(p)
    names = xls.sheet_names if sheet is None else [sheet]
    best, best_n = None, -1
    for sn in names:
        raw = pd.read_excel(xls, sheet_name=sn, header=None, dtype=object)
        if raw.shape[0] > best_n:
            best, best_n = raw, raw.shape[0]
    rows = best.where(best.notna(), None).values.tolist()
    return table_from_rows(rows)


# ---------------------------------------------------------------------------
# 2. Catálogo de campos y detección automática
# ---------------------------------------------------------------------------

COMMON_FIELDS = {
    "id": dict(label="Identificación del trabajador", syn=["cedula", "cc", "documento", "nro_documento", "no_documento", "numero_documento",
                                                          "identificacion", "no_identificacion", "num_identificacion", "id_trabajador", "id_empleado",
                                                          "codigo_empleado", "cod_empleado", "nit", "dni", "id", "numero_de_documento", "numero_identificacion",
                                                          "documento_identidad", "cedula_trabajador", "no_cedula", "numero_cedula", "identificacion_trabajador"], kind="id"),
    "cargo": dict(label="Cargo", syn=["cargo", "puesto", "ocupacion", "oficio", "denominacion_cargo", "nombre_cargo", "cargo_actual", "posicion", "rol", "puesto_trabajo"], kind="cat"),
    "planta": dict(label="Planta / sede / centro de trabajo", syn=["planta", "sede", "centro_trabajo", "centro_de_trabajo", "centro", "ubicacion", "division",
                                                                    "unidad", "ciudad", "localidad", "sucursal", "agencia", "sitio", "lugar_trabajo", "instalacion", "fabrica", "operacion"], kind="cat"),
    "area": dict(label="Área / proceso", syn=["area", "proceso", "departamento", "seccion", "gerencia", "dependencia", "unidad_negocio", "subarea", "linea"], kind="cat"),
    "regional": dict(label="Regional / zona", syn=["regional", "zona", "region", "territorio", "distrito"], kind="cat"),
    "sociedad": dict(label="Sociedad / empresa", syn=["sociedad", "empresa", "compania", "razon_social", "entidad", "empleador", "filial"], kind="cat"),
}

PLANTA_FIELDS = dict(COMMON_FIELDS)
PLANTA_FIELDS.update({
    "sexo": dict(label="Sexo", syn=["sexo", "genero"], kind="cat"),
    "fecha_nacimiento": dict(label="Fecha de nacimiento", syn=["fecha_nacimiento", "fecha_de_nacimiento", "nacimiento", "fec_nacimiento", "f_nacimiento"], kind="date"),
    "edad": dict(label="Edad", syn=["edad", "edad_anos", "anos"], kind="num"),
    "fecha_ingreso": dict(label="Fecha de ingreso", syn=["fecha_ingreso", "fecha_de_ingreso", "ingreso", "fec_ingreso", "f_ingreso", "fecha_vinculacion", "vinculacion", "fecha_contratacion", "fecha_inicio_contrato", "fecha_alta"], kind="date"),
    "fecha_retiro": dict(label="Fecha de retiro", syn=["fecha_retiro", "fecha_de_retiro", "retiro", "fec_retiro", "f_retiro", "fecha_salida", "fecha_terminacion", "fecha_baja", "fecha_fin_contrato", "fecha_egreso"], kind="date"),
    "tipo_contrato": dict(label="Tipo de contrato", syn=["tipo_contrato", "tipo_de_contrato", "contrato", "modalidad", "tipo_vinculacion", "clase_contrato"], kind="cat"),
    "estado": dict(label="Estado (activo/retirado)", syn=["estado", "estado_empleado", "situacion", "status", "activo", "condicion_laboral"], kind="cat"),
    "turno": dict(label="Turno", syn=["turno", "jornada", "horario"], kind="cat"),
    "antiguedad": dict(label="Antigüedad (años)", syn=["antiguedad", "antiguedad_anos", "anos_servicio", "tiempo_servicio"], kind="num"),
})

INC_FIELDS = dict(COMMON_FIELDS)
INC_FIELDS.update({
    "fecha_inicio": dict(label="Fecha inicio incapacidad", syn=["fecha_inicio", "inicio", "fecha_inicial", "desde", "fecha_incapacidad", "fecha_inicio_incapacidad", "f_inicio", "fec_inicio", "fecha_desde", "inicio_incapacidad", "fecha"], kind="date"),
    "fecha_fin": dict(label="Fecha fin incapacidad", syn=["fecha_fin", "fin", "final", "fecha_final", "hasta", "fecha_fin_incapacidad", "f_fin", "fec_fin", "fecha_hasta", "fin_incapacidad", "fecha_terminacion"], kind="date"),
    "dias": dict(label="Días de incapacidad", syn=["dias", "total_dias", "dias_incapacidad", "duracion", "no_dias", "n_dias", "numero_dias", "dias_totales", "total_dias_absentismo", "total_dias_ausentismo", "dias_ausencia", "dias_perdidos", "cantidad_dias", "dias_calendario"], kind="num"),
    "diagnostico_codigo": dict(label="Código CIE-10", syn=["cie", "cie10", "cie_10", "codigo_cie", "codigo_cie10", "cod_cie", "codigo_diagnostico", "cod_diagnostico", "dx", "cod_dx", "codigo_dx", "diagnostico_cie", "cie_10_codigo", "codigo"], kind="cie"),
    "diagnostico_desc": dict(label="Descripción diagnóstico", syn=["diagnostico", "descripcion_diagnostico", "nombre_diagnostico", "enfermedad", "dx_descripcion", "descripcion_dx", "patologia", "diagnostico_principal", "descripcion", "desc_diagnostico"], kind="text"),
    "origen": dict(label="Origen / tipo (EG, AT, EL, licencia)", syn=["origen", "tipo_incapacidad", "tipo", "contingencia", "clase", "causa", "tipo_ausencia", "tipo_de_incapacidad", "clase_incapacidad", "origen_incapacidad", "tipo_evento", "motivo", "concepto", "tipo_novedad", "novedad"], kind="cat"),
    "prorroga": dict(label="Prórroga (sí/no)", syn=["prorroga", "es_prorroga", "prorrogas", "tipo_prorroga"], kind="cat"),
})

PVE_FIELDS = dict(COMMON_FIELDS)
PVE_FIELDS.update({
    "fecha": dict(label="Fecha de evaluación / seguimiento", syn=["fecha_evaluacion", "fecha", "fecha_valoracion", "fecha_examen", "fecha_seguimiento", "fecha_ingreso_pve", "fecha_registro", "periodo", "fecha_tamizaje", "fecha_encuesta", "fecha_aplicacion", "ano", "anio", "vigencia"], kind="date"),
    "programa": dict(label="Programa de vigilancia (osteomuscular, auditivo, ...)", syn=["programa", "pve", "sistema_vigilancia", "sve", "riesgo", "tipo_pve", "programa_vigilancia", "tipo_riesgo", "peligro", "factor_riesgo", "sistema", "tipo_programa"], kind="cat"),
    "clasificacion": dict(label="Clasificación (sano / sintomático / sospechoso / caso)", syn=["clasificacion", "resultado", "condicion", "estado_salud", "diagnostico_pve", "categoria", "concepto", "calificacion", "nivel", "estado", "clasificacion_caso", "tipo_caso", "condicion_salud", "resultado_evaluacion", "semaforo", "nivel_riesgo", "grupo", "estatus", "status"], kind="cat"),
    "segmento": dict(label="Segmento corporal / síntoma", syn=["segmento", "parte_cuerpo", "sintoma", "zona", "segmento_corporal", "region_corporal", "sintomas", "molestia", "localizacion"], kind="cat"),
    "diagnostico_codigo": dict(label="Código CIE-10 (si aplica)", syn=["cie", "cie10", "cie_10", "codigo_cie", "codigo_diagnostico", "dx", "cod_dx"], kind="cie"),
})

AT_FIELDS = dict(COMMON_FIELDS)
AT_FIELDS.update({
    "fecha": dict(label="Fecha del accidente", syn=["fecha_accidente", "fecha_evento", "fecha_at", "fecha_siniestro", "fecha_del_accidente", "fecha_del_evento", "fecha_hecho", "fecha_ocurrencia", "fecha", "fec_accidente", "f_evento", "fecha_en_firme"], kind="date"),
    "tipo_lesion": dict(label="Tipo de lesión", syn=["tipo_lesion", "lesion", "naturaleza_lesion", "tipo_de_lesion", "lesion_precisa", "diagnostico"], kind="cat"),
    "parte_cuerpo": dict(label="Parte del cuerpo afectada", syn=["parte_cuerpo", "parte_del_cuerpo", "parte_cuerpo_afectada", "segmento", "zona_afectada", "parte_afectada"], kind="cat"),
    "mecanismo": dict(label="Mecanismo / agente / tipo de accidente", syn=["mecanismo", "agente", "tipo_accidente", "causa", "mecanismo_accidente", "agente_accidente", "tipo_de_accidente", "forma_accidente", "clasificacion_accidente", "tipo_evento"], kind="cat"),
    "severidad": dict(label="Severidad (leve / grave / mortal)", syn=["severidad", "gravedad", "clasificacion", "grave", "mortal", "consecuencia", "tipo_at", "nivel_gravedad", "calificacion"], kind="cat"),
    "dias": dict(label="Días de incapacidad por el AT", syn=["dias_incapacidad", "dias_perdidos", "dias", "total_dias", "dias_ausencia", "duracion"], kind="num"),
})

EL_FIELDS = dict(COMMON_FIELDS)
EL_FIELDS.update({
    "fecha": dict(label="Fecha de calificación / en firme", syn=["fecha_en_firme", "fecha_calificacion", "fecha_dictamen", "fecha_diagnostico", "fecha_notificacion", "fecha_calificacion_origen", "fecha_estructuracion", "fecha_reporte", "fecha_evento", "fecha", "en_firme", "fecha_de_calificacion", "fecha_concepto"], kind="date"),
    "diagnostico_codigo": dict(label="Código CIE-10", syn=["cie", "cie10", "cie_10", "codigo_cie", "codigo_cie10", "cod_cie", "codigo_diagnostico", "cod_diagnostico", "dx", "cod_dx", "codigo_dx", "codigo"], kind="cie"),
    "diagnostico_desc": dict(label="Descripción diagnóstico", syn=["diagnostico", "descripcion_diagnostico", "nombre_diagnostico", "enfermedad", "patologia", "descripcion", "enfermedad_laboral", "diagnostico_el"], kind="text"),
    "origen": dict(label="Origen calificado", syn=["origen", "calificacion_origen", "origen_calificado", "tipo_origen", "calificacion", "decision", "concepto"], kind="cat"),
    "calificador": dict(label="Entidad calificadora", syn=["calificador", "entidad", "entidad_calificadora", "instancia", "arl", "eps", "junta", "quien_califica"], kind="cat"),
    "pcl": dict(label="% pérdida de capacidad laboral", syn=["pcl", "porcentaje_pcl", "perdida_capacidad", "perdida_capacidad_laboral", "porcentaje", "pcl_porcentaje"], kind="num"),
})

FIELDS_BY_ROLE = {
    "planta": PLANTA_FIELDS,
    "incapacidades": INC_FIELDS,
    "pve": PVE_FIELDS,
    "accidentes": AT_FIELDS,
    "enfermedad_laboral": EL_FIELDS,
}

REQUIRED_BY_ROLE = {
    "planta": ["id"],
    "incapacidades": ["id", "fecha_inicio"],
    "pve": ["id", "fecha", "clasificacion"],
    "accidentes": ["id", "fecha"],
    "enfermedad_laboral": ["id", "fecha"],
}

ROLE_NAME_HINTS = {
    "planta": ["planta_personal", "planta", "personal", "nomina", "trabajadores", "empleados", "headcount", "colaboradores", "maestro", "poblacion", "activos", "plantilla"],
    "incapacidades": ["incapacidad", "incapacidades", "ausentismo", "absentismo", "ausencias", "novedades", "licencias"],
    "pve": ["pve", "vigilancia", "epidemiolog", "sintomatic", "osteomuscular", "sve", "tamizaje", "condiciones_salud", "casos_salud", "casos"],
    "accidentes": ["accidente", "accidentalidad", "at_", "_at", "siniestro", "furat", "eventos"],
    "enfermedad_laboral": ["enfermedad_laboral", "enfermedad_profesional", "calificad", "el_", "_el", "furel", "dictamen", "origen"],
}

ROLE_COL_SIGNATURE = {
    "planta": ["fecha_ingreso", "fecha_retiro", "fecha_nacimiento", "tipo_contrato", "estado", "sexo", "salario", "edad"],
    "incapacidades": ["fecha_inicio", "fecha_fin", "dias", "diagnostico_codigo", "prorroga", "origen"],
    "pve": ["programa", "clasificacion", "segmento"],
    "accidentes": ["mecanismo", "parte_cuerpo", "tipo_lesion", "severidad"],
    "enfermedad_laboral": ["pcl", "calificador", "origen", "diagnostico_codigo"],
}

CIE_RE = re.compile(r"^[A-TV-Z]\d{2}(\.?\d{1,2})?[A-Z]?$")


def _name_score(col: str, syns) -> float:
    if col in syns:
        return 3.0 + (len(col) / 100.0)
    best = 0.0
    toks = set(col.split("_"))
    for s in syns:
        if len(s) < 3:
            continue
        stoks = set(s.split("_"))
        if stoks and stoks.issubset(toks):
            best = max(best, 2.0 + len(s) / 100.0)
        elif s in col:
            best = max(best, 1.2 + len(s) / 100.0)
        elif col in s and len(col) >= 4:
            best = max(best, 0.8)
    return best


def _content_score(series: pd.Series, kind: str) -> float:
    s = series.dropna()
    if len(s) == 0:
        return 0.0
    s = s.head(2000)
    if kind == "date":
        _, rate = parse_dates(s)
        return rate
    if kind == "num":
        return float(pd.to_numeric(s, errors="coerce").notna().mean())
    if kind == "id":
        ids = normalize_id(s)
        ok = ids.dropna().map(lambda t: 5 <= len(t) <= 15 and t.isdigit())
        return float(ok.mean()) if len(ok) else 0.0
    if kind == "cie":
        v = s.astype(str).str.strip().str.upper()
        return float(v.map(lambda t: bool(CIE_RE.match(t.split(" ")[0].split("-")[0][:6]))).mean())
    if kind == "cat":
        n = s.nunique()
        ratio = n / max(1, len(s))
        return 1.0 if ratio < 0.5 else 0.3
    if kind == "text":
        v = s.astype(str)
        return float((v.str.len() > 8).mean())
    return 0.5


def suggest_mapping(df: pd.DataFrame, role: str) -> dict:
    """Devuelve {campo: columna} sugerido para el rol."""
    fields = FIELDS_BY_ROLE[role]
    cols = list(df.columns)
    scores = {}
    for f, meta in fields.items():
        for c in cols:
            ns = _name_score(c, meta["syn"])
            if ns <= 0:
                continue
            cs = _content_score(df[c], meta["kind"])
            if meta["kind"] in ("date", "num", "id", "cie") and cs < 0.4:
                continue
            scores[(f, c)] = ns * (0.6 + 0.4 * cs)
    # id por contenido si no hay nombre
    if not any(f == "id" for f, _ in scores):
        for c in cols:
            cs = _content_score(df[c], "id")
            if cs >= 0.8 and df[c].nunique() > 1:
                scores[("id", c)] = 0.9 * cs
    # cie por contenido
    if "diagnostico_codigo" in fields and not any(f == "diagnostico_codigo" for f, _ in scores):
        for c in cols:
            if _content_score(df[c], "cie") >= 0.6:
                scores[("diagnostico_codigo", c)] = 1.0
    # asignación greedy: mayor score primero, columna y campo únicos
    mapping, used_cols = {}, set()
    for (f, c), sc in sorted(scores.items(), key=lambda x: -x[1]):
        if f in mapping or c in used_cols:
            continue
        mapping[f] = c
        used_cols.add(c)
    return mapping


def detect_role(df: pd.DataFrame, name: str = "") -> dict:
    """Puntúa los 5 roles por nombre de archivo y firma de columnas."""
    n = norm_text(name)
    out = {}
    for role in ROLES:
        sc = 0.0
        for h in ROLE_NAME_HINTS[role]:
            if h.strip("_") and h.strip("_") in n:
                sc += 3.0
        mp = suggest_mapping(df, role)
        for f in ROLE_COL_SIGNATURE[role]:
            if f in mp:
                sc += 1.0
        req_ok = all(f in mp for f in REQUIRED_BY_ROLE[role])
        if not req_ok:
            sc -= 2.0
        out[role] = round(sc, 2)
    # Heurística extra: muchas filas por id → base de eventos, no planta
    best = max(out.items(), key=lambda x: x[1])[0]
    return {"scores": out, "best": best}


def inspect_tables(tables: dict, names: dict | None = None) -> dict:
    """Para cada tabla cargada: rol sugerido, mapeo sugerido, vista previa."""
    names = names or {}
    res = []
    taken = {}
    prelim = []
    for key, df in tables.items():
        r = detect_role(df, names.get(key, key))
        prelim.append((key, df, r))
    # asigna roles evitando duplicados (mayor puntaje gana)
    assigned = {}
    for key, df, r in sorted(prelim, key=lambda x: -max(x[2]["scores"].values())):
        order = sorted(r["scores"].items(), key=lambda x: -x[1])
        chosen = None
        for role, sc in order:
            if role not in taken:
                chosen = role
                break
        chosen = chosen or order[0][0]
        taken[chosen] = key
        assigned[key] = chosen
    for key, df, r in prelim:
        role = assigned[key]
        mp = suggest_mapping(df, role)
        all_maps = {ro: suggest_mapping(df, ro) for ro in ROLES}
        prev = df.head(5).astype(object).where(df.head(5).notna(), None)
        res.append({
            "key": key,
            "nombre": names.get(key, key),
            "filas": int(df.shape[0]),
            "columnas": list(df.columns),
            "rol_sugerido": role,
            "scores_rol": r["scores"],
            "mapeo_sugerido": mp,
            "mapeos_por_rol": all_maps,
            "preview": prev.values.tolist(),
            "requeridos": REQUIRED_BY_ROLE[role],
            "campos_rol": {ro: {f: m["label"] for f, m in FIELDS_BY_ROLE[ro].items()} for ro in ROLES},
        })
    return {"tablas": res, "version": VERSION}


# ---------------------------------------------------------------------------
# 3. Estandarización semántica (origen, clasificación PVE, CIE-10, grupos)
# ---------------------------------------------------------------------------

GRUPOS_PATOLOGICOS = [
    ("DME", "Osteomuscular / DME (M00-M99, G56-G57)"),
    ("MENTAL", "Salud mental (F00-F99)"),
    ("NERVIOSO", "Sistema nervioso (G00-G99)"),
    ("AUDITIVO", "Oído / hipoacusia (H60-H95)"),
    ("VISUAL", "Ojo y anexos (H00-H59)"),
    ("RESPIRATORIO", "Respiratorio (J00-J99)"),
    ("CIRCULATORIO", "Circulatorio (I00-I99)"),
    ("DIGESTIVO", "Digestivo (K00-K93)"),
    ("PIEL", "Piel (L00-L99)"),
    ("GENITOURINARIO", "Genitourinario (N00-N99)"),
    ("INFECCIOSO", "Infecciosas (A00-B99)"),
    ("TUMORES", "Tumores (C00-D48)"),
    ("ENDOCRINO", "Endocrino / metabólico (E00-E90)"),
    ("EMBARAZO", "Embarazo y parto (O00-O99)"),
    ("LESIONES", "Lesiones / traumatismos (S00-T98)"),
    ("SINTOMAS", "Síntomas y signos (R00-R99)"),
    ("OTROS", "Otros / sin clasificar"),
]
GRUPO_LABEL = dict(GRUPOS_PATOLOGICOS)

KEYWORDS_GRUPO = [
    ("DME", ["lumb", "dorsalg", "cervic", "hombro", "manguito", "rotador", "epicondil", "tunel", "carpian", "tendin", "tenosinov", "bursit", "artros", "artrit", "disco", "hernia disc", "escoliosis", "osteo", "muscul", "esguince cronic", "sindrome de quervain", "quervain", "dedo en gatillo", "fascitis", "mialg", "espalda", "columna", "rodilla", "menisc", "radiculop", "ciatic", "sacro", "trapecio", "gonart", "coxart", "dme", "musculoesquel", "sinovit", "trigger"]),
    ("MENTAL", ["ansiedad", "depres", "estres", "estrés", "trastorno mental", "adaptativ", "burnout", "agotamiento", "panico", "insomnio", "bipolar", "esquizo", "duelo", "psic", "mixto ansioso"]),
    ("NERVIOSO", ["migrana", "migraña", "cefalea", "epilep", "neuropat", "neuralg", "vertigo", "parkinson", "esclerosis", "convuls", "nervio"]),
    ("AUDITIVO", ["hipoacus", "oido", "oído", "otitis", "sordera", "tinnitus", "acufeno", "audit", "ruido"]),
    ("VISUAL", ["conjuntiv", "ojo", "ocular", "miop", "astigmat", "catarata", "queratit", "visual", "vision", "visión"]),
    ("RESPIRATORIO", ["rinofaring", "faringit", "amigdal", "bronqu", "neumon", "asma", "gripa", "gripe", "influenza", "resfriado", "sinusit", "laringit", "rinitis", "covid", "sars", "respirator", "tos", "epoc", "silicosis", "neumoconiosis"]),
    ("CIRCULATORIO", ["hipertens", "cardi", "infarto", "arritm", "varic", "trombos", "venos", "vascular", "hemorroid", "angina", "acv", "cerebrovascular"]),
    ("DIGESTIVO", ["gastro", "gastrit", "colitis", "diarrea", "enteritis", "apendic", "hernia inguinal", "hernia umbilical", "ulcera", "reflujo", "colecist", "hepat", "digest", "intestin", "dental", "caries", "pulpitis", "muela"]),
    ("PIEL", ["dermat", "piel", "urticaria", "absceso", "celulitis", "forunc", "micosis", "eccema", "psoriasis", "acne", "herpes zoster", "quiste sebaceo"]),
    ("GENITOURINARIO", ["urinar", "renal", "calculo", "litiasis", "cistitis", "nefr", "prostat", "ginecol", "menstru", "ovario", "utero", "mama", "vagin"]),
    ("INFECCIOSO", ["dengue", "infecc", "viral", "virosis", "bacteri", "parasit", "tubercul", "hepatitis", "chikun", "zika", "malaria", "varicela", "amebiasis", "intoxicacion alimentaria"]),
    ("TUMORES", ["tumor", "cancer", "cáncer", "neoplas", "carcinoma", "linfoma", "leucemia", "melanoma", "mioma", "lipoma"]),
    ("ENDOCRINO", ["diabet", "tiroid", "obesid", "metabol", "dislipid", "hipoglic", "endocr"]),
    ("EMBARAZO", ["embaraz", "gestac", "parto", "aborto", "puerper", "materni", "cesarea", "amenaza de"]),
    ("LESIONES", ["fractur", "esguince", "luxac", "herida", "contus", "trauma", "golpe", "quemad", "amputac", "laceraci", "politraum", "lesion", "desgarro", "ruptura", "cuerpo extrano", "mordedura", "picadura", "caida", "caída"]),
    ("SINTOMAS", ["fiebre", "dolor", "malestar", "sintoma", "síntoma", "mareo", "sincope", "fatiga", "nausea", "vomito", "cefalea"]),
]


def grupo_from_cie(code) -> str | None:
    if code is None:
        return None
    t = str(code).strip().upper().replace(" ", "")
    m = re.match(r"^([A-Z])(\d{2})", t)
    if not m:
        return None
    letter, num = m.group(1), int(m.group(2))
    if letter == "M":
        return "DME"
    if letter == "G":
        return "DME" if 56 <= num <= 57 else "NERVIOSO"
    if letter == "F":
        return "MENTAL"
    if letter == "H":
        return "AUDITIVO" if num >= 60 else "VISUAL"
    if letter == "J":
        return "RESPIRATORIO"
    if letter == "I":
        return "CIRCULATORIO"
    if letter == "K":
        return "DIGESTIVO"
    if letter == "L":
        return "PIEL"
    if letter == "N":
        return "GENITOURINARIO"
    if letter in ("A", "B"):
        return "INFECCIOSO"
    if letter == "C" or (letter == "D" and num <= 48):
        return "TUMORES"
    if letter == "D":
        return "OTROS"
    if letter == "E":
        return "ENDOCRINO"
    if letter == "O":
        return "EMBARAZO"
    if letter in ("S", "T"):
        return "LESIONES"
    if letter == "R":
        return "SINTOMAS"
    return "OTROS"


def grupo_from_desc(desc) -> str | None:
    if desc is None:
        return None
    t = unicodedata.normalize("NFKD", str(desc)).encode("ascii", "ignore").decode("ascii").lower()
    if not t.strip():
        return None
    for g, kws in KEYWORDS_GRUPO:
        for k in kws:
            if k in t:
                return g
    return None


def grupo_patologico(code_series, desc_series, n) -> pd.Series:
    out = pd.Series([None] * n, dtype=object)
    if code_series is not None:
        out = code_series.map(grupo_from_cie)
    if desc_series is not None:
        from_desc = desc_series.map(grupo_from_desc)
        out = out.where(out.notna(), from_desc)
    return out.fillna("OTROS")


def std_origen(v) -> str:
    """EG / AT / EL / LIC / OTRO a partir de texto libre."""
    if v is None:
        return "DESC"
    t = norm_text(v)
    if not t:
        return "DESC"
    if any(k in t for k in ["enfermedad_laboral", "enfermedad_profesional", "laboral", "profesional", "ep", "el"]) and not any(k in t for k in ["general", "accidente"]):
        if t in ("el", "ep") or "laboral" in t or "profesional" in t:
            return "EL"
    if any(k in t for k in ["accidente", "at", "siniestro"]) and "no" not in t.split("_")[:1]:
        if t == "at" or "accidente" in t or "siniestro" in t or t.startswith("at_"):
            return "AT"
    if any(k in t for k in ["materni", "paterni", "licencia", "luto", "calamidad", "permiso", "vacacion", "suspension", "sancion", "paro", "huelga"]):
        return "LIC"
    if any(k in t for k in ["general", "eg", "comun", "enfermedad", "incapacidad", "medica"]):
        return "EG"
    return "OTRO"


def std_clasif_pve(v) -> int:
    """Ordinal: 0 sano/sin síntomas · 1 sintomático · 2 sospechoso/alto · 3 caso/confirmado · -1 desconocido."""
    if v is None:
        return -1
    t = norm_text(v)
    if not t:
        return -1
    if any(k in t for k in ["caso_el", "caso_confirmado", "confirmado", "enfermedad_laboral", "calificado", "caso_laboral", "en_firme"]):
        return 3
    if t.startswith("caso") or t.endswith("_caso") or "_caso_" in f"_{t}_" or any(k in t for k in ["positivo", "patologia", "diagnosticado", "enfermo", "con_diagnostico", "critico", "rojo", "severo", "muy_alto"]):
        return 3
    if any(k in t for k in ["sospech", "probable", "presunt", "alto", "naranja", "restricci", "en_estudio", "pendiente_calific", "reubic"]):
        return 2
    if any(k in t for k in ["sintoma", "molestia", "leve", "moderado", "amarillo", "medio", "seguimiento", "riesgo", "alerta", "observacion"]):
        return 1
    if any(k in t for k in ["sano", "sin_sintoma", "asintoma", "normal", "negativo", "bajo", "verde", "apto", "sin_hallazgo", "no_caso", "sin_riesgo", "ninguno"]):
        return 0
    return -1


PVE_PROGRAMAS = [
    ("OSTEOMUSCULAR", ["osteo", "muscul", "dme", "biomec", "ergon", "manejo_cargas", "columna", "miembros", "msk"]),
    ("AUDITIVO", ["audit", "ruido", "hipoacus", "oido", "conserv_audit"]),
    ("RESPIRATORIO", ["respir", "pulmon", "polvo", "quimic", "material_particulado", "neumo", "silic"]),
    ("PSICOSOCIAL", ["psico", "mental", "estres", "bateria"]),
    ("CARDIOVASCULAR", ["cardio", "metabol", "hipertens", "estilos_vida", "cardiometab", "nutric"]),
    ("VISUAL", ["visual", "vision", "optom", "ojo"]),
    ("DERMATOLOGICO", ["dermat", "piel"]),
    ("VOZ", ["voz", "fonia"]),
    ("BIOLOGICO", ["biolog", "infecc", "covid"]),
]


def std_programa(v) -> str:
    if v is None:
        return "GENERAL"
    t = norm_text(v)
    for name, kws in PVE_PROGRAMAS:
        if any(k in t for k in kws):
            return name
    return "GENERAL" if not t else t.upper()[:30]


def std_severidad_at(v) -> str:
    if v is None:
        return "DESC"
    t = norm_text(v)
    if any(k in t for k in ["mortal", "fatal", "muerte", "fallec"]):
        return "MORTAL"
    if any(k in t for k in ["grave", "severo", "alto", "amputa", "fractura", "hospital"]):
        return "GRAVE"
    if any(k in t for k in ["leve", "menor", "bajo", "sin_incapacidad", "primeros_auxilios"]):
        return "LEVE"
    return "DESC"


def std_estado_activo(v):
    if v is None:
        return None
    t = norm_text(v)
    if any(k in t for k in ["activo", "vigente", "vinculado", "a", "actual", "si", "1", "true"]) and not any(k in t for k in ["inactivo", "retir", "no_activo"]):
        return True
    if any(k in t for k in ["inactivo", "retir", "liquidad", "terminad", "desvincul", "jubil", "pension", "no", "0", "false", "egres", "baja"]):
        return False
    return None


def std_sexo(v):
    if v is None:
        return None
    t = norm_text(v)
    if t in ("m", "masculino", "hombre", "h", "male", "varon"):
        return "M"
    if t in ("f", "femenino", "mujer", "female"):
        return "F"
    return None


# ---------------------------------------------------------------------------
# 4. Preparación de bases estandarizadas
# ---------------------------------------------------------------------------

def _col(df, mapping, field):
    c = mapping.get(field)
    if c and c in df.columns:
        return df[c]
    return None


def prepare_sources(tables: dict, roles: dict, mappings: dict, log: list) -> dict:
    """Devuelve dict rol -> DataFrame estandarizado (columnas canónicas)."""
    src = {}
    for key, role in roles.items():
        if role not in ROLES or key not in tables:
            continue
        df = tables[key]
        mp = mappings.get(key) or suggest_mapping(df, role)
        if role in src:
            log.append(f"[AVISO] Dos tablas con rol {role}; se concatenan ({key}).")
        idc = _col(df, mp, "id")
        if idc is None:
            log.append(f"[ERROR] La tabla {key} ({ROL_LABELS[role]}) no tiene columna de identificación. Se omite.")
            continue
        out = pd.DataFrame({"id": normalize_id(idc)})
        for cat in ["cargo", "planta", "area", "regional", "sociedad"]:
            c = _col(df, mp, cat)
            if c is not None:
                out[cat] = upcat(c)
        if role == "planta":
            for f in ["fecha_nacimiento", "fecha_ingreso", "fecha_retiro"]:
                c = _col(df, mp, f)
                if c is not None:
                    out[f], rate = parse_dates(c)
                    log.append(f"[planta] {f} ← '{mp[f]}' (parseo {rate:.0%})")
            c = _col(df, mp, "edad")
            if c is not None:
                out["edad"] = pd.to_numeric(c, errors="coerce")
            c = _col(df, mp, "antiguedad")
            if c is not None:
                out["antiguedad_anos"] = pd.to_numeric(c, errors="coerce")
            c = _col(df, mp, "sexo")
            if c is not None:
                out["sexo"] = c.map(std_sexo)
            for f in ["tipo_contrato", "turno"]:
                c = _col(df, mp, f)
                if c is not None:
                    out[f] = upcat(c)
            c = _col(df, mp, "estado")
            if c is not None:
                out["activo"] = c.map(std_estado_activo)
        elif role == "incapacidades":
            c = _col(df, mp, "fecha_inicio")
            out["fecha_inicio"], rate = parse_dates(c)
            log.append(f"[incapacidades] fecha_inicio ← '{mp['fecha_inicio']}' (parseo {rate:.0%})")
            c = _col(df, mp, "fecha_fin")
            if c is not None:
                out["fecha_fin"], _ = parse_dates(c)
            c = _col(df, mp, "dias")
            if c is not None:
                out["dias"] = pd.to_numeric(c, errors="coerce")
            if "dias" not in out.columns or out["dias"].isna().mean() > 0.5:
                if "fecha_fin" in out.columns:
                    calc = (out["fecha_fin"] - out["fecha_inicio"]).dt.days + 1
                    out["dias"] = out["dias"].fillna(calc) if "dias" in out.columns else calc
                    log.append("[incapacidades] días calculados como fecha_fin - fecha_inicio + 1 donde faltaban.")
                else:
                    out["dias"] = out.get("dias", pd.Series([np.nan] * len(out))).fillna(1)
                    log.append("[AVISO] incapacidades sin días ni fecha fin: se asume 1 día por evento.")
            out["dias"] = out["dias"].clip(lower=0, upper=730).fillna(0)
            code = _col(df, mp, "diagnostico_codigo")
            desc = _col(df, mp, "diagnostico_desc")
            out["cie"] = code.astype(object).where(code.notna(), None).map(lambda v: None if v is None else str(v).strip().upper()[:7]) if code is not None else None
            out["dx_desc"] = upcat(desc) if desc is not None else None
            out["grupo"] = grupo_patologico(out["cie"] if code is not None else None, out["dx_desc"] if desc is not None else None, len(out))
            orig = _col(df, mp, "origen")
            out["origen"] = orig.map(std_origen) if orig is not None else "DESC"
            pr = _col(df, mp, "prorroga")
            out["prorroga"] = pr.map(lambda v: 1 if norm_text(v) in ("si", "s", "1", "true", "x", "prorroga", "yes") else 0) if pr is not None else 0
            out = out.dropna(subset=["fecha_inicio"])
        elif role == "pve":
            c = _col(df, mp, "fecha")
            out["fecha"], rate = parse_dates(c)
            if rate < 0.3:
                # quizá es año
                yr = pd.to_numeric(c, errors="coerce")
                if yr.between(1990, 2100).mean() > 0.5:
                    out["fecha"] = pd.to_datetime(yr.astype("Int64").astype(str) + "-06-30", errors="coerce")
                    log.append("[pve] la fecha venía como año; se asume 30 de junio.")
            log.append(f"[pve] fecha ← '{mp['fecha']}' (parseo {rate:.0%})")
            prog = _col(df, mp, "programa")
            out["programa"] = prog.map(std_programa) if prog is not None else "GENERAL"
            cl = _col(df, mp, "clasificacion")
            out["clasif"] = cl.map(std_clasif_pve) if cl is not None else -1
            out["clasif_txt"] = upcat(cl) if cl is not None else None
            seg = _col(df, mp, "segmento")
            if seg is not None:
                out["segmento"] = upcat(seg)
            code = _col(df, mp, "diagnostico_codigo")
            if code is not None:
                out["grupo"] = grupo_patologico(code.astype(object).where(code.notna(), None).map(lambda v: None if v is None else str(v).strip().upper()), None, len(out))
            out = out.dropna(subset=["fecha"])
            n_unk = int((out["clasif"] == -1).sum())
            if n_unk:
                log.append(f"[AVISO] PVE: {n_unk} registros con clasificación no reconocida (se tratan como desconocido).")
        elif role == "accidentes":
            c = _col(df, mp, "fecha")
            out["fecha"], rate = parse_dates(c)
            log.append(f"[accidentes] fecha ← '{mp['fecha']}' (parseo {rate:.0%})")
            sev = _col(df, mp, "severidad")
            out["severidad"] = sev.map(std_severidad_at) if sev is not None else "DESC"
            d = _col(df, mp, "dias")
            out["dias"] = pd.to_numeric(d, errors="coerce").fillna(0).clip(0, 730) if d is not None else 0
            for f in ["parte_cuerpo", "mecanismo", "tipo_lesion"]:
                c = _col(df, mp, f)
                if c is not None:
                    out[f] = upcat(c)
            out = out.dropna(subset=["fecha"])
        elif role == "enfermedad_laboral":
            c = _col(df, mp, "fecha")
            out["fecha"], rate = parse_dates(c)
            log.append(f"[enfermedad_laboral] fecha ← '{mp['fecha']}' (parseo {rate:.0%})")
            code = _col(df, mp, "diagnostico_codigo")
            desc = _col(df, mp, "diagnostico_desc")
            out["cie"] = code.astype(object).where(code.notna(), None).map(lambda v: None if v is None else str(v).strip().upper()[:7]) if code is not None else None
            out["dx_desc"] = upcat(desc) if desc is not None else None
            out["grupo"] = grupo_patologico(out["cie"] if code is not None else None, out["dx_desc"] if desc is not None else None, len(out))
            orig = _col(df, mp, "origen")
            if orig is not None:
                o = orig.map(std_origen)
                keep = o.isin(["EL", "OTRO", "DESC"])
                n_drop = int((~keep).sum())
                if n_drop and keep.sum() > 0:
                    out = out[keep]
                    log.append(f"[enfermedad_laboral] se excluyen {n_drop} registros cuyo origen calificado no es laboral.")
            pcl = _col(df, mp, "pcl")
            if pcl is not None:
                out["pcl"] = pd.to_numeric(pcl, errors="coerce")
            out = out.dropna(subset=["fecha"])
        out = out.dropna(subset=["id"]).reset_index(drop=True)
        if role in src:
            src[role] = pd.concat([src[role], out], ignore_index=True)
        else:
            src[role] = out
        log.append(f"[OK] {ROL_LABELS[role]}: {len(out):,} registros válidos, {out['id'].nunique():,} trabajadores.")
    return src


# ---------------------------------------------------------------------------
# 5. Maestro de trabajadores y universo temporal
# ---------------------------------------------------------------------------

def build_master(src: dict, log: list) -> pd.DataFrame:
    """Un registro por trabajador con atributos coalescidos (planta > EL > PVE > inc > AT)."""
    order = ["planta", "enfermedad_laboral", "pve", "incapacidades", "accidentes"]
    ids = set()
    for r in order:
        if r in src:
            ids.update(src[r]["id"].dropna().unique().tolist())
    master = pd.DataFrame({"id": sorted(ids)})
    for cat in ["cargo", "planta", "area", "regional", "sociedad", "tipo_contrato", "turno", "sexo"]:
        col = pd.Series([None] * len(master), index=master["id"], dtype=object)
        for r in order:
            if r in src and cat in src[r].columns:
                d = src[r][["id", cat]].dropna()
                if r == "planta":
                    last = d.drop_duplicates("id", keep="last").set_index("id")[cat]
                else:
                    # el valor más reciente por trabajador si hay fecha
                    datecol = "fecha_inicio" if "fecha_inicio" in src[r].columns else ("fecha" if "fecha" in src[r].columns else None)
                    if datecol:
                        dd = src[r][["id", cat, datecol]].dropna(subset=[cat]).sort_values(datecol)
                        last = dd.drop_duplicates("id", keep="last").set_index("id")[cat]
                    else:
                        last = d.drop_duplicates("id", keep="last").set_index("id")[cat]
                col = col.where(col.notna(), col.index.map(last.to_dict()).to_series(index=col.index))
        master[cat] = col.values
    if "planta" in src:
        p = src["planta"].drop_duplicates("id", keep="last").set_index("id")
        for f in ["fecha_nacimiento", "fecha_ingreso", "fecha_retiro", "edad", "antiguedad_anos", "activo"]:
            if f in p.columns:
                master[f] = master["id"].map(p[f])
        master["en_planta"] = master["id"].isin(p.index)
    else:
        master["en_planta"] = False
        log.append("[AVISO] No hay planta de personal: la población se infiere de los trabajadores con eventos (sesgo hacia quienes ya se enfermaron). Suba la planta para mejores resultados.")
    for cat in ["cargo", "planta", "area", "regional", "sociedad", "tipo_contrato", "turno"]:
        master[cat] = master[cat].fillna("DESCONOCIDO")
    master["sexo"] = master["sexo"].fillna("ND")
    # primera y última actividad observada (para poblaciones sin planta)
    first, last = {}, {}
    for r, dc in [("incapacidades", "fecha_inicio"), ("pve", "fecha"), ("accidentes", "fecha"), ("enfermedad_laboral", "fecha")]:
        if r in src:
            g = src[r].groupby("id")[dc]
            for k, v in g.min().items():
                first[k] = min(first.get(k, v), v)
            for k, v in g.max().items():
                last[k] = max(last.get(k, v), v)
    master["primer_evento"] = master["id"].map(first)
    master["ultimo_evento"] = master["id"].map(last)
    return master


def date_span(src: dict):
    mins, maxs = [], []
    for r, dc in [("incapacidades", "fecha_inicio"), ("pve", "fecha"), ("accidentes", "fecha"), ("enfermedad_laboral", "fecha")]:
        if r in src and len(src[r]):
            s = src[r][dc].dropna()
            if len(s):
                mins.append(s.quantile(0.01))
                maxs.append(s.quantile(0.995))
    if not mins:
        return None, None
    return min(mins), max(maxs)


def population_at(master: pd.DataFrame, t0: pd.Timestamp) -> pd.Series:
    """Máscara de trabajadores considerados activos/expuestos en t0."""
    m = pd.Series(True, index=master.index)
    if "fecha_ingreso" in master.columns:
        fi = master["fecha_ingreso"]
        m &= fi.isna() | (fi <= t0)
    if "fecha_retiro" in master.columns:
        fr = master["fecha_retiro"]
        m &= fr.isna() | (fr > t0)
    # Trabajadores fuera de planta: deben tener al menos un evento <= t0 (evidencia de existencia)
    if "en_planta" in master.columns:
        fe = master["primer_evento"]
        m &= master["en_planta"] | (fe.notna() & (fe <= t0))
    return m


# ---------------------------------------------------------------------------
# 6. Features <= t0
# ---------------------------------------------------------------------------

GRUPOS_FEATURE = ["DME", "MENTAL", "RESPIRATORIO", "LESIONES", "DIGESTIVO", "NERVIOSO", "AUDITIVO", "CIRCULATORIO"]
CAT_FEATURES = ["cargo", "planta", "area", "regional", "sociedad", "sexo", "tipo_contrato", "turno"]


def _window(df, datecol, t0, months):
    lo = add_months(t0, -months)
    return df[(df[datecol] > lo) & (df[datecol] <= t0)]


def build_features(master: pd.DataFrame, src: dict, t0: pd.Timestamp, ids: pd.Series) -> pd.DataFrame:
    """Features para los trabajadores `ids` usando solo información <= t0."""
    X = master.set_index("id").loc[ids, [c for c in CAT_FEATURES if c in master.columns]].copy()
    X.index.name = "id"
    # demografía
    if "fecha_nacimiento" in master.columns:
        fn = master.set_index("id").loc[ids, "fecha_nacimiento"]
        edad = months_between(fn, t0) / 12.0
        if "edad" in master.columns:
            edad = edad.fillna(master.set_index("id").loc[ids, "edad"])
        X["edad_t0"] = edad.clip(15, 80).values
    elif "edad" in master.columns:
        X["edad_t0"] = master.set_index("id").loc[ids, "edad"].clip(15, 80).values
    if "fecha_ingreso" in master.columns:
        fi = master.set_index("id").loc[ids, "fecha_ingreso"]
        ant = months_between(fi, t0).clip(lower=0)
        if "antiguedad_anos" in master.columns:
            ant = ant.fillna(master.set_index("id").loc[ids, "antiguedad_anos"] * 12)
        X["antiguedad_meses_t0"] = ant.values
    elif "antiguedad_anos" in master.columns:
        X["antiguedad_meses_t0"] = (master.set_index("id").loc[ids, "antiguedad_anos"] * 12).values
    else:
        fe = master.set_index("id").loc[ids, "primer_evento"]
        X["meses_desde_primer_evento"] = months_between(fe, t0).clip(lower=0).values

    # incapacidades
    if "incapacidades" in src:
        inc = src["incapacidades"]
        inc = inc[inc["fecha_inicio"] <= t0]
        inc_nolic = inc[inc["origen"] != "LIC"]
        for m in (12, 24, 36):
            w = _window(inc_nolic, "fecha_inicio", t0, m)
            g = w.groupby("id")
            X[f"inc_n_{m}m"] = X.index.map(g.size()).fillna(0).astype(float)
            X[f"inc_dias_{m}m"] = X.index.map(g["dias"].sum()).fillna(0).astype(float)
        w36 = _window(inc_nolic, "fecha_inicio", t0, 36)
        g36 = w36.groupby("id")
        X["inc_max_dias_36m"] = X.index.map(g36["dias"].max()).fillna(0).astype(float)
        X["inc_prorrogas_36m"] = X.index.map(g36["prorroga"].sum()).fillna(0).astype(float)
        X["inc_dx_distintos_36m"] = X.index.map(g36["grupo"].nunique()).fillna(0).astype(float)
        for o in ("EG", "AT", "EL"):
            X[f"inc_n_{o.lower()}_36m"] = X.index.map(w36[w36["origen"] == o].groupby("id").size()).fillna(0).astype(float)
        for gname in GRUPOS_FEATURE:
            X[f"inc_dias_{gname.lower()}_36m"] = X.index.map(w36[w36["grupo"] == gname].groupby("id")["dias"].sum()).fillna(0).astype(float)
        last = inc_nolic.groupby("id")["fecha_inicio"].max()
        X["inc_meses_desde_ultima"] = months_between(X.index.map(last).to_series(index=X.index), t0).fillna(120).clip(0, 120).values
        # ausentismo largo (>= 30 días) en 36m
        X["inc_n_largas_36m"] = X.index.map(w36[w36["dias"] >= 30].groupby("id").size()).fillna(0).astype(float)
    # PVE
    if "pve" in src:
        pve = src["pve"]
        pve = pve[pve["fecha"] <= t0]
        w = _window(pve, "fecha", t0, 36)
        g = w.groupby("id")
        X["pve_n_eval_36m"] = X.index.map(g.size()).fillna(0).astype(float)
        X["pve_clasif_max_36m"] = X.index.map(g["clasif"].max()).fillna(-1).astype(float)
        X["pve_n_sintomatico_36m"] = X.index.map(w[w["clasif"] >= 1].groupby("id").size()).fillna(0).astype(float)
        X["pve_n_caso_36m"] = X.index.map(w[w["clasif"] >= 3].groupby("id").size()).fillna(0).astype(float)
        srt = pve.sort_values("fecha")
        lastrow = srt.drop_duplicates("id", keep="last").set_index("id")
        X["pve_clasif_ultima"] = X.index.map(lastrow["clasif"]).fillna(-1).astype(float)
        X["pve_meses_desde_ultima"] = months_between(X.index.map(lastrow["fecha"]).to_series(index=X.index), t0).fillna(120).clip(0, 120).values
        progs = [p for p, _ in PVE_PROGRAMAS if p in set(pve["programa"].unique())]
        for p in progs:
            X[f"pve_max_{p.lower()}_36m"] = X.index.map(w[w["programa"] == p].groupby("id")["clasif"].max()).fillna(-1).astype(float)
    # accidentes
    if "accidentes" in src:
        at = src["accidentes"]
        at = at[at["fecha"] <= t0]
        for m in (12, 24, 36):
            w = _window(at, "fecha", t0, m)
            X[f"at_n_{m}m"] = X.index.map(w.groupby("id").size()).fillna(0).astype(float)
        w36 = _window(at, "fecha", t0, 36)
        X["at_dias_36m"] = X.index.map(w36.groupby("id")["dias"].sum()).fillna(0).astype(float)
        X["at_graves_36m"] = X.index.map(w36[w36["severidad"].isin(["GRAVE", "MORTAL"])].groupby("id").size()).fillna(0).astype(float)
        last = at.groupby("id")["fecha"].max()
        X["at_meses_desde_ultimo"] = months_between(X.index.map(last).to_series(index=X.index), t0).fillna(120).clip(0, 120).values
    # enfermedad laboral previa
    if "enfermedad_laboral" in src:
        el = src["enfermedad_laboral"]
        X["el_previa"] = X.index.isin(el[el["fecha"] <= t0]["id"]).astype(float)
    # tasas históricas por segmento (<= t0) · exposición del grupo ocupacional
    pop = master.set_index("id").loc[ids]
    for seg in ["cargo", "planta", "area"]:
        if seg not in master.columns or master[seg].nunique() <= 1:
            continue
        n_seg = pop.groupby(seg).size()
        if "incapacidades" in src:
            w36 = _window(src["incapacidades"][src["incapacidades"]["origen"] != "LIC"], "fecha_inicio", t0, 36)
            w36 = w36.loc[w36["id"].isin(ids), ["id", "dias"]].merge(pop[[seg]].reset_index(), on="id", how="left")
            dias_seg = w36.groupby(seg)["dias"].sum()
            rate = (dias_seg.reindex(n_seg.index).fillna(0) / n_seg).rename("r")
            X[f"{seg}_tasa_dias_inc_36m"] = pop[seg].map(rate).fillna(0).values
        if "enfermedad_laboral" in src:
            el = src["enfermedad_laboral"]
            hist = el.loc[(el["fecha"] <= t0) & el["id"].isin(ids), ["id"]].drop_duplicates("id").merge(pop[[seg]].reset_index(), on="id", how="left")
            cnt = hist.groupby(seg).size()
            X[f"{seg}_tasa_el_hist"] = pop[seg].map((cnt.reindex(n_seg.index).fillna(0) / n_seg)).fillna(0).values
        if "accidentes" in src:
            w36 = _window(src["accidentes"], "fecha", t0, 36)
            w36 = w36.loc[w36["id"].isin(ids), ["id"]].merge(pop[[seg]].reset_index(), on="id", how="left")
            cnt = w36.groupby(seg).size()
            X[f"{seg}_tasa_at_36m"] = pop[seg].map((cnt.reindex(n_seg.index).fillna(0) / n_seg)).fillna(0).values
    return X


# ---------------------------------------------------------------------------
# 7. Etiquetas (t0, t0 + h]
# ---------------------------------------------------------------------------

def first_el_dates(src: dict, config: dict) -> pd.Series:
    """Primera fecha de enfermedad laboral por trabajador según las fuentes activas."""
    parts = []
    if "enfermedad_laboral" in src and config.get("el_fuente_base", True):
        parts.append(src["enfermedad_laboral"][["id", "fecha"]])
    if "incapacidades" in src and config.get("el_fuente_incapacidad", True):
        inc = src["incapacidades"]
        e = inc[inc["origen"] == "EL"][["id", "fecha_inicio"]].rename(columns={"fecha_inicio": "fecha"})
        parts.append(e)
    if "pve" in src and config.get("el_fuente_pve_caso", False):
        p = src["pve"]
        parts.append(p[p["clasif"] >= 3][["id", "fecha"]])
    if not parts:
        return pd.Series(dtype="datetime64[ns]")
    allp = pd.concat(parts, ignore_index=True).dropna()
    return allp.groupby("id")["fecha"].min()


def el_events_frame(src: dict, config: dict) -> pd.DataFrame:
    """Eventos EL con grupo patológico (para mezcla de patologías)."""
    parts = []
    if "enfermedad_laboral" in src and config.get("el_fuente_base", True):
        d = src["enfermedad_laboral"][["id", "fecha", "grupo"]].copy()
        d["fuente"] = "Base EL"
        parts.append(d)
    if "incapacidades" in src and config.get("el_fuente_incapacidad", True):
        inc = src["incapacidades"]
        d = inc[inc["origen"] == "EL"][["id", "fecha_inicio", "grupo"]].rename(columns={"fecha_inicio": "fecha"})
        d["fuente"] = "Incapacidad origen EL"
        parts.append(d)
    if "pve" in src and config.get("el_fuente_pve_caso", False):
        p = src["pve"]
        d = p[p["clasif"] >= 3][["id", "fecha"]].copy()
        d["grupo"] = p[p["clasif"] >= 3]["programa"].map({"OSTEOMUSCULAR": "DME", "AUDITIVO": "AUDITIVO", "RESPIRATORIO": "RESPIRATORIO", "PSICOSOCIAL": "MENTAL", "CARDIOVASCULAR": "CIRCULATORIO", "VISUAL": "VISUAL", "DERMATOLOGICO": "PIEL"}).fillna("OTROS").values
        d["fuente"] = "PVE caso"
        parts.append(d)
    if not parts:
        return pd.DataFrame(columns=["id", "fecha", "grupo", "fuente"])
    return pd.concat(parts, ignore_index=True).dropna(subset=["fecha"])


def build_labels(ids, src, t0, h, first_el, config):
    t1 = add_months(t0, h)
    idx = pd.Index(ids)
    lab = pd.DataFrame(index=idx)
    fe = idx.map(first_el).to_series(index=idx)
    lab["y_el"] = ((fe > t0) & (fe <= t1)).astype(int).values
    lab["y_el_prev"] = (fe <= t0).fillna(False).astype(int).values
    if "incapacidades" in src:
        inc = src["incapacidades"]
        inc = inc[(inc["origen"] != "LIC") & (inc["fecha_inicio"] > t0) & (inc["fecha_inicio"] <= t1)]
        g = inc.groupby("id")
        lab["dias_aus_h"] = idx.map(g["dias"].sum()).fillna(0).astype(float)
        lab["n_inc_h"] = idx.map(g.size()).fillna(0).astype(float)
        for gname, _ in GRUPOS_PATOLOGICOS:
            lab[f"y_pat_{gname}"] = idx.isin(inc[inc["grupo"] == gname]["id"]).astype(int)
    else:
        lab["dias_aus_h"] = 0.0
        lab["n_inc_h"] = 0.0
    return lab


# ---------------------------------------------------------------------------
# 8. Modelado
# ---------------------------------------------------------------------------

def _make_preprocessor(cat_cols, num_cols):
    from sklearn.compose import ColumnTransformer
    from sklearn.preprocessing import OneHotEncoder
    trs = []
    if num_cols:
        trs.append(("num", "passthrough", num_cols))
    if cat_cols:
        trs.append(("cat", OneHotEncoder(handle_unknown="ignore", min_frequency=5, sparse_output=False), cat_cols))
    return ColumnTransformer(trs, remainder="drop")


def _rf(n_estimators, seed, fast):
    from sklearn.ensemble import RandomForestClassifier
    return RandomForestClassifier(
        n_estimators=n_estimators if not fast else max(80, n_estimators // 3),
        class_weight="balanced_subsample",
        min_samples_leaf=5,
        max_features="sqrt",
        n_jobs=1 if fast else -1,
        random_state=seed,
    )


def _hgb(seed):
    from sklearn.ensemble import HistGradientBoostingClassifier
    return HistGradientBoostingClassifier(max_iter=100, learning_rate=0.08, max_leaf_nodes=15, min_samples_leaf=20,
                                          class_weight="balanced", random_state=seed, early_stopping=False)


def _curve_points(x, y, n=60):
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    if len(x) <= n:
        return [[round(float(a), 4), round(float(b), 4)] for a, b in zip(x, y)]
    idx = np.linspace(0, len(x) - 1, n).astype(int)
    return [[round(float(x[i]), 4), round(float(y[i]), 4)] for i in idx]


def evaluate(y_true, p) -> dict:
    from sklearn.metrics import roc_auc_score, average_precision_score, brier_score_loss, roc_curve, precision_recall_curve
    from sklearn.calibration import calibration_curve
    y_true = np.asarray(y_true).astype(int)
    p = np.asarray(p, dtype=float)
    out = {"n_test": int(len(y_true)), "positivos_test": int(y_true.sum()), "prevalencia_test": float(y_true.mean()) if len(y_true) else None}
    if len(y_true) == 0 or y_true.sum() == 0 or y_true.sum() == len(y_true):
        out.update({"roc_auc": None, "pr_auc": None, "brier": None})
        return out
    out["roc_auc"] = float(roc_auc_score(y_true, p))
    out["pr_auc"] = float(average_precision_score(y_true, p))
    out["brier"] = float(brier_score_loss(y_true, p))
    fpr, tpr, _ = roc_curve(y_true, p)
    prec, rec, _ = precision_recall_curve(y_true, p)
    out["roc_curve"] = _curve_points(fpr, tpr)
    out["pr_curve"] = _curve_points(rec[::-1], prec[::-1])
    try:
        pt, pp = calibration_curve(y_true, p, n_bins=8, strategy="quantile")
        out["calibracion"] = [[round(float(a), 4), round(float(b), 4)] for a, b in zip(pp, pt)]
    except Exception:
        out["calibracion"] = []
    # deciles / lift
    order = np.argsort(-p)
    n = len(p)
    dec = []
    base = y_true.mean()
    for d in range(10):
        lo, hi = int(d * n / 10), int((d + 1) * n / 10)
        sel = order[lo:hi]
        rate = float(y_true[sel].mean()) if len(sel) else 0.0
        dec.append({"decil": 10 - d, "n": int(len(sel)), "tasa_observada": round(rate, 4), "lift": round(rate / base, 2) if base > 0 else None,
                    "proba_media": round(float(p[sel].mean()), 4) if len(sel) else None})
    out["deciles"] = dec  # decil 10 = mayor riesgo
    top = order[: max(1, n // 10)]
    out["lift_top10"] = round(float(y_true[top].mean() / base), 2) if base > 0 else None
    out["recall_top10"] = round(float(y_true[top].sum() / y_true.sum()), 4)
    out["precision_top10"] = round(float(y_true[top].mean()), 4)
    top20 = order[: max(1, n // 5)]
    out["recall_top20"] = round(float(y_true[top20].sum() / y_true.sum()), 4)
    hist, edges = np.histogram(p, bins=20, range=(0, 1))
    out["hist_proba"] = {"edges": [round(float(e), 3) for e in edges], "counts": [int(c) for c in hist]}
    return out


def importances(pipe, cat_cols, num_cols) -> dict:
    pre = pipe.named_steps["pre"]
    model = pipe.named_steps["model"]
    imp = getattr(model, "feature_importances_", None)
    if imp is None:
        return {"detalle": [], "por_variable": []}
    try:
        names = list(pre.get_feature_names_out())
    except Exception:
        names = [f"f{i}" for i in range(len(imp))]
    det = pd.DataFrame({"feature": names, "importancia": imp})
    det["feature"] = det["feature"].str.replace("^num__", "", regex=True).str.replace("^cat__", "", regex=True)

    def base_var(f):
        for c in cat_cols:
            if f.startswith(c + "_"):
                return c
        return f
    det["variable"] = det["feature"].map(base_var)
    por_var = det.groupby("variable")["importancia"].sum().sort_values(ascending=False).reset_index()
    det = det.sort_values("importancia", ascending=False)
    return {
        "detalle": [{"feature": r.feature, "importancia": round(float(r.importancia), 5)} for r in det.head(25).itertuples()],
        "por_variable": [{"variable": r.variable, "importancia": round(float(r.importancia), 5)} for r in por_var.head(25).itertuples()],
    }


def train_binary(X: pd.DataFrame, y: np.ndarray, groups: np.ndarray, kind: str, seed: int, fast: bool, min_pos: int, refit: bool = True):
    """Entrena con split por trabajador. Devuelve (pipeline final, métricas, importancias) o None."""
    from sklearn.model_selection import GroupShuffleSplit
    from sklearn.pipeline import Pipeline
    y = np.asarray(y).astype(int)
    if y.sum() < min_pos or (len(y) - y.sum()) < min_pos:
        return None
    cat_cols = [c for c in X.columns if X[c].dtype == object or str(X[c].dtype) in ("string", "category")]
    num_cols = [c for c in X.columns if c not in cat_cols]
    X = X.copy()
    for c in cat_cols:
        X[c] = X[c].fillna("DESCONOCIDO").astype(str)
    for c in num_cols:
        X[c] = pd.to_numeric(X[c], errors="coerce").fillna(0).astype(float)
    gss = GroupShuffleSplit(n_splits=1, test_size=0.25, random_state=seed)
    tr, te = next(gss.split(X, y, groups))
    # garantizar positivos en ambos lados
    if y[te].sum() < 3 or y[tr].sum() < 3:
        rng = np.random.RandomState(seed)
        uniq = np.unique(groups)
        rng.shuffle(uniq)
        te_g = set(uniq[: len(uniq) // 4])
        te = np.array([i for i, g in enumerate(groups) if g in te_g])
        tr = np.array([i for i, g in enumerate(groups) if g not in te_g])
    model = _rf(300, seed, fast) if kind == "rf" else _hgb(seed)
    pipe = Pipeline([("pre", _make_preprocessor(cat_cols, num_cols)), ("model", model)])
    pipe.fit(X.iloc[tr], y[tr])
    p_te_raw = pipe.predict_proba(X.iloc[te])[:, 1]
    # Calibración sobre el conjunto de prueba (los modelos balanceados inflan la probabilidad;
    # para "casos esperados" se necesita probabilidad real). Métricas de ranking no cambian.
    cal = fit_calibrator(p_te_raw, y[te])
    p_te = cal(p_te_raw)
    met = evaluate(y[te], p_te)
    met["brier_sin_calibrar"] = float(np.mean((p_te_raw - y[te]) ** 2))
    met["n_train"] = int(len(tr))
    met["positivos_train"] = int(y[tr].sum())
    met["calibracion_metodo"] = cal.metodo
    imp = importances(pipe, cat_cols, num_cols) if kind == "rf" else {"detalle": [], "por_variable": []}
    if refit:
        final = Pipeline([("pre", _make_preprocessor(cat_cols, num_cols)), ("model", _rf(300, seed, fast) if kind == "rf" else _hgb(seed))])
        final.fit(X, y)
    else:
        final = pipe
    return (final, cal), met, imp, cat_cols, num_cols


class _Calibrator:
    def __init__(self, metodo, fn):
        self.metodo = metodo
        self._fn = fn

    def __call__(self, p):
        p = np.clip(np.asarray(p, dtype=float), 1e-6, 1 - 1e-6)
        return np.clip(self._fn(p), 1e-6, 1 - 1e-6)


def fit_calibrator(p, y):
    """Isotónica si hay suficientes positivos; si no, Platt (sigmoide sobre logit)."""
    y = np.asarray(y).astype(int)
    p = np.clip(np.asarray(p, dtype=float), 1e-6, 1 - 1e-6)
    try:
        if y.sum() >= 25 and len(y) >= 200:
            from sklearn.isotonic import IsotonicRegression
            iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
            iso.fit(p, y)
            # mezcla suave con Platt para evitar escalones duros
            from sklearn.linear_model import LogisticRegression
            lr = LogisticRegression(C=1e3)
            lr.fit(np.log(p / (1 - p)).reshape(-1, 1), y)
            return _Calibrator("isotonica+platt", lambda q: 0.5 * iso.predict(q) + 0.5 * lr.predict_proba(np.log(q / (1 - q)).reshape(-1, 1))[:, 1])
        from sklearn.linear_model import LogisticRegression
        lr = LogisticRegression(C=1e3)
        lr.fit(np.log(p / (1 - p)).reshape(-1, 1), y)
        return _Calibrator("platt", lambda q: lr.predict_proba(np.log(q / (1 - q)).reshape(-1, 1))[:, 1])
    except Exception:
        return _Calibrator("ninguna", lambda q: q)


def predict_pipe(pipe, X, cat_cols, num_cols):
    cal = None
    if isinstance(pipe, tuple):
        pipe, cal = pipe
    X = X.copy()
    for c in cat_cols:
        X[c] = X[c].fillna("DESCONOCIDO").astype(str)
    for c in num_cols:
        X[c] = pd.to_numeric(X[c], errors="coerce").fillna(0).astype(float)
    for c in cat_cols + num_cols:
        if c not in X.columns:
            X[c] = "DESCONOCIDO" if c in cat_cols else 0.0
    p = pipe.predict_proba(X[cat_cols + num_cols])[:, 1]
    return cal(p) if cal is not None else p


# ---------------------------------------------------------------------------
# 9. Pipeline completo
# ---------------------------------------------------------------------------

DEFAULT_CONFIG = {
    "horizontes": HORIZONTES,
    "fecha_corte": None,           # None → última fecha observada
    "umbral_ausentismo": "P80",    # "P80" (percentil) o número de días
    "min_positivos": 15,
    "min_positivos_patologia": 30,
    "max_patologias": 8,
    "max_cohortes": 6,
    "paso_cohortes_meses": 12,
    "min_historia_meses": 12,
    "el_fuente_base": True,
    "el_fuente_incapacidad": True,
    "el_fuente_pve_caso": False,
    "modo_rapido": False,
    "semilla": 42,
    "top_n": 20,
}


def _progress(cb, pct, msg):
    if cb:
        try:
            cb(pct, msg)
        except Exception:
            pass


def _rel(a, b):
    return round(float(a) / float(b), 2) if b and b > 0 else None


def aggregate_risk(df: pd.DataFrame, seg: str, pcol: str, hist_cols: dict, top_n: int, label_total: str) -> list:
    """Tabla de riesgo por segmento: n, prob media, casos esperados, riesgo relativo, hist."""
    if seg not in df.columns:
        return []
    g = df.groupby(seg)
    tab = pd.DataFrame({
        "n_trabajadores": g.size(),
        "prob_media": g[pcol].mean(),
        "casos_esperados": g[pcol].sum(),
        "n_decil_10": g["decil"].apply(lambda s: int((s == 10).sum())),
    })
    for name, col in hist_cols.items():
        if col in df.columns:
            tab[name] = g[col].sum()
    glob = df[pcol].mean()
    tab["riesgo_relativo"] = (tab["prob_media"] / glob).round(2) if glob > 0 else None
    tab["pct_en_decil_10"] = (tab["n_decil_10"] / tab["n_trabajadores"] * 100).round(1)
    tab = tab.sort_values(["casos_esperados", "prob_media"], ascending=False).reset_index().rename(columns={seg: label_total})
    tab["prob_media"] = (tab["prob_media"] * 100).round(2)
    tab["casos_esperados"] = tab["casos_esperados"].round(2)
    tab["ranking"] = np.arange(1, len(tab) + 1)
    cols = ["ranking", label_total, "n_trabajadores", "prob_media", "casos_esperados", "riesgo_relativo", "n_decil_10", "pct_en_decil_10"] + list(hist_cols.keys())
    cols = [c for c in cols if c in tab.columns]
    return records(tab[cols].head(top_n if top_n else len(tab)))


def records(df: pd.DataFrame) -> list:
    """DataFrame → lista de dicts JSON-safe."""
    if df is None or len(df) == 0:
        return []
    d = df.copy()
    for c in d.columns:
        if pd.api.types.is_datetime64_any_dtype(d[c]):
            d[c] = d[c].dt.strftime("%Y-%m-%d")
    d = d.astype(object).where(d.notna(), None)
    out = []
    for row in d.itertuples(index=False):
        rec = {}
        for k, v in zip(d.columns, row):
            if isinstance(v, (np.integer,)):
                v = int(v)
            elif isinstance(v, (np.floating,)):
                v = None if np.isnan(v) else float(v)
            elif isinstance(v, (np.bool_,)):
                v = bool(v)
            elif isinstance(v, (pd.Timestamp, datetime)):
                v = v.strftime("%Y-%m-%d")
            rec[str(k)] = v
        out.append(rec)
    return out


def run_pipeline(tables: dict, roles: dict, mappings: dict | None = None, config: dict | None = None, progress=None) -> dict:
    """
    tables   : {clave: DataFrame}
    roles    : {clave: rol}  (rol ∈ ROLES)
    mappings : {clave: {campo: columna}}  (opcional; si falta se sugiere)
    config   : ver DEFAULT_CONFIG
    """
    cfg = dict(DEFAULT_CONFIG)
    cfg.update({k: v for k, v in (config or {}).items() if v is not None})
    mappings = mappings or {}
    log: list = []
    seed = int(cfg["semilla"])
    fast = bool(cfg["modo_rapido"])
    _progress(progress, 2, "Estandarizando bases…")
    src = prepare_sources(tables, roles, mappings, log)
    if not src:
        raise ValueError("No se pudo estandarizar ninguna base. Revise el mapeo de columnas (identificación y fechas).")
    master = build_master(src, log)
    dmin, dmax = date_span(src)
    if dmin is None:
        raise ValueError("No hay fechas válidas en incapacidades, PVE, accidentes o enfermedad laboral.")
    t_score = pd.Timestamp(cfg["fecha_corte"]) if cfg.get("fecha_corte") else pd.Timestamp(dmax).normalize()
    span_m = months_between(pd.Series([dmin]), t_score).iloc[0]
    log.append(f"[datos] Ventana observada: {pd.Timestamp(dmin).date()} → {pd.Timestamp(dmax).date()} ({span_m:.0f} meses). Fecha de corte para predicción: {t_score.date()}.")

    first_el = first_el_dates(src, cfg)
    el_ev = el_events_frame(src, cfg)
    n_el = int(len(first_el))
    if n_el < cfg["min_positivos"] and "pve" in src and not cfg.get("el_fuente_pve_caso"):
        cfg["el_fuente_pve_caso"] = True
        first_el = first_el_dates(src, cfg)
        el_ev = el_events_frame(src, cfg)
        log.append(f"[AVISO] Solo {n_el} trabajadores con enfermedad laboral; se incorporan los 'casos' del PVE como proxy de EL ({len(first_el)} en total).")
        n_el = int(len(first_el))
    log.append(f"[etiquetas] Trabajadores con enfermedad laboral (todas las fuentes activas): {n_el}.")

    # ---- Cohortes de entrenamiento por horizonte
    horizontes = [int(h) for h in cfg["horizontes"]]
    cohortes_info = []
    datasets = {}
    hist_min_months = int(cfg["min_historia_meses"])
    for h in horizontes:
        t0s = []
        t0 = add_months(t_score, -h)
        while len(t0s) < int(cfg["max_cohortes"]) and months_between(pd.Series([dmin]), t0).iloc[0] >= hist_min_months:
            t0s.append(t0)
            t0 = add_months(t0, -int(cfg["paso_cohortes_meses"]))
        datasets[h] = t0s
        cohortes_info.append({"horizonte": h, "n_cohortes": len(t0s), "fechas_corte": [t.strftime("%Y-%m-%d") for t in t0s]})
    _progress(progress, 8, "Construyendo cohortes y features…")

    # ---- Umbral de ausentismo
    results = {"version": VERSION, "config": {k: (v if not isinstance(v, pd.Timestamp) else str(v.date())) for k, v in cfg.items()},
               "fecha_corte": t_score.strftime("%Y-%m-%d"), "ventana_datos": [pd.Timestamp(dmin).strftime("%Y-%m-%d"), pd.Timestamp(dmax).strftime("%Y-%m-%d")],
               "log": log, "cohortes": cohortes_info, "horizontes": {}, "fuentes": {r: {"registros": int(len(d)), "trabajadores": int(d["id"].nunique())} for r, d in src.items()}}

    # ---- Población a predecir
    pop_mask = population_at(master, t_score)
    if "activo" in master.columns:
        act = master["activo"]
        pop_mask &= act.isna() | act.astype(object).map(lambda v: v is not False)
    score_ids = master.loc[pop_mask, "id"].reset_index(drop=True)
    if len(score_ids) == 0:
        score_ids = master["id"].reset_index(drop=True)
        log.append("[AVISO] No se identificaron trabajadores activos en la fecha de corte; se puntúa a todos.")
    results["poblacion_prediccion"] = int(len(score_ids))
    X_score = build_features(master, src, t_score, score_ids)
    fe_score = X_score.index.map(first_el).to_series(index=X_score.index)
    el_prev_score = (fe_score <= t_score).fillna(False).values

    # ---- Entrenamiento por horizonte
    trained = {}
    pat_groups_all = [g for g, _ in GRUPOS_PATOLOGICOS if g != "OTROS"]
    n_h = len(horizontes)
    for i, h in enumerate(horizontes):
        base_pct = 10 + int(70 * i / n_h)
        _progress(progress, base_pct, f"Horizonte {h} meses: construyendo dataset…")
        parts = []
        for t0 in datasets[h]:
            m = population_at(master, t0)
            ids = master.loc[m, "id"].reset_index(drop=True)
            if len(ids) == 0:
                continue
            X = build_features(master, src, t0, ids)
            L = build_labels(ids, src, t0, h, first_el, cfg)
            X["_t0"] = t0
            parts.append(pd.concat([X, L], axis=1))
        hres = {"horizonte": h, "n_cohortes": len(datasets[h]), "modelos": {}}
        if not parts:
            hres["estado"] = "sin_cohortes"
            log.append(f"[{h}m] Datos insuficientes para observar {h} meses completos: se extrapolará desde el horizonte observable más largo.")
            trained[h] = hres
            continue
        D = pd.concat(parts, axis=0)
        D = D.reset_index().rename(columns={"index": "id"}) if "id" not in D.columns else D.reset_index(drop=True)
        hres["n_filas_entrenamiento"] = int(len(D))
        hres["n_trabajadores_entrenamiento"] = int(D["id"].nunique())
        feat_cols = [c for c in D.columns if c not in ("id", "_t0", "y_el", "y_el_prev", "y_aus", "dias_aus_h", "n_inc_h") and not c.startswith("y_pat_")]
        groups = D["id"].values

        # umbral ausentismo
        if isinstance(cfg["umbral_ausentismo"], str) and cfg["umbral_ausentismo"].upper().startswith("P"):
            q = float(cfg["umbral_ausentismo"][1:]) / 100.0
            thr = float(np.quantile(D["dias_aus_h"], q))
            thr = max(thr, 1.0)
        else:
            thr = float(cfg["umbral_ausentismo"])
        hres["umbral_ausentismo_dias"] = thr
        D["y_aus"] = (D["dias_aus_h"] >= thr).astype(int)

        # --- EL (incidencia: excluir prevalentes)
        _progress(progress, base_pct + 8, f"Horizonte {h} meses: entrenando enfermedad laboral…")
        inc_mask = D["y_el_prev"] == 0
        y_el = D.loc[inc_mask, "y_el"].values
        hres["positivos_el"] = int(y_el.sum())
        hres["prevalencia_el"] = float(y_el.mean()) if len(y_el) else None
        r = train_binary(D.loc[inc_mask, feat_cols], y_el, groups[inc_mask.values], "rf", seed, fast, int(cfg["min_positivos"]))
        if r:
            pipe, met, imp, cc, nc = r
            hres["modelos"]["el"] = {"estado": "entrenado", "metricas": met, "importancias": imp, "n_positivos": int(y_el.sum()), "n_filas": int(inc_mask.sum())}
            hres["_pipe_el"] = (pipe, cc, nc)
        else:
            hres["modelos"]["el"] = {"estado": "insuficiente", "n_positivos": int(y_el.sum()), "n_filas": int(inc_mask.sum())}
            log.append(f"[{h}m] Enfermedad laboral: solo {int(y_el.sum())} positivos (< {cfg['min_positivos']}); se extrapolará si hay otro horizonte entrenado.")

        # --- Ausentismo
        if "incapacidades" in src:
            _progress(progress, base_pct + 14, f"Horizonte {h} meses: entrenando ausentismo…")
            y_aus = D["y_aus"].values
            hres["positivos_aus"] = int(y_aus.sum())
            r = train_binary(D[feat_cols], y_aus, groups, "rf", seed, fast, int(cfg["min_positivos"]))
            if r:
                pipe, met, imp, cc, nc = r
                hres["modelos"]["aus"] = {"estado": "entrenado", "metricas": met, "importancias": imp, "n_positivos": int(y_aus.sum()), "n_filas": int(len(D)), "umbral_dias": thr}
                hres["_pipe_aus"] = (pipe, cc, nc)
            else:
                hres["modelos"]["aus"] = {"estado": "insuficiente", "n_positivos": int(y_aus.sum())}
            # --- Patologías
            hres["modelos"]["patologias"] = {}
            pats = [g for g in pat_groups_all if D[f"y_pat_{g}"].sum() >= int(cfg["min_positivos_patologia"])]
            pats = sorted(pats, key=lambda g: -int(D[f"y_pat_{g}"].sum()))[: int(cfg.get("max_patologias", 8))]
            for j, g in enumerate(pats):
                _progress(progress, base_pct + 16 + int(6 * j / max(1, len(pats))), f"Horizonte {h} meses: patología {GRUPO_LABEL[g]}…")
                yg = D[f"y_pat_{g}"].values
                r = train_binary(D[feat_cols], yg, groups, "hgb", seed, fast, int(cfg["min_positivos_patologia"]), refit=False)
                if r:
                    pipe, met, imp, cc, nc = r
                    hres["modelos"]["patologias"][g] = {"estado": "entrenado", "metricas": {k: v for k, v in met.items() if k in ("roc_auc", "pr_auc", "prevalencia_test", "lift_top10", "n_test", "positivos_test")}, "n_positivos": int(yg.sum())}
                    hres[f"_pipe_pat_{g}"] = (pipe, cc, nc)
        hres["estado"] = "entrenado" if any(m.get("estado") == "entrenado" for k, m in hres["modelos"].items() if k != "patologias") else "insuficiente"
        hres["_D"] = D
        trained[h] = hres

    # ---- Scoring de la población actual + extrapolaciones
    _progress(progress, 82, "Puntuando población actual…")
    obs_el = [h for h in horizontes if "_pipe_el" in trained.get(h, {})]
    obs_aus = [h for h in horizontes if "_pipe_aus" in trained.get(h, {})]
    preds = pd.DataFrame(index=X_score.index)
    base_cols = [c for c in ["cargo", "planta", "area", "regional", "sociedad", "sexo", "tipo_contrato"] if c in X_score.columns]
    for c in base_cols:
        preds[c] = X_score[c].values
    for c in ["edad_t0", "antiguedad_meses_t0", "inc_n_36m", "inc_dias_36m", "at_n_36m", "pve_clasif_ultima", "pve_clasif_max_36m"]:
        if c in X_score.columns:
            preds[c] = X_score[c].values
    preds["el_previa"] = el_prev_score.astype(int)

    def _extrap(p_from, h_from, h_to):
        p = np.clip(np.asarray(p_from, dtype=float), 1e-6, 1 - 1e-6)
        return 1 - (1 - p) ** (h_to / h_from)

    hist_cols_map = {}
    # históricos para tablas
    hist = pd.DataFrame(index=X_score.index)
    if "incapacidades" in src:
        inc = src["incapacidades"]
        inc = inc[(inc["origen"] != "LIC") & (inc["fecha_inicio"] <= t_score)]
        w = _window(inc, "fecha_inicio", t_score, 36)
        hist["dias_incap_hist_36m"] = hist.index.map(w.groupby("id")["dias"].sum()).fillna(0).astype(float)
        hist["n_incap_hist_36m"] = hist.index.map(w.groupby("id").size()).fillna(0).astype(float)
        hist_cols_map.update({"dias_incap_hist_36m": "dias_incap_hist_36m", "n_incap_hist_36m": "n_incap_hist_36m"})
    if "accidentes" in src:
        w = _window(src["accidentes"], "fecha", t_score, 36)
        hist["n_at_hist_36m"] = hist.index.map(w.groupby("id").size()).fillna(0).astype(float)
        hist_cols_map["n_at_hist_36m"] = "n_at_hist_36m"
    hist["el_hist"] = el_prev_score.astype(int)
    hist_cols_map["el_hist"] = "el_hist"
    for c in hist.columns:
        preds[c] = hist[c].values

    # mezcla histórica de patologías EL por cargo (empírico-bayes)
    el_mix_global = el_ev["grupo"].value_counts(normalize=True) if len(el_ev) else pd.Series(dtype=float)
    el_ev_m = el_ev.merge(master[["id", "cargo", "planta"]], on="id", how="left") if len(el_ev) else el_ev

    for h in horizontes:
        hres = trained.get(h, {"horizonte": h, "modelos": {}, "estado": "sin_cohortes"})
        out = {"horizonte": h, "estado": hres.get("estado"), "n_cohortes": hres.get("n_cohortes", 0), "n_filas_entrenamiento": hres.get("n_filas_entrenamiento"),
               "n_trabajadores_entrenamiento": hres.get("n_trabajadores_entrenamiento"), "umbral_ausentismo_dias": hres.get("umbral_ausentismo_dias"),
               "modelos": {}}
        # ---- EL
        tag = f"prob_el_{h}m"
        if "_pipe_el" in hres:
            pipe, cc, nc = hres["_pipe_el"]
            p = predict_pipe(pipe, X_score, cc, nc)
            out["modelos"]["el"] = dict(hres["modelos"]["el"], modo="directo")
        elif obs_el:
            hf = max(obs_el) if not [x for x in obs_el if x < h] else max([x for x in obs_el if x < h])
            pipe, cc, nc = trained[hf]["_pipe_el"]
            p = _extrap(predict_pipe(pipe, X_score, cc, nc), hf, h)
            out["modelos"]["el"] = {"estado": "extrapolado", "modo": "extrapolado", "desde_horizonte": hf, "metricas": trained[hf]["modelos"]["el"]["metricas"], "importancias": trained[hf]["modelos"]["el"]["importancias"],
                                    "nota": f"Sin observación completa de {h} meses: probabilidad extrapolada desde el modelo de {hf} meses con riesgo constante p_h = 1-(1-p)^(h/{hf})."}
            log.append(f"[{h}m] Enfermedad laboral extrapolada desde {hf}m (riesgo constante).")
        else:
            p = None
            out["modelos"]["el"] = {"estado": "no_disponible", "nota": "No hay suficientes casos de enfermedad laboral para entrenar."}
        if p is not None:
            # prevalentes: ya tienen EL → probabilidad de nueva EL no aplica; se marca
            preds[tag] = np.round(p, 4)
            preds[f"decil_el_{h}m"] = (pd.Series(p).rank(method="first", pct=True).mul(10).apply(np.ceil).clip(1, 10).astype(int)).values
        # ---- Ausentismo
        tag_a = f"prob_aus_{h}m"
        if "_pipe_aus" in hres:
            pipe, cc, nc = hres["_pipe_aus"]
            pa = predict_pipe(pipe, X_score, cc, nc)
            out["modelos"]["aus"] = dict(hres["modelos"]["aus"], modo="directo")
        elif obs_aus:
            hf = max([x for x in obs_aus if x < h]) if [x for x in obs_aus if x < h] else max(obs_aus)
            pipe, cc, nc = trained[hf]["_pipe_aus"]
            pa = _extrap(predict_pipe(pipe, X_score, cc, nc), hf, h)
            out["modelos"]["aus"] = {"estado": "extrapolado", "modo": "extrapolado", "desde_horizonte": hf, "metricas": trained[hf]["modelos"]["aus"]["metricas"], "importancias": trained[hf]["modelos"]["aus"]["importancias"],
                                     "umbral_dias": trained[hf]["modelos"]["aus"].get("umbral_dias"), "nota": f"Extrapolado desde {hf} meses (riesgo constante)."}
        else:
            pa = None
            out["modelos"]["aus"] = {"estado": "no_disponible"}
        if pa is not None:
            preds[tag_a] = np.round(pa, 4)
            preds[f"decil_aus_{h}m"] = (pd.Series(pa).rank(method="first", pct=True).mul(10).apply(np.ceil).clip(1, 10).astype(int)).values
        # ---- Patologías (probabilidad de incapacidad por grupo)
        out["modelos"]["patologias"] = {}
        pat_probs = {}
        pats_here = {k[len("_pipe_pat_"):]: v for k, v in hres.items() if k.startswith("_pipe_pat_")}
        src_h = h
        if not pats_here:
            cands = [x for x in horizontes if any(k.startswith("_pipe_pat_") for k in trained.get(x, {}))]
            if cands:
                src_h = max([x for x in cands if x < h]) if [x for x in cands if x < h] else max(cands)
                pats_here = {k[len("_pipe_pat_"):]: v for k, v in trained[src_h].items() if k.startswith("_pipe_pat_")}
        for g, (pipe, cc, nc) in pats_here.items():
            pg = predict_pipe(pipe, X_score, cc, nc)
            if src_h != h:
                pg = _extrap(pg, src_h, h)
            pat_probs[g] = pg
            info = dict(trained[src_h]["modelos"]["patologias"][g])
            info["modo"] = "directo" if src_h == h else f"extrapolado desde {src_h}m"
            out["modelos"]["patologias"][g] = info
            preds[f"prob_{g.lower()}_{h}m"] = np.round(pg, 4)

        # ---- Tablas agregadas
        top_n = int(cfg["top_n"]) or None
        tablas = {}
        if p is not None:
            preds["decil"] = preds[f"decil_el_{h}m"]
            for seg, lab in [("cargo", "cargo"), ("planta", "planta"), ("area", "area"), ("regional", "regional")]:
                if seg in preds.columns and preds[seg].nunique() > 1:
                    tablas[f"el_por_{seg}"] = aggregate_risk(preds, seg, tag, hist_cols_map, top_n, lab)
            # patologías esperadas de EL por cargo / planta (mezcla histórica shrink)
            if len(el_ev_m):
                k = 5.0
                for seg in ["cargo", "planta"]:
                    if seg not in preds.columns:
                        continue
                    exp_seg = preds.groupby(seg)[tag].sum()
                    cnt = el_ev_m.groupby([seg, "grupo"]).size().unstack(fill_value=0) if seg in el_ev_m.columns else pd.DataFrame()
                    rows = []
                    for s, e in exp_seg.sort_values(ascending=False).head(top_n or 20).items():
                        n_s = cnt.loc[s].sum() if (len(cnt) and s in cnt.index) else 0
                        for g, _ in GRUPOS_PATOLOGICOS:
                            n_g = cnt.loc[s, g] if (len(cnt) and s in cnt.index and g in cnt.columns) else 0
                            pg = (n_g + k * el_mix_global.get(g, 0.0)) / (n_s + k) if (n_s + k) > 0 else 0
                            if pg > 0.01:
                                rows.append({seg: s, "grupo_patologico": GRUPO_LABEL[g], "casos_el_esperados": round(float(e * pg), 3), "participacion_pct": round(float(pg * 100), 1), "casos_el_historicos": int(n_g)})
                    tablas[f"el_patologia_por_{seg}"] = rows
                tablas["el_patologias_global"] = [{"grupo_patologico": GRUPO_LABEL[g], "casos_el_esperados": round(float(preds[tag].sum() * el_mix_global.get(g, 0.0)), 2), "participacion_pct": round(float(el_mix_global.get(g, 0.0) * 100), 1),
                                                   "casos_el_historicos": int((el_ev["grupo"] == g).sum())} for g, _ in GRUPOS_PATOLOGICOS if el_mix_global.get(g, 0.0) > 0]
            del preds["decil"]
        if pa is not None:
            preds["decil"] = preds[f"decil_aus_{h}m"]
            for seg, lab in [("cargo", "cargo"), ("planta", "planta"), ("area", "area"), ("regional", "regional")]:
                if seg in preds.columns and preds[seg].nunique() > 1:
                    tablas[f"aus_por_{seg}"] = aggregate_risk(preds, seg, tag_a, hist_cols_map, top_n, lab)
            del preds["decil"]
        if pat_probs:
            rows = []
            for g, pg in pat_probs.items():
                hist_n = 0
                hist_d = 0.0
                if "incapacidades" in src:
                    inc = src["incapacidades"]
                    w = _window(inc[inc["grupo"] == g], "fecha_inicio", t_score, 36)
                    hist_n, hist_d = int(len(w)), float(w["dias"].sum())
                rows.append({"grupo_patologico": GRUPO_LABEL[g], "codigo_grupo": g, "trabajadores_esperados_con_incapacidad": round(float(pg.sum()), 1), "prob_media_pct": round(float(pg.mean() * 100), 2),
                             "incapacidades_hist_36m": hist_n, "dias_hist_36m": round(hist_d, 0), "roc_auc": out["modelos"]["patologias"][g]["metricas"].get("roc_auc")})
            rows.sort(key=lambda r: -r["trabajadores_esperados_con_incapacidad"])
            tablas["patologias"] = rows
            for seg in ["cargo", "planta"]:
                if seg in preds.columns:
                    mat = preds.groupby(seg)[[f"prob_{g.lower()}_{h}m" for g in pat_probs]].sum()
                    mat.columns = [GRUPO_LABEL[g] for g in pat_probs]
                    mat["total"] = mat.sum(axis=1)
                    mat = mat.sort_values("total", ascending=False).head(top_n or 20).round(2).reset_index()
                    tablas[f"{seg}_x_patologia"] = records(mat)
        # ---- Historia descriptiva de patologías (incapacidades) en 36m
        if "incapacidades" in src:
            inc = src["incapacidades"]
            w = _window(inc[inc["origen"] != "LIC"], "fecha_inicio", t_score, 36)
            desc = w.groupby("grupo").agg(n_incapacidades=("id", "size"), trabajadores=("id", "nunique"), dias=("dias", "sum")).sort_values("dias", ascending=False).reset_index()
            desc["grupo_patologico"] = desc["grupo"].map(GRUPO_LABEL)
            tablas["patologias_historico_36m"] = records(desc[["grupo_patologico", "n_incapacidades", "trabajadores", "dias"]])
            topdx = w.groupby(w["dx_desc"].fillna(w["cie"]).fillna("SIN DIAGNÓSTICO") if "dx_desc" in w.columns else w["cie"].fillna("SIN DIAGNÓSTICO")).agg(n=("id", "size"), dias=("dias", "sum")).sort_values("dias", ascending=False).head(25).reset_index()
            topdx.columns = ["diagnostico", "n_incapacidades", "dias"]
            tablas["top_diagnosticos_36m"] = records(topdx)
        out["tablas"] = tablas
        # ---- Plan de intervención por deciles
        if p is not None:
            dec = preds.groupby(f"decil_el_{h}m").agg(n=(tag, "size"), prob_media=(tag, "mean"), casos_esperados=(tag, "sum")).reset_index().sort_values(f"decil_el_{h}m", ascending=False)
            dec["prob_media"] = (dec["prob_media"] * 100).round(2)
            dec["casos_esperados"] = dec["casos_esperados"].round(2)
            dec = dec.rename(columns={f"decil_el_{h}m": "decil"})
            dec["accion_sugerida"] = dec["decil"].map(lambda d: "Intervención prioritaria (valoración médica, PVE, ajuste de tarea)" if d >= 9 else ("Vigilancia reforzada / tamizaje" if d >= 7 else "Promoción y prevención estándar"))
            out["plan_deciles"] = records(dec)
        results["horizontes"][str(h)] = out

    # ---- Predicciones individuales (una hoja por horizonte usa las mismas columnas base)
    preds = preds.reset_index().rename(columns={"index": "id", "id": "identificacion"})
    if "identificacion" not in preds.columns:
        preds = preds.rename(columns={preds.columns[0]: "identificacion"})
    results["predicciones"] = records(preds)
    results["columnas_predicciones"] = list(preds.columns)

    # ---- Diagnóstico de datos
    diag = {"trabajadores_maestro": int(len(master)), "en_planta": int(master["en_planta"].sum()) if "en_planta" in master.columns else 0,
            "poblacion_prediccion": int(len(score_ids)), "fecha_corte": t_score.strftime("%Y-%m-%d")}
    for cat in ["cargo", "planta", "area", "regional", "sociedad"]:
        if cat in master.columns:
            diag[f"n_{cat}"] = int(master[cat].nunique())
    results["diagnostico"] = diag
    results["grupos_patologicos"] = GRUPO_LABEL
    results["mapeos_usados"] = {k: (mappings.get(k) or suggest_mapping(tables[k], roles[k])) for k in roles if k in tables and roles[k] in ROLES}
    results["roles_usados"] = {k: v for k, v in roles.items() if v in ROLES}
    _progress(progress, 100, "Listo.")
    return results


# ---------------------------------------------------------------------------
# 10. Tablas Excel por horizonte (hoja → registros)
# ---------------------------------------------------------------------------

GLOSARIO = [
    ("Enfermedad laboral (EL)", "Ley 1562/2012 art. 4: la contraída como resultado de la exposición a factores de riesgo inherentes a la actividad laboral o del medio en que el trabajador se ha visto obligado a trabajar. Tabla: Decreto 1477/2014 (mod. Decreto 676/2020)."),
    ("Accidente de trabajo (AT)", "Ley 1562/2012 art. 3: suceso repentino que sobreviene por causa o con ocasión del trabajo y produce lesión orgánica, perturbación funcional, invalidez o muerte."),
    ("Incapacidad temporal", "Prestación por la que el trabajador no puede desempeñar su labor por un tiempo determinado (origen común o laboral). Base del ausentismo por causa médica."),
    ("Ausentismo", "Días no trabajados por incapacidad (se excluyen licencias de maternidad/paternidad, permisos y vacaciones). 'Ausentismo alto' = días en el horizonte ≥ umbral (percentil o días fijos)."),
    ("PVE", "Programa de Vigilancia Epidemiológica (Decreto 1072/2015, Res. 0312/2019): seguimiento sistemático de la salud frente a un peligro (osteomuscular, auditivo, psicosocial, etc.). Clasificación típica: sano → sintomático → sospechoso → caso."),
    ("Caso / sintomático", "Sintomático: reporta síntomas sin diagnóstico; sospechoso: hallazgos clínicos compatibles; caso: diagnóstico confirmado (puede derivar en calificación de origen laboral)."),
    ("Planta de personal", "Listado de trabajadores con cargo, área, planta/sede, fechas de ingreso/retiro y demografía. Define la población expuesta (denominador)."),
    ("Horizonte", "Ventana futura (12, 36, 60 meses) tras la fecha de corte en la que se observa si ocurre el evento."),
    ("Fecha de corte (t0)", "Momento en que se 'congela' la información: las variables usan solo datos ≤ t0 y la etiqueta solo datos en (t0, t0+h]."),
    ("Probabilidad / decil", "Probabilidad estimada del evento en el horizonte; decil 10 = 10 % de trabajadores con mayor riesgo."),
    ("Riesgo relativo", "Probabilidad media del segmento dividida por la probabilidad media global."),
    ("Casos esperados", "Suma de probabilidades individuales en el segmento: número esperado de trabajadores con el evento."),
    ("ROC-AUC", "Capacidad de ordenar correctamente (0.5 azar, 1 perfecto)."),
    ("PR-AUC", "Precisión-recall promedio; relevante en eventos raros (compárese con la prevalencia)."),
    ("Lift decil 10", "Cuántas veces más eventos hay en el decil de mayor riesgo frente al promedio."),
    ("Extrapolado", "Horizonte sin observación completa: p_h = 1 − (1 − p_obs)^(h/h_obs) desde el horizonte observado más largo (supuesto de riesgo constante)."),
]


def excel_tables_for_horizon(results: dict, h: int) -> dict:
    """Devuelve {nombre_hoja: [registros]} para el horizonte h."""
    H = results["horizontes"][str(h)]
    sheets = {}
    resumen = [
        {"indicador": "Versión del motor", "valor": results["version"]},
        {"indicador": "Horizonte (meses)", "valor": h},
        {"indicador": "Fecha de corte (predicción)", "valor": results["fecha_corte"]},
        {"indicador": "Ventana de datos", "valor": f"{results['ventana_datos'][0]} a {results['ventana_datos'][1]}"},
        {"indicador": "Trabajadores puntuados", "valor": results["poblacion_prediccion"]},
        {"indicador": "Cohortes de entrenamiento", "valor": H.get("n_cohortes")},
        {"indicador": "Filas de entrenamiento", "valor": H.get("n_filas_entrenamiento")},
        {"indicador": "Umbral ausentismo alto (días)", "valor": H.get("umbral_ausentismo_dias")},
    ]
    for key, lab in [("el", "Enfermedad laboral"), ("aus", "Ausentismo alto")]:
        m = H["modelos"].get(key, {})
        resumen.append({"indicador": f"{lab} · estado", "valor": m.get("estado")})
        met = m.get("metricas") or {}
        for mk, ml in [("roc_auc", "ROC-AUC"), ("pr_auc", "PR-AUC"), ("prevalencia_test", "Prevalencia test"), ("lift_top10", "Lift decil 10"), ("recall_top10", "Recall decil 10"), ("brier", "Brier")]:
            if met.get(mk) is not None:
                resumen.append({"indicador": f"{lab} · {ml}", "valor": round(met[mk], 4)})
        if m.get("nota"):
            resumen.append({"indicador": f"{lab} · nota", "valor": m["nota"]})
    preds = results["predicciones"]
    if preds:
        tag = f"prob_el_{h}m"
        if tag in preds[0]:
            tot = sum((r.get(tag) or 0) for r in preds)
            resumen.append({"indicador": "Casos EL esperados en el horizonte", "valor": round(tot, 1)})
        tag = f"prob_aus_{h}m"
        if tag in preds[0]:
            tot = sum((r.get(tag) or 0) for r in preds)
            resumen.append({"indicador": "Trabajadores esperados con ausentismo alto", "valor": round(tot, 1)})
    sheets["Resumen"] = resumen
    # métricas detalladas
    metr = []
    for key, lab in [("el", "Enfermedad laboral"), ("aus", "Ausentismo alto")]:
        m = H["modelos"].get(key, {})
        met = m.get("metricas") or {}
        row = {"modelo": lab, "estado": m.get("estado"), "modo": m.get("modo")}
        for k in ["n_train", "positivos_train", "n_test", "positivos_test", "prevalencia_test", "roc_auc", "pr_auc", "brier", "lift_top10", "recall_top10", "precision_top10", "recall_top20"]:
            row[k] = met.get(k)
        metr.append(row)
    for g, m in (H["modelos"].get("patologias") or {}).items():
        met = m.get("metricas") or {}
        metr.append({"modelo": f"Incapacidad por {GRUPO_LABEL[g]}", "estado": m.get("estado"), "modo": m.get("modo"), "n_test": met.get("n_test"), "positivos_test": met.get("positivos_test"),
                     "prevalencia_test": met.get("prevalencia_test"), "roc_auc": met.get("roc_auc"), "pr_auc": met.get("pr_auc"), "lift_top10": met.get("lift_top10")})
    sheets["Metricas"] = metr
    # deciles
    for key, lab in [("el", "Deciles_EL"), ("aus", "Deciles_Ausentismo")]:
        met = (H["modelos"].get(key) or {}).get("metricas") or {}
        if met.get("deciles"):
            sheets[lab] = met["deciles"]
    # tablas
    T = H.get("tablas", {})
    names = [("el_por_cargo", "EL_por_cargo"), ("el_por_planta", "EL_por_planta"), ("el_por_area", "EL_por_area"), ("el_por_regional", "EL_por_regional"),
             ("el_patologias_global", "EL_patologias"), ("el_patologia_por_cargo", "EL_patologia_x_cargo"), ("el_patologia_por_planta", "EL_patologia_x_planta"),
             ("aus_por_cargo", "Ausentismo_por_cargo"), ("aus_por_planta", "Ausentismo_por_planta"), ("aus_por_area", "Ausentismo_por_area"), ("aus_por_regional", "Ausentismo_por_regional"),
             ("patologias", "Patologias_incapacidad"), ("cargo_x_patologia", "Cargo_x_Patologia"), ("planta_x_patologia", "Planta_x_Patologia"),
             ("patologias_historico_36m", "Patologias_historico_36m"), ("top_diagnosticos_36m", "Top_diagnosticos_36m")]
    for k, sn in names:
        if T.get(k):
            sheets[sn] = T[k]
    if H.get("plan_deciles"):
        sheets["Plan_intervencion"] = H["plan_deciles"]
    # importancias
    for key, lab in [("el", "Importancias_EL"), ("aus", "Importancias_Ausentismo")]:
        imp = (H["modelos"].get(key) or {}).get("importancias") or {}
        if imp.get("por_variable"):
            sheets[lab] = imp["por_variable"]
    # predicciones (solo columnas del horizonte)
    if preds:
        keep_suffix = f"_{h}m"
        cols = [c for c in results["columnas_predicciones"] if not re.search(r"_\d+m$", c) or c.endswith(keep_suffix)]
        rows = [{c: r.get(c) for c in cols} for r in preds]
        key_sort = f"prob_el_{h}m" if f"prob_el_{h}m" in cols else (f"prob_aus_{h}m" if f"prob_aus_{h}m" in cols else None)
        if key_sort:
            rows.sort(key=lambda r: -(r.get(key_sort) or 0))
        sheets["Predicciones_trabajadores"] = rows
    sheets["Cohortes"] = [{"horizonte": c["horizonte"], "n_cohortes": c["n_cohortes"], "fechas_corte": ", ".join(c["fechas_corte"])} for c in results["cohortes"] if c["horizonte"] == h]
    sheets["Mapeo_columnas"] = [{"tabla": k, "rol": results["roles_usados"].get(k), "campo": f, "columna_origen": c} for k, mp in results["mapeos_usados"].items() for f, c in mp.items()]
    sheets["Log"] = [{"mensaje": m} for m in results["log"]]
    sheets["Glosario"] = [{"concepto": a, "definicion": b} for a, b in GLOSARIO]
    return sheets


def results_to_json(results: dict) -> str:
    return json.dumps(results, ensure_ascii=False, default=_json_default)


def _json_default(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return None if np.isnan(o) else float(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, (pd.Timestamp, datetime)):
        return o.strftime("%Y-%m-%d")
    if isinstance(o, np.ndarray):
        return o.tolist()
    return str(o)
