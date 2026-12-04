# -*- coding: utf-8 -*-
"""
Genera 5 bases sintéticas (Excel) con la estructura típica de una empresa manufacturera
colombiana para probar el modelo: planta de personal, incapacidades, PVE, accidentes de
trabajo y enfermedad laboral calificada. Los nombres de columna son intencionalmente
heterogéneos (tildes, mayúsculas, espacios) para probar la detección automática.

Uso:
    python generar_datos_sinteticos.py --out ./salida --n 2500 --inicio 2018-01-01 --fin 2024-12-31
"""
import argparse
import random
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

CARGOS = [
    ("OPERARIO DE PRODUCCION", 0.30, 2.2, 1.6), ("OPERARIO MONTACARGAS", 0.06, 1.8, 1.4), ("AUXILIAR DE BODEGA", 0.08, 1.9, 1.2),
    ("CONDUCTOR REPARTIDOR", 0.09, 2.5, 1.5), ("AYUDANTE DE ENTREGA", 0.08, 2.8, 1.3), ("MECANICO DE MANTENIMIENTO", 0.05, 1.6, 1.1),
    ("ELECTRICISTA", 0.02, 1.2, 0.9), ("SUPERVISOR DE PRODUCCION", 0.04, 0.9, 0.8), ("ANALISTA DE CALIDAD", 0.04, 0.7, 0.6),
    ("REPRESENTANTE DE VENTAS", 0.08, 0.8, 0.7), ("AUXILIAR ADMINISTRATIVO", 0.07, 0.5, 0.5), ("ANALISTA ADMINISTRATIVO", 0.05, 0.4, 0.4),
    ("COORDINADOR", 0.03, 0.4, 0.4), ("INGENIERO DE PROCESOS", 0.01, 0.4, 0.3),
]
PLANTAS = [("PLANTA BOGOTÁ", 0.28, 1.15), ("PLANTA MEDELLÍN", 0.22, 1.0), ("PLANTA CALI", 0.16, 1.25), ("PLANTA BARRANQUILLA", 0.12, 0.9),
           ("PLANTA BUCARAMANGA", 0.10, 1.05), ("CENTRO DE DISTRIBUCIÓN PEREIRA", 0.07, 0.95), ("OFICINA CENTRAL", 0.05, 0.6)]
AREAS = {"OPERARIO": "PRODUCCIÓN", "MONTACARGAS": "LOGÍSTICA", "BODEGA": "LOGÍSTICA", "CONDUCTOR": "DISTRIBUCIÓN", "AYUDANTE": "DISTRIBUCIÓN",
         "MECANICO": "MANTENIMIENTO", "ELECTRICISTA": "MANTENIMIENTO", "SUPERVISOR": "PRODUCCIÓN", "CALIDAD": "CALIDAD", "VENTAS": "COMERCIAL",
         "ADMINISTRATIVO": "ADMINISTRATIVO", "COORDINADOR": "ADMINISTRATIVO", "INGENIERO": "PRODUCCIÓN"}

