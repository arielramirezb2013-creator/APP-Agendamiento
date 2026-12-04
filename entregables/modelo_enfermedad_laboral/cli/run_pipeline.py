# -*- coding: utf-8 -*-
"""
Ejecuta el modelo desde la línea de comandos (CPython), con las mismas salidas de la app:
  * Excel por horizonte (12, 36, 60 meses) + resultados.json
  * Gráficas PNG (ROC, PR, calibración, deciles, importancias, riesgo por cargo/planta, patologías)

Uso:
    python run_pipeline.py --in carpeta_con_excel --out salida [--fecha-corte 2024-12-31] [--rapido]
    python run_pipeline.py --in datos --out salida --rol PLANTA_PERSONAL.xlsx=planta --rol INC.xlsx=incapacidades
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
import modelo_el as M  # noqa: E402


def write_excel(sheets: dict, path: Path):
    import pandas as pd
    with pd.ExcelWriter(path, engine="openpyxl") as xw:
        for name, rows in sheets.items():
            df = pd.DataFrame(rows) if rows else pd.DataFrame([{"info": "sin datos"}])
            df.to_excel(xw, sheet_name=name[:31], index=False)
            ws = xw.sheets[name[:31]]
            for col_cells in ws.columns:
                width = min(60, max(10, max(len(str(c.value)) if c.value is not None else 0 for c in col_cells) + 2))
                ws.column_dimensions[col_cells[0].column_letter].width = width


def make_figures(results: dict, out: Path):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception as e:  # pragma: no cover
        print("matplotlib no disponible, se omiten figuras:", e)
        return
    fig_dir = out / "figuras"
    fig_dir.mkdir(exist_ok=True)
    for h, H in results["horizontes"].items():
        for key, lab in [("el", "Enfermedad laboral"), ("aus", "Ausentismo alto")]:
            m = H["modelos"].get(key) or {}
            met = m.get("metricas") or {}
            if not met.get("roc_curve"):
                continue
            fig, ax = plt.subplots(1, 3, figsize=(15, 4.2))
            r = met["roc_curve"]
            ax[0].plot([p[0] for p in r], [p[1] for p in r], color="#1f5fbf")
            ax[0].plot([0, 1], [0, 1], "--", color="#999")
            ax[0].set_title(f"ROC {lab} {h}m · AUC={met['roc_auc']:.3f}")
            ax[0].set_xlabel("Tasa falsos positivos"); ax[0].set_ylabel("Sensibilidad")
            pr = met["pr_curve"]
            ax[1].plot([p[0] for p in pr], [p[1] for p in pr], color="#c0392b")
            ax[1].axhline(met["prevalencia_test"], ls="--", color="#999")
            ax[1].set_title(f"Precisión-Recall · AP={met['pr_auc']:.3f}")
            ax[1].set_xlabel("Recall"); ax[1].set_ylabel("Precisión")
            dec = met["deciles"]
            ax[2].bar([d["decil"] for d in dec], [d["tasa_observada"] * 100 for d in dec], color="#2e8b57")
            ax[2].axhline(met["prevalencia_test"] * 100, ls="--", color="#999")
            ax[2].set_title("Tasa observada por decil de riesgo (test)")
            ax[2].set_xlabel("Decil (10 = mayor riesgo)"); ax[2].set_ylabel("% con evento")
            fig.tight_layout(); fig.savefig(fig_dir / f"evaluacion_{key}_{h}m.png", dpi=130); plt.close(fig)
            if met.get("calibracion"):
                fig, ax = plt.subplots(figsize=(4.5, 4.2))
                c = met["calibracion"]
                ax.plot([p[0] for p in c], [p[1] for p in c], "o-", color="#1f5fbf")
                ax.plot([0, max(0.01, max(p[0] for p in c))], [0, max(0.01, max(p[0] for p in c))], "--", color="#999")
                ax.set_xlabel("Probabilidad predicha"); ax.set_ylabel("Frecuencia observada"); ax.set_title(f"Calibración {lab} {h}m")
                fig.tight_layout(); fig.savefig(fig_dir / f"calibracion_{key}_{h}m.png", dpi=130); plt.close(fig)
            imp = (m.get("importancias") or {}).get("por_variable") or []
            if imp:
                top = imp[:15][::-1]
                fig, ax = plt.subplots(figsize=(7, 5))
                ax.barh([i["variable"] for i in top], [i["importancia"] for i in top], color="#8e44ad")
                ax.set_title(f"Importancia de variables · {lab} {h}m"); fig.tight_layout()
                fig.savefig(fig_dir / f"importancias_{key}_{h}m.png", dpi=130); plt.close(fig)
        T = H.get("tablas", {})
        for k, title in [("el_por_cargo", "Casos esperados de EL por cargo"), ("el_por_planta", "Casos esperados de EL por planta"),
                         ("aus_por_cargo", "Trabajadores esperados con ausentismo alto por cargo"), ("aus_por_planta", "Ausentismo alto esperado por planta")]:
            rows = T.get(k)
            if rows:
                seg = "cargo" if "cargo" in k else "planta"
                top = rows[:15][::-1]
                fig, ax = plt.subplots(figsize=(8, 5.5))
                ax.barh([str(r[seg])[:40] for r in top], [r["casos_esperados"] for r in top], color="#e67e22" if "el_" in k else "#16a085")
                ax.set_title(f"{title} · {h} meses"); fig.tight_layout()
                fig.savefig(fig_dir / f"{k}_{h}m.png", dpi=130); plt.close(fig)
        if T.get("patologias"):
            rows = T["patologias"][::-1]
            fig, ax = plt.subplots(figsize=(8, 5))
            ax.barh([r["grupo_patologico"] for r in rows], [r["trabajadores_esperados_con_incapacidad"] for r in rows], color="#2980b9")
            ax.set_title(f"Trabajadores esperados con incapacidad por patología · {h} meses"); fig.tight_layout()
            fig.savefig(fig_dir / f"patologias_{h}m.png", dpi=130); plt.close(fig)
        if T.get("el_patologias_global"):
            rows = T["el_patologias_global"]
            fig, ax = plt.subplots(figsize=(7, 5))
            ax.pie([r["casos_el_esperados"] for r in rows], labels=[r["grupo_patologico"][:28] for r in rows], autopct="%1.0f%%")
            ax.set_title(f"Mezcla esperada de patologías de EL · {h} meses"); fig.tight_layout()
            fig.savefig(fig_dir / f"el_patologias_{h}m.png", dpi=130); plt.close(fig)
    print("Figuras en", fig_dir)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", required=True, help="Carpeta con Excel/CSV")
    ap.add_argument("--out", default="salida")
    ap.add_argument("--fecha-corte", default=None)
    ap.add_argument("--umbral-ausentismo", default="P80")
    ap.add_argument("--rapido", action="store_true")
    ap.add_argument("--rol", action="append", default=[], help="archivo=rol para forzar el rol de una tabla")
    ap.add_argument("--sin-figuras", action="store_true")
    a = ap.parse_args()
    inp, out = Path(a.inp), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    files = sorted([p for p in inp.iterdir() if p.suffix.lower() in (".xlsx", ".xls", ".csv")])
    tables = {p.name: M.read_any(p) for p in files}
    insp = M.inspect_tables(tables, {k: k for k in tables})
    roles = {t["key"]: t["rol_sugerido"] for t in insp["tablas"]}
    for r in a.rol:
        k, v = r.split("=", 1)
        roles[k] = v
    print("Roles detectados:")
    for t in insp["tablas"]:
        print(f"  - {t['key']}: {roles[t['key']]}  (filas={t['filas']})  mapeo={t['mapeos_por_rol'][roles[t['key']]]}")
    mappings = {t["key"]: t["mapeos_por_rol"][roles[t["key"]]] for t in insp["tablas"]}
    cfg = {"fecha_corte": a.fecha_corte, "umbral_ausentismo": a.umbral_ausentismo, "modo_rapido": a.rapido}

    def prog(p, m):
        print(f"[{p:3d}%] {m}")
    res = M.run_pipeline(tables, roles, mappings, cfg, progress=prog)
    (out / "resultados.json").write_text(M.results_to_json(res), encoding="utf-8")
    for h in res["horizontes"]:
        sheets = M.excel_tables_for_horizon(res, int(h))
        write_excel(sheets, out / f"modelo_enfermedad_laboral_{h}m.xlsx")
        print(f"Excel {h}m → {out / f'modelo_enfermedad_laboral_{h}m.xlsx'}")
    if not a.sin_figuras:
        make_figures(res, out)
    print("\n".join(res["log"]))
    for h, H in res["horizontes"].items():
        for k in ("el", "aus"):
            m = H["modelos"].get(k, {})
            met = m.get("metricas") or {}
            print(f"{h}m {k}: estado={m.get('estado')} modo={m.get('modo')} AUC={met.get('roc_auc')} PR-AUC={met.get('pr_auc')} prev={met.get('prevalencia_test')} lift10={met.get('lift_top10')}")


if __name__ == "__main__":
    main()
