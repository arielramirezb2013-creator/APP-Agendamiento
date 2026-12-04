# Modelo predictivo de enfermedad laboral y ausentismo (12 · 36 · 60 meses)

Aplicación HTML de un solo archivo que ejecuta Python (pandas + scikit-learn vía Pyodide) **dentro del navegador**
para entrenar y aplicar un modelo predictivo de enfermedad laboral a partir de las bases de información de la empresa.
Los archivos nunca salen del equipo del usuario. El mismo núcleo Python corre también por línea de comandos (CPython).

Punto de partida: el estudio Postobón (`Estudio_Postobon.ipynb`), cuya lógica —variables en ventanas de 12/24/36 meses
anteriores a una fecha de corte, etiquetas de enfermedad laboral “en firme” a 12/36/60 meses y Random Forest balanceado—
se generalizó para funcionar con cualquier empresa y con cualquier estructura de columnas.

```
modelo_enfermedad_laboral/
├── app/
│   ├── app_modelo_enfermedad_laboral.html   ← LA APP (archivo único, abrir en Chrome/Edge/Firefox)
│   ├── template_app.html                    ← plantilla HTML/JS
│   ├── build_app.py                         ← incrusta core/modelo_el.py en la plantilla
│   └── preparar_pyodide_artefacto.py        ← carpeta pyodide/ para publicar la app como artefacto de claude.ai
├── core/modelo_el.py                        ← motor: detección de columnas, cohortes, features, modelos, tablas
├── cli/run_pipeline.py                      ← misma lógica por consola: Excel + PNG + JSON
├── datos_sinteticos/
│   ├── generar_datos_sinteticos.py          ← genera 5 Excel sintéticos con encabezados heterogéneos
│   └── ejemplo/                             ← 5 Excel listos para probar la app (600 trabajadores, 2019–2025)
├── servidor/                                ← OPCIONAL: FastAPI + SQLite · corridas compartidas por empresa + IA
├── despliegue/                              ← workflows de GitHub Pages/CI, render.yaml, .gitignore del paquete
├── docs/DESPLIEGUE.md                       ← guía: GitHub, nube, su equipo, Claude, servidor, seguridad
├── empaquetar.py                            ← arma el ZIP listo para subir a GitHub
└── README.md
```

## 0. Novedades de la versión 1.1 · empresas, historial y despliegue

- **Nombre de la empresa** en la configuración. Cada entrenamiento se guarda como una **corrida** de esa empresa.
- Pestaña **Empresas e historial**: filtra por empresa, reabre una corrida (resultados y Excel sin reentrenar), muestra su
  resumen, exporta/importa JSON, elimina, y grafica la evolución de casos esperados entre corridas de la misma empresa.
- Guardado en tres niveles acumulables: **navegador** (IndexedDB, siempre), **nube de Claude** (cuando la app se abre como
  artefacto en claude.ai; guarda el resumen compacto) y **servidor propio** (opcional, corridas completas para todo el equipo).
- **Interpretación con Claude** también fuera de claude.ai a través del servidor propio (`POST /api/interpretar`, clave solo
  en el servidor); la interpretación se guarda con la corrida.
- Paquete desplegable: `python empaquetar.py` genera el ZIP; `docs/DESPLIEGUE.md` explica GitHub Pages, Render/Railway/Azure,
  Docker, Claude Code y la protección de datos.
- Dentro de claude.ai (artefacto) Python corre con una copia de Pyodide publicada junto a la app (`app/preparar_pyodide_artefacto.py`),
  porque la política de seguridad del artefacto no permite usar el CDN; fuera de claude.ai se usa el CDN. Si la red bloquea el CDN,
  la app lo informa en pantalla.

## 1. Uso de la app

1. Abra `app/app_modelo_enfermedad_laboral.html` (la primera vez descarga Pyodide y las librerías desde CDN: 1–2 min).
2. **Cargar bases**: arrastre de 1 a 5 archivos Excel/CSV. La app toma la hoja con más filas, detecta la fila de encabezado,
   el **rol** de cada base (planta, incapacidades, PVE, accidentes, enfermedad laboral) y el **significado de cada columna**
   por sinónimos y por contenido (fechas, cédulas, códigos CIE-10). Puede corregir hoja, rol y mapeo. Campos requeridos:
   identificación en todas; fecha de inicio en incapacidades; fecha y clasificación en PVE; fecha en AT y EL.
3. **Configurar y entrenar**: horizontes, fecha de corte, umbral de ausentismo alto (percentil o días), fuentes de la etiqueta de EL,
   modo rápido. El progreso y la bitácora se muestran en vivo.
4. **Entrenamiento**: ROC, precisión-recall, calibración, tasa por decil, histograma e importancias por horizonte y objetivo
   (enfermedad laboral / ausentismo), más la tabla de modelos por patología.
5. **Resultados**: casos esperados por cargo, planta/sede, área y regional; patologías esperadas de EL; patologías que generarán
   incapacidad; cargo × patología; plan por deciles; lista de trabajadores de mayor riesgo.