DX_EG = [  # (cie, desc, grupo peso, días medios)
    ("J00", "RINOFARINGITIS AGUDA (RESFRIADO COMUN)", 0.16, 2), ("A09", "DIARREA Y GASTROENTERITIS DE PRESUNTO ORIGEN INFECCIOSO", 0.10, 2),
    ("M54.5", "LUMBAGO NO ESPECIFICADO", 0.12, 4), ("M54.2", "CERVICALGIA", 0.04, 3), ("M75.1", "SINDROME DE MANGUITO ROTATORIO", 0.03, 8),
    ("G56.0", "SINDROME DEL TUNEL CARPIANO", 0.03, 10), ("M77.1", "EPICONDILITIS LATERAL", 0.025, 7), ("M65.4", "TENOSINOVITIS DE ESTILOIDES RADIAL (DE QUERVAIN)", 0.015, 7),
    ("F41.1", "TRASTORNO DE ANSIEDAD GENERALIZADA", 0.03, 6), ("F32.1", "EPISODIO DEPRESIVO MODERADO", 0.02, 12), ("F43.2", "TRASTORNOS DE ADAPTACION", 0.015, 8),
    ("R51", "CEFALEA", 0.05, 1), ("G43.9", "MIGRANA NO ESPECIFICADA", 0.03, 2), ("K29.7", "GASTRITIS NO ESPECIFICADA", 0.05, 2), ("J02.9", "FARINGITIS AGUDA", 0.05, 2),
    ("J03.9", "AMIGDALITIS AGUDA", 0.03, 3), ("I10", "HIPERTENSION ESENCIAL", 0.02, 3), ("N39.0", "INFECCION DE VIAS URINARIAS", 0.03, 2), ("L02.9", "ABSCESO CUTANEO", 0.01, 4),
    ("H10.9", "CONJUNTIVITIS", 0.015, 2), ("A90", "FIEBRE DEL DENGUE", 0.015, 6), ("U07.1", "COVID-19 VIRUS IDENTIFICADO", 0.03, 7), ("M17.9", "GONARTROSIS", 0.01, 5),
    ("S93.4", "ESGUINCE Y TORCEDURA DEL TOBILLO", 0.02, 7), ("K35.8", "APENDICITIS AGUDA", 0.005, 15), ("O20.0", "AMENAZA DE ABORTO", 0.005, 10),
]
DX_AT = [("S61.0", "HERIDA DE DEDO(S) DE LA MANO", 0.25, 5), ("S93.4", "ESGUINCE DE TOBILLO", 0.18, 8), ("S60.2", "CONTUSION DE LA MUÑECA Y MANO", 0.15, 3),
         ("S20.2", "CONTUSION DEL TORAX", 0.08, 4), ("T14.1", "HERIDA DE REGION NO ESPECIFICADA", 0.08, 3), ("S52.5", "FRACTURA DE LA EPIFISIS INFERIOR DEL RADIO", 0.05, 35),
         ("M54.5", "LUMBAGO POR ESFUERZO", 0.12, 6), ("T30.0", "QUEMADURA DE REGION NO ESPECIFICADA", 0.04, 6), ("S05.0", "TRAUMATISMO DE LA CONJUNTIVA", 0.05, 2)]
DX_EL = [("G56.0", "SINDROME DEL TUNEL CARPIANO", 0.28), ("M75.1", "SINDROME DE MANGUITO ROTATORIO", 0.22), ("M77.1", "EPICONDILITIS LATERAL", 0.14),
         ("M51.1", "TRASTORNOS DE DISCO LUMBAR Y OTROS, CON RADICULOPATIA", 0.14), ("H83.3", "EFECTOS DEL RUIDO SOBRE EL OIDO INTERNO (HIPOACUSIA NEUROSENSORIAL)", 0.10),
         ("M65.4", "TENOSINOVITIS DE QUERVAIN", 0.05), ("F43.2", "TRASTORNO DE ADAPTACION (RIESGO PSICOSOCIAL)", 0.04), ("J45.0", "ASMA OCUPACIONAL", 0.03)]
MECANISMOS = ["CAIDA DE PERSONAS AL MISMO NIVEL", "GOLPEADO POR OBJETO", "ATRAPAMIENTO", "SOBREESFUERZO", "CAIDA DE OBJETOS", "CONTACTO CON SUSTANCIAS", "PISADAS, CHOQUES O GOLPES"]
PARTES = ["MANOS", "PIES", "TRONCO", "MIEMBROS SUPERIORES", "MIEMBROS INFERIORES", "CABEZA", "OJOS"]


def pick(weighted):
    """Elige una tupla; el peso es siempre el segundo elemento."""
    ws = np.array([w[1] for w in weighted], dtype=float)
    ws = ws / ws.sum()
    return weighted[np.random.choice(len(weighted), p=ws)]


def rand_date(a: date, b: date) -> date:
    return a + timedelta(days=int(np.random.randint(0, max(1, (b - a).days))))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="salida")
    ap.add_argument("--n", type=int, default=2500)
    ap.add_argument("--inicio", default="2018-01-01")
    ap.add_argument("--fin", default="2024-12-31")
    ap.add_argument("--semilla", type=int, default=7)
    a = ap.parse_args()
    np.random.seed(a.semilla)
    random.seed(a.semilla)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    d0, d1 = date.fromisoformat(a.inicio), date.fromisoformat(a.fin)

    # ---------------- Planta de personal
    rows = []
    for i in range(a.n):
        cargo = pick(CARGOS)
        planta = pick([(p[0], p[1]) for p in PLANTAS])
        pl_mult = dict((p[0], p[2]) for p in PLANTAS)[planta[0]]
        sexo = "M" if np.random.rand() < (0.72 if "OPERARIO" in cargo[0] or "CONDUCTOR" in cargo[0] else 0.5) else "F"
        nac = date(1960, 1, 1) + timedelta(days=int(np.random.randint(0, 365 * 42)))
        ingreso = rand_date(date(2005, 1, 1), d1 - timedelta(days=90))
        retirado = np.random.rand() < 0.22
        retiro = rand_date(max(ingreso + timedelta(days=60), d0), d1) if retirado else None
        area = next((v for k, v in AREAS.items() if k in cargo[0]), "PRODUCCIÓN")
        contrato = np.random.choice(["INDEFINIDO", "FIJO", "OBRA O LABOR", "APRENDIZAJE"], p=[0.62, 0.22, 0.13, 0.03])
        rows.append({"Nº Documento": 10_000_000 + i * 37 + np.random.randint(0, 30), "Nombre completo": f"TRABAJADOR {i:05d}", "Cargo": cargo[0], "Área": area,
                     "Planta / Sede": planta[0], "Regional": "ANDINA" if "BOGOT" in planta[0] or "MEDELL" in planta[0] or "BUCARA" in planta[0] or "PEREIRA" in planta[0] else ("PACÍFICO" if "CALI" in planta[0] else "CARIBE"),
                     "Sociedad": "BEBIDAS DEL VALLE S.A." if "CALI" in planta[0] else "INDUSTRIAS ANDINAS S.A.S.", "Sexo": sexo, "Fecha de nacimiento": nac,
                     "Fecha de ingreso": ingreso, "Fecha de retiro": retiro, "Tipo de contrato": contrato, "Estado": "RETIRADO" if retirado else "ACTIVO",
                     "_r_inc": cargo[2] * pl_mult, "_r_el": cargo[3] * pl_mult, "_edad_base": (d1 - nac).days / 365.25})
    planta = pd.DataFrame(rows)

    # ---------------- Latent risk per worker
    lat = np.random.lognormal(0, 0.6, size=len(planta))
    planta["_lat"] = lat
    fin_act = planta["Fecha de retiro"].fillna(pd.Timestamp(d1)).map(lambda x: pd.Timestamp(x).date())
    ini_act = planta["Fecha de ingreso"].map(lambda x: max(pd.Timestamp(x).date(), d0))

    inc_rows, at_rows, pve_rows, el_rows = [], [], [], []
    for idx, w in planta.iterrows():
        a0, a1 = ini_act[idx], fin_act[idx]
        if a1 <= a0:
            continue
        years = (a1 - a0).days / 365.25
        edad_f = 1 + max(0, (w["_edad_base"] - 40)) * 0.02
        base = w["_r_inc"] * w["_lat"] * edad_f
        # incapacidades por enfermedad general (tasa anual ~ base)
        n_inc = np.random.poisson(base * 0.9 * years)
        dme_prone = np.random.rand() < min(0.9, 0.12 * w["_r_el"] * w["_lat"])
        for _ in range(n_inc):
            f = rand_date(a0, a1)
            dx = pick([(x[0], x[2]) for x in DX_EG])
            cie, desc, _, dmed = next(x for x in DX_EG if x[0] == dx[0])
            if dme_prone and np.random.rand() < 0.45:
                cie, desc, _, dmed = random.choice([x for x in DX_EG if x[0].startswith("M") or x[0] == "G56.0"])
            dias = int(max(1, np.random.gamma(1.5, dmed / 1.5)))
            inc_rows.append({"CEDULA": w["Nº Documento"], "CARGO": w["Cargo"], "PLANTA": w["Planta / Sede"], "FECHA INICIO": f, "FECHA FIN": f + timedelta(days=dias - 1),
                             "DIAS": dias, "CODIGO CIE10": cie, "DIAGNOSTICO": desc, "TIPO DE INCAPACIDAD": "ENFERMEDAD GENERAL", "PRORROGA": "SI" if np.random.rand() < 0.12 else "NO"})
        # licencias
        if w["Sexo"] == "F" and np.random.rand() < 0.04 * years:
            f = rand_date(a0, a1)
            inc_rows.append({"CEDULA": w["Nº Documento"], "CARGO": w["Cargo"], "PLANTA": w["Planta / Sede"], "FECHA INICIO": f, "FECHA FIN": f + timedelta(days=125),
                             "DIAS": 126, "CODIGO CIE10": "O80", "DIAGNOSTICO": "LICENCIA DE MATERNIDAD", "TIPO DE INCAPACIDAD": "LICENCIA MATERNIDAD", "PRORROGA": "NO"})
        # accidentes
        n_at = np.random.poisson(0.10 * w["_r_inc"] * years)
        for _ in range(n_at):
            f = rand_date(a0, a1)
            cie, desc, _, dmed = DX_AT[np.random.choice(len(DX_AT), p=np.array([x[2] for x in DX_AT]) / sum(x[2] for x in DX_AT))]
            dias = int(max(0, np.random.gamma(1.4, dmed / 1.4)))
            sev = "MORTAL" if np.random.rand() < 0.002 else ("GRAVE" if dias > 30 else "LEVE")
            at_rows.append({"Documento": w["Nº Documento"], "Cargo": w["Cargo"], "Planta": w["Planta / Sede"], "Fecha del accidente": f, "Mecanismo": random.choice(MECANISMOS),
                            "Parte del cuerpo afectada": random.choice(PARTES), "Tipo de lesión": desc, "Severidad": sev, "Días de incapacidad": dias})
            if dias > 0:
                inc_rows.append({"CEDULA": w["Nº Documento"], "CARGO": w["Cargo"], "PLANTA": w["Planta / Sede"], "FECHA INICIO": f, "FECHA FIN": f + timedelta(days=dias - 1),
                                 "DIAS": dias, "CODIGO CIE10": cie, "DIAGNOSTICO": desc, "TIPO DE INCAPACIDAD": "ACCIDENTE DE TRABAJO", "PRORROGA": "NO"})
        # PVE osteomuscular / auditivo anual (cobertura 70%)
        y = a0.year
        clas_prev = 0
        while y <= a1.year:
            if np.random.rand() < 0.7:
                f = date(y, int(np.random.randint(2, 11)), int(np.random.randint(1, 28)))
                if a0 <= f <= a1:
                    p_sint = min(0.85, 0.10 + 0.18 * w["_r_el"] * w["_lat"] * (1 if not dme_prone else 1.8))
                    r = np.random.rand()
                    clas = 3 if (clas_prev >= 2 and r < 0.25) else (2 if r < p_sint * 0.35 else (1 if r < p_sint else 0))
                    clas = max(clas, clas_prev - 1) if clas_prev >= 2 and np.random.rand() < 0.5 else clas
                    pve_rows.append({"Identificación": w["Nº Documento"], "Cargo": w["Cargo"], "Sede": w["Planta / Sede"], "Fecha evaluación": f, "Programa": "OSTEOMUSCULAR",
                                     "Clasificación": ["SANO", "SINTOMÁTICO", "SOSPECHOSO", "CASO"][clas], "Segmento": random.choice(["COLUMNA LUMBAR", "HOMBRO", "MANO-MUÑECA", "CODO", "CUELLO", "NINGUNO"]) if clas else "NINGUNO"})
                    clas_prev = clas
                if a0 <= f <= a1 and ("OPERARIO" in w["Cargo"] or "MECANICO" in w["Cargo"]) and np.random.rand() < 0.6:
                    aud = np.random.choice(["NORMAL", "SINTOMÁTICO", "SOSPECHOSO", "CASO"], p=[0.78, 0.14, 0.06, 0.02])
                    pve_rows.append({"Identificación": w["Nº Documento"], "Cargo": w["Cargo"], "Sede": w["Planta / Sede"], "Fecha evaluación": f + timedelta(days=3), "Programa": "CONSERVACIÓN AUDITIVA",
                                     "Clasificación": aud, "Segmento": "OÍDO"})
            y += 1
        # enfermedad laboral calificada (hazard depende de r_el, latente, dme_prone, edad)
        haz = 0.004 * w["_r_el"] * w["_lat"] * (2.2 if dme_prone else 1) * edad_f * (1 + 0.15 * clas_prev)
        if np.random.rand() < 1 - np.exp(-haz * years):
            f = rand_date(a0 + timedelta(days=int(0.3 * (a1 - a0).days)), a1)
            dx = DX_EL[np.random.choice(len(DX_EL), p=np.array([x[2] for x in DX_EL]) / sum(x[2] for x in DX_EL))]
            el_rows.append({"No. Identificación": w["Nº Documento"], "Cargo": w["Cargo"], "Planta": w["Planta / Sede"], "Fecha en firme": f, "Código CIE-10": dx[0], "Diagnóstico": dx[1],
                            "Origen calificado": "ENFERMEDAD LABORAL", "Entidad calificadora": np.random.choice(["EPS", "ARL", "JUNTA REGIONAL"], p=[0.5, 0.35, 0.15]), "% PCL": round(float(np.random.uniform(0, 25)), 2) if np.random.rand() < 0.3 else None})
            # incapacidades asociadas origen EL después de la calificación
            for _ in range(np.random.poisson(1.5)):
                ff = rand_date(f, a1) if a1 > f else f
                dias = int(max(3, np.random.gamma(2, 6)))
                inc_rows.append({"CEDULA": w["Nº Documento"], "CARGO": w["Cargo"], "PLANTA": w["Planta / Sede"], "FECHA INICIO": ff, "FECHA FIN": ff + timedelta(days=dias - 1),
                                 "DIAS": dias, "CODIGO CIE10": dx[0], "DIAGNOSTICO": dx[1], "TIPO DE INCAPACIDAD": "ENFERMEDAD LABORAL", "PRORROGA": "SI" if np.random.rand() < 0.3 else "NO"})

    inc = pd.DataFrame(inc_rows).sort_values("FECHA INICIO")
    at = pd.DataFrame(at_rows).sort_values("Fecha del accidente")
    pve = pd.DataFrame(pve_rows).sort_values("Fecha evaluación")
    el = pd.DataFrame(el_rows).sort_values("Fecha en firme")
    planta_out = planta.drop(columns=[c for c in planta.columns if c.startswith("_")])

    # Escritura: la base de incapacidades lleva 2 filas de título antes del encabezado (caso real frecuente)
    with pd.ExcelWriter(out / "PLANTA_PERSONAL.xlsx") as xw:
        planta_out.to_excel(xw, sheet_name="Planta", index=False)
    with pd.ExcelWriter(out / "INCAPACIDADES_AUSENTISMO.xlsx") as xw:
        pd.DataFrame([["CONSOLIDADO DE INCAPACIDADES 2018-2024"], ["Fuente: nómina / EPS / ARL"]]).to_excel(xw, sheet_name="Hoja1", index=False, header=False)
        inc.to_excel(xw, sheet_name="Hoja1", index=False, startrow=2)
    with pd.ExcelWriter(out / "PVE_CASOS_SALUD.xlsx") as xw:
        pve.to_excel(xw, sheet_name="PVE", index=False)
    with pd.ExcelWriter(out / "ACCIDENTES_TRABAJO.xlsx") as xw:
        at.to_excel(xw, sheet_name="AT", index=False)
    with pd.ExcelWriter(out / "ENFERMEDAD_LABORAL.xlsx") as xw:
        el.to_excel(xw, sheet_name="EL", index=False)
    print(f"Planta {len(planta_out)} · Incapacidades {len(inc)} · PVE {len(pve)} · AT {len(at)} · EL {len(el)} → {out.resolve()}")


if __name__ == "__main__":
    main()