6. **Descargas e interpretación**: un Excel por horizonte (28 hojas), ZIP con todas las gráficas en PNG, `resultados.json` y
   el botón **Interpretar resultados con Claude**, que al abrir la app dentro de Claude genera una lectura ejecutiva;
   fuera de Claude copia el resumen para pegarlo en una conversación.

“Usar datos de demostración” genera en el navegador un conjunto sintético pequeño para probar el flujo completo.

### Uso por consola (datos grandes o automatización)

```bash
pip install pandas scikit-learn openpyxl matplotlib
python datos_sinteticos/generar_datos_sinteticos.py --out datos --n 2500
python cli/run_pipeline.py --in datos --out salida            # Excel 12/36/60 + figuras PNG + resultados.json
python cli/run_pipeline.py --in misdatos --out salida --rol "Nomina.xlsx=planta" --fecha-corte 2024-12-31
```

Tras modificar `core/modelo_el.py`, regenerar la app con `python app/build_app.py`.

## 2. Metodología

**Fecha de corte (t0) y cohortes.** Para cada horizonte *h* se generan fechas de corte históricas (hasta 6, cada 12 meses) tales
que el intervalo (t0, t0+h] esté completamente observado y haya al menos 12 meses de historia antes de t0. La población de cada
cohorte son los trabajadores activos en t0 (ingreso ≤ t0, retiro > t0 o sin retiro; sin planta: quienes ya tenían algún evento).
Las cohortes se apilan (una fila por trabajador y fecha de corte). La predicción final se calcula con t0 = última fecha observada
(o la elegida) sobre la población activa.

**Variables (solo información ≤ t0).**
- Demografía y vínculo: edad, sexo, antigüedad, tipo de contrato, turno, cargo, área, planta, regional, sociedad.
- Incapacidades: número y días en 12/24/36 m, máxima duración, prórrogas, diagnósticos distintos, eventos por origen (EG/AT/EL),
  días por grupo patológico (DME, mental, respiratorio, lesiones, …), incapacidades largas (≥ 30 días), meses desde la última.
  Se excluyen licencias (maternidad, paternidad, luto, permisos).
- PVE: evaluaciones en 36 m, clasificación máxima y última (sano 0 → sintomático 1 → sospechoso 2 → caso 3), número de
  evaluaciones sintomáticas y de casos, meses desde la última, clasificación máxima por programa (osteomuscular, auditivo, …).
- Accidentes: número en 12/24/36 m, días perdidos, accidentes graves/mortales, meses desde el último.
- Contexto ocupacional: tasas históricas (≤ t0) del cargo, planta y área: días de incapacidad por trabajador, EL por trabajador,
  AT por trabajador. Capturan la exposición del grupo sin filtrar información futura.

**Etiquetas (t0, t0+h].**
- *Enfermedad laboral*: primera fecha de EL del trabajador (base de EL calificada ∪ incapacidades de origen laboral ∪, opcional,
  “casos” del PVE). Diseño de incidencia: quienes ya tenían EL antes de t0 se excluyen del entrenamiento de EL.
- *Ausentismo alto*: días de incapacidad en el horizonte ≥ umbral (percentil 80 por defecto, o días fijos).
- *Patologías*: incapacidad de cada grupo CIE-10 en el horizonte (hasta 8 grupos con ≥ 30 positivos).

**Modelos.** Random Forest (300 árboles; 100 en modo rápido; `class_weight=balanced_subsample`, hojas ≥ 5) para EL y ausentismo;
Gradient Boosting por histogramas para patologías. Codificación one-hot de categorías con frecuencia ≥ 5. División 75/25 **por
trabajador** (GroupShuffleSplit) para que la misma persona no esté en ambos lados. Las probabilidades se **calibran** sobre el
conjunto de prueba (isotónica mezclada con Platt, o Platt si hay pocos positivos) para que la suma de probabilidades sea un
número de casos esperados interpretable. El modelo final se reentrena con todas las cohortes.

**Métricas** (en prueba): ROC-AUC, PR-AUC (compárese con la prevalencia), Brier, lift y recall del decil 10, tasa observada por decil.

**Horizontes no observables.** Si los datos no cubren *h* meses completos (p. ej. 60 m con 4 años de historia), la probabilidad
se extrapola desde el horizonte observable más largo con riesgo constante: p_h = 1 − (1 − p_obs)^(h/h_obs). El Excel y la app
marcan ese horizonte como “extrapolado”.

**Agregación.** Por cargo/planta/área/regional: n, probabilidad media, casos esperados (Σ p), riesgo relativo (vs. media global),
trabajadores en decil 10 e históricos (días y eventos 36 m, AT, EL). Patologías de EL por cargo/planta: mezcla histórica de
diagnósticos de EL con suavizado bayesiano hacia la distribución global, multiplicada por los casos esperados.

## 3. Marco conceptual (Colombia)

| Concepto | Definición operativa usada por el modelo | Referencia |
|---|---|---|
| **Enfermedad laboral (EL)** | Contraída por exposición a factores de riesgo inherentes a la actividad laboral o del medio en que el trabajador se ha visto obligado a trabajar. Se toma la fecha de calificación/en firme. | Ley 1562 de 2012 art. 4; tabla: Decreto 1477 de 2014 (mod. Decreto 676 de 2020). Enfermedades fuera de la tabla se reconocen si se demuestra causalidad. |
| **Accidente de trabajo (AT)** | Suceso repentino por causa o con ocasión del trabajo que produce lesión, perturbación funcional, invalidez o muerte. Variable predictora (frecuencia, severidad, días). | Ley 1562 de 2012 art. 3. |
| **Incapacidad temporal** | Reconocimiento médico de que el trabajador no puede laborar por un tiempo; origen común (EPS) o laboral (ARL). Unidad del ausentismo por causa médica. | Ley 100 de 1993; Decreto 1072 de 2015. |
| **Ausentismo** | Días de incapacidad por trabajador en la ventana; “alto” = ≥ umbral. Se excluyen licencias y permisos. | Indicadores de ausentismo por causa médica, Resolución 0312 de 2019 (estándares mínimos del SG-SST). |
| **PVE** | Programa de Vigilancia Epidemiológica: seguimiento sistemático de la salud de los expuestos a un peligro (biomecánico, ruido, químico, psicosocial). Clasificación sano → sintomático → sospechoso → caso. | Decreto 1072 de 2015 (art. 2.2.4.6.12 y ss.); Resolución 0312 de 2019. |
| **Caso / sintomático** | Sintomático: reporta síntomas sin diagnóstico. Sospechoso: hallazgos clínicos compatibles o restricción. Caso: diagnóstico confirmado (puede derivar en calificación de origen). | Guías de PVE osteomuscular (GATISO DME, Ministerio de la Protección Social). |
| **Planta de personal** | Listado de trabajadores con cargo, área, planta/sede, demografía, fechas de ingreso y retiro. Define la población expuesta y la antigüedad. | — |
| **Patología (grupo CIE-10)** | Agrupación de diagnósticos por capítulo CIE-10 con énfasis SST: DME (M00–M99 y G56–G57), salud mental (F), auditivo (H60–H95), respiratorio (J), lesiones (S–T), etc. | CIE-10 (OMS). Fasecolda: desde 2020 más del 80 % de las EL calificadas en Colombia son osteomusculares (túnel carpiano, manguito rotador, epicondilitis). |

Fuentes consultadas: [Decreto 1477 de 2014](https://www.funcionpublica.gov.co/eva/gestornormativo/norma.php?i=58849) ·
[Generalidades enfermedad laboral, MinSalud](https://www.minsalud.gov.co/sites/rid/Lists/BibliotecaDigital/RIDE/VP/DOA/RL/generalidades-enfermedad-laboral.pdf) ·
[Resolución 0312 de 2019](https://normograma.mintic.gov.co/mintic/docs/pdf/resolucion_mtra_0312_2019.pdf) ·
[Boletín Fasecolda / CCS sobre siniestralidad](https://ccs.org.co/observatorio/assets/boletin_fasecolda/67f54ebbcab3f.pdf).

## 4. Salidas

Por horizonte (`modelo_enfermedad_laboral_{12,36,60}m.xlsx`): Resumen · Metricas · Deciles_EL · Deciles_Ausentismo · EL_por_cargo ·
EL_por_planta · EL_por_area · EL_por_regional · EL_patologias · EL_patologia_x_cargo · EL_patologia_x_planta · Ausentismo_por_cargo ·
Ausentismo_por_planta · Ausentismo_por_area · Ausentismo_por_regional · Patologias_incapacidad · Cargo_x_Patologia · Planta_x_Patologia ·
Patologias_historico_36m · Top_diagnosticos_36m · Plan_intervencion · Importancias_EL · Importancias_Ausentismo · Predicciones_trabajadores ·
Cohortes · Mapeo_columnas · Log · Glosario.

Gráficas (PNG): ROC, precisión-recall, deciles, calibración, histograma, importancias (por objetivo y horizonte); casos esperados
por cargo y planta (EL y ausentismo), patologías de EL, patologías de incapacidad.

## 5. Limitaciones y recomendaciones

- La enfermedad laboral calificada es un evento raro; con pocas decenas de casos el AUC será moderado y el intervalo de confianza
  amplio. Más años de historia y la inclusión de las incapacidades de origen laboral mejoran la señal.
- Sin planta de personal la población se infiere de quienes tienen eventos (sesgo hacia enfermos): suba siempre la planta.
- Las probabilidades extrapoladas a 60 m asumen riesgo constante; úselas para priorizar, no para presupuestar.
- El modelo aprende patrones históricos: un cambio de proceso o de controles cambia el riesgo real. Reentrene cada 6–12 meses.
- Los datos de salud son sensibles (Ley 1581 de 2012): la app no envía datos a ningún servidor; proteja los Excel generados.
