# Guía de despliegue y conexión (GitHub · nube · su equipo · Claude)

Esta guía explica cómo montar el paquete en GitHub, dejar la app **siempre disponible en la nube**, conectarla con
**su equipo** (navegador, consola) y con **la IA (Claude)**, y cómo **guardar los resultados por empresa**.

La app no necesita IA ni servidor para funcionar: el modelo se entrena y se aplica **dentro del navegador** (Python vía
Pyodide). La IA se usa únicamente para la lectura ejecutiva de resultados, y es opcional.

## 0. Qué contiene el paquete

```
modelo-enfermedad-laboral/
├── index.html                       ← la app lista para abrir (copia de app/app_modelo_enfermedad_laboral.html)
├── app/                             ← plantilla (template_app.html), constructor (build_app.py) y app construida
├── core/modelo_el.py                ← motor Python (detección de columnas, cohortes, modelos, tablas)
├── cli/run_pipeline.py              ← el mismo motor por consola (Excel + PNG + JSON) para bases grandes
├── datos_sinteticos/                ← generador de datos de prueba y carpeta ejemplo/ con 5 Excel listos
├── servidor/                        ← servidor opcional (FastAPI + SQLite): corridas compartidas + IA fuera de claude.ai
├── docs/DESPLIEGUE.md               ← esta guía
├── .github/workflows/pages.yml      ← publica la app en GitHub Pages en cada push
├── .github/workflows/verificar.yml  ← prueba automática del motor en cada push
├── render.yaml                      ← plantilla para desplegar el servidor en Render con un clic
└── README.md                        ← metodología, marco conceptual, salidas y limitaciones
```

## 1. Dónde se guardan los resultados de cada empresa

Al terminar un entrenamiento la app guarda la **corrida** (configuración, métricas, tablas, predicciones e interpretación)
con el **nombre de la empresa** escrito en la pestaña *2 · Configurar y entrenar*. La pestaña **Empresas e historial**
permite filtrar por empresa, reabrir una corrida (y descargar sus Excel sin reentrenar), ver su resumen, exportarla a JSON,
importar un JSON y eliminarla. Hay tres niveles de guardado, acumulables:

| Nivel | Dónde | Qué guarda | Cuándo funciona |
|---|---|---|---|
| **Navegador** (siempre) | IndexedDB del equipo y navegador donde se entrenó | Corrida completa (predicciones individuales incluidas) | Siempre, también sin internet una vez cargada la app |
| **Nube de Claude** | Base de datos del artefacto en claude.ai | Resumen compacto (métricas, cargos/plantas/patologías, KPIs, interpretación) | Cuando la app se abre como artefacto dentro de claude.ai |
| **Servidor propio** (opcional) | SQLite del servidor `servidor/` | Corrida completa, compartida con todo el equipo | Cuando se despliega el servidor y se configura su URL en la app |

Para llevar una corrida de un equipo a otro sin servidor: *Empresas e historial → JSON* (exportar) y, en el otro equipo,
*Importar corrida (JSON)*.

## 2. Montar el repositorio en GitHub

1. Entre a <https://github.com/new>, cree un repositorio (por ejemplo `modelo-enfermedad-laboral`), privado o público.
2. Descomprima el ZIP y suba su contenido a la raíz del repositorio. Con Git en su equipo:

   ```bash
   cd modelo-enfermedad-laboral
   git init -b main
   git add .
   git commit -m "Modelo predictivo de enfermedad laboral v1.1"
   git remote add origin https://github.com/SU_USUARIO/modelo-enfermedad-laboral.git
   git push -u origin main
   ```

   Sin Git: en la página del repositorio use *Add file → Upload files* y arrastre todas las carpetas (incluida `.github`).
3. Nunca suba bases reales de trabajadores al repositorio: el repositorio es para el código. Los datos se cargan en la app.

## 3. La app siempre en la nube (GitHub Pages, sin servidor)

GitHub Pages sirve la app como sitio estático gratuito. El workflow `pages.yml` construye el HTML (incrusta el núcleo Python)
y lo publica en cada push a `main`.

1. En el repositorio: **Settings → Pages → Build and deployment → Source: GitHub Actions**.
2. Pestaña **Actions**: verifique que el workflow *Publicar app en GitHub Pages* terminó en verde (la primera vez puede
   lanzarlo con *Run workflow*).
3. La app queda en `https://SU_USUARIO.github.io/modelo-enfermedad-laboral/` (la URL aparece en Settings → Pages).
4. Si en lugar de un repositorio nuevo usa un repositorio existente (por ejemplo `APP-Agendamiento`, donde el paquete vive en
   `entregables/modelo_enfermedad_laboral/`), copie `despliegue/github/workflows/pages.yml` y `verificar.yml` a la carpeta
   `.github/workflows/` de la raíz: los workflows detectan ambas ubicaciones.
5. Cada persona que abra esa URL entrena en su propio navegador; los datos nunca viajan a GitHub. Los resultados quedan en
   su navegador (nivel 1) y, si configuró el servidor, en el servidor (nivel 3).

Repositorio privado: GitHub Pages en repos privados requiere plan Pro/Team; alternativa gratuita: dejar el repo público
(solo contiene código) o servir `index.html` desde cualquier hosting estático (Netlify, Vercel, Azure Static Web Apps,
OneDrive/SharePoint como archivo, o la red interna de la empresa).

## 4. Conexión con Claude (la IA)

Hay tres vías, de la más simple a la más completa:

**a) Artefacto en claude.ai (recomendado para la lectura ejecutiva).** La app ya está publicada como artefacto privado del
propietario en claude.ai (enlace entregado en la conversación). Abierta allí, el botón *Interpretar resultados con Claude*
genera la lectura ejecutiva sin configurar nada (la primera vez claude.ai pide autorizar “Allow use of Claude”), y el
resumen de cada corrida se guarda en la nube de Claude (nivel 2), visible para quienes tengan acceso al artefacto.

Detalle técnico importante: dentro de claude.ai la política de seguridad del artefacto no permite descargar Pyodide ni los
paquetes de Python desde el CDN, y el servicio de artefactos solo sirve archivos con ciertas extensiones. Por eso el
artefacto lleva publicada, junto a `index.html`, una carpeta `pyodide/` (≈49 MB: intérprete, biblioteca estándar, pandas,
scikit-learn y dependencias, con los binarios renombrados a `.wasm`). La app la detecta sola y la usa; fuera de claude.ai
(GitHub Pages, su equipo) sigue usando el CDN. Esa carpeta se genera con:

```bash
python app/preparar_pyodide_artefacto.py --descargar --destino /tmp/artefacto/pyodide
cp app/app_modelo_enfermedad_laboral.html /tmp/artefacto/index.html
```

Para actualizar el artefacto tras cambiar el código, pida en una conversación con Claude (Claude Code o claude.ai con el
repositorio conectado): “reconstruye `app/build_app.py` y vuelve a publicar el artefacto con el nuevo
`app_modelo_enfermedad_laboral.html` como `index.html`” (la carpeta `pyodide/` ya publicada se conserva; solo hay que
volver a enviarla si cambia la versión de Pyodide).

**b) Copiar resumen para Claude.** Fuera de claude.ai, el botón *Copiar resumen para Claude* copia al portapapeles el
resumen JSON con las instrucciones de interpretación; péguelo en cualquier conversación con Claude.

**c) Servidor propio con clave de la API de Claude (automático fuera de claude.ai).** Si despliega `servidor/` con la
variable `ANTHROPIC_API_KEY`, la app pide la interpretación al servidor (`POST /api/interpretar`) y la guarda con la
corrida. La clave vive solo en el servidor. Obtenga la clave en <https://platform.claude.com> (Console) → API keys;
el modelo por defecto es `claude-opus-5-5` (variable `CLAUDE_MODEL`). Cada interpretación cuesta unos centavos de dólar
(entrada ~15–40 k tokens, salida ~3–6 k tokens).

**Claude Code en su equipo.** Instale Claude Code y ábralo en la carpeta del repositorio (`claude`). Con eso Claude puede
leer el código, mejorar el modelo, generar nuevas variables, analizar un `resultados.json` o `corrida_*.json` exportado,
reconstruir la app y hacer commits. En <https://claude.ai/code> también puede conectar el repositorio de GitHub y trabajar
desde la nube.

## 5. Servidor propio (opcional): resultados compartidos por empresa + IA

El servidor es una API pequeña (FastAPI + SQLite) que además sirve la app. Úselo cuando varias personas deban ver las
mismas corridas o cuando quiera la interpretación con IA fuera de claude.ai.

### 5.1 Variables de entorno

| Variable | Obligatoria | Descripción |
|---|---|---|
| `DATA_DIR` | no | Carpeta de la base SQLite (por defecto `./datos`). En la nube monte aquí un **disco persistente**. |
| `API_TOKEN` | recomendada | Token que la app envía en `Authorization: Bearer …`. Sin él cualquiera con la URL puede leer las corridas. |
| `CORS_ORIGINS` | recomendada | Orígenes permitidos separados por coma, p. ej. `https://SU_USUARIO.github.io`. `*` = cualquiera. |
| `ANTHROPIC_API_KEY` | solo para IA | Clave de la API de Claude. Si falta, `/api/interpretar` responde 503 y la app lo informa. |
| `CLAUDE_MODEL` | no | Modelo (por defecto `claude-opus-5-5`). |
| `MAX_BODY_MB` | no | Tamaño máximo de una corrida (por defecto 80 MB). |

### 5.2 Probar en su equipo

```bash
cd modelo-enfermedad-laboral
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r servidor/requirements.txt
python app/build_app.py
API_TOKEN=mi-token uvicorn main:app --app-dir servidor --host 0.0.0.0 --port 8000
```

Abra <http://localhost:8000> (la app), <http://localhost:8000/api/docs> (documentación interactiva de la API). En la app,
pestaña *Empresas e historial → Servidor propio*: URL `http://localhost:8000`, token `mi-token`, *Probar conexión*.

Con Docker: copie `servidor/.env.example` a `servidor/.env`, edítelo y ejecute
`docker compose -f servidor/docker-compose.yml up -d --build`.

### 5.3 Desplegar en la nube

- **Render** (más simple): New → Blueprint → seleccione el repositorio; `render.yaml` crea el servicio Docker con disco
  persistente en `/data` y genera `API_TOKEN`. Agregue `ANTHROPIC_API_KEY` y `CORS_ORIGINS` en Environment. URL final:
  `https://modelo-enfermedad-laboral.onrender.com`. (El plan gratuito no tiene disco persistente: use Starter.)
- **Railway**: New Project → Deploy from GitHub → Settings → Dockerfile path `servidor/Dockerfile`; agregue un *Volume*
  montado en `/data` y las variables.
- **Azure App Service / Container Apps**: construya la imagen (`docker build -f servidor/Dockerfile -t modelo-el .`),
  súbala a Azure Container Registry y cree la Web App for Containers con `WEBSITES_PORT=8000`, un Azure File share montado
  en `/data` y las variables en Configuration.
- **Servidor interno de la empresa**: `docker compose` como en 5.2 detrás de un proxy con HTTPS.

Después, en la app (desde cualquier equipo): *Empresas e historial → Servidor propio* → URL y token → *Guardar* y
*Probar conexión*. Desde ese momento cada entrenamiento se guarda también en el servidor y el historial muestra las
corridas de todo el equipo.

### 5.4 API (resumen)

| Método y ruta | Uso |
|---|---|
| `GET /api/salud` | Estado, número de corridas y si la IA está disponible |
| `GET /api/empresas` | Empresas con número de corridas y última fecha |
| `GET /api/resultados?empresa=slug&limit=200` | Corridas (resumen compacto, sin predicciones) |
| `POST /api/empresas/{empresa}/resultados` | Guarda/actualiza una corrida completa (la app lo hace solo) |
| `GET /api/resultados/{id}` | Corrida completa con predicciones |
| `PUT /api/resultados/{id}/interpretacion` | Guarda la interpretación de una corrida |
| `DELETE /api/resultados/{id}` | Elimina la corrida |
| `POST /api/interpretar` | Lectura ejecutiva con Claude (requiere `ANTHROPIC_API_KEY`) |

## 6. Trabajar en su equipo sin internet

- Abra `index.html` (o `app/app_modelo_enfermedad_laboral.html`) directamente en Chrome/Edge/Firefox. La primera vez necesita
  internet para descargar Pyodide, pandas y scikit-learn (~1 minuto); el navegador los deja en caché.
- Si la red de la empresa bloquea `cdnjs.cloudflare.com` o `cdn.jsdelivr.net`, la app lo avisa en pantalla. Alternativas:
  pedir a TI que permita esos dos dominios, o servir la app desde el servidor propio (sección 5) publicando junto a ella una
  carpeta `pyodide/` generada con `app/preparar_pyodide_artefacto.py` (la app la usa automáticamente si existe).
- Bases muy grandes (cientos de miles de incapacidades): use la consola, que no tiene límite de memoria del navegador:

  ```bash
  pip install pandas scikit-learn openpyxl matplotlib
  python cli/run_pipeline.py --in carpeta_con_excels --out salida --rapido
  ```

  Produce `modelo_enfermedad_laboral_{12,36,60}m.xlsx`, `resultados.json` y las figuras PNG. Ese `resultados.json` se puede
  importar en la app (*Empresas e historial → Importar corrida*) para verlo y guardarlo por empresa.

## 7. Actualizar la app

1. Edite `core/modelo_el.py` (motor) o `app/template_app.html` (interfaz).
2. Ejecute `python app/build_app.py` (genera `app/app_modelo_enfermedad_laboral.html`) y copie el resultado a `index.html`
   si lo usa directamente.
3. Haga commit y push: GitHub Pages se republica solo; en Render/Railway la imagen se reconstruye sola.
4. Si usa el artefacto de claude.ai, pídale a Claude que lo republique (sección 4a).

## 8. Seguridad y protección de datos

- Las bases contienen datos personales y de salud (Ley 1581 de 2012 y Decreto 1377 de 2013): la app los procesa en el
  navegador y no los envía a ningún lado; el servidor propio recibe únicamente los **resultados** (que incluyen la
  identificación del trabajador y sus probabilidades). Protéjalo con `API_TOKEN`, HTTPS y `CORS_ORIGINS` restringido, y
  limite quién conoce la URL y el token.
- Si prefiere no almacenar identificaciones, reemplácelas por un código interno antes de cargar las bases; el modelo solo
  necesita que la identificación sea consistente entre bases.
- El artefacto de claude.ai es privado del propietario hasta que él decida compartirlo; quien lo abra podrá ver los
  resúmenes guardados en la nube de Claude.
- La interpretación con IA envía a Anthropic solo el **resumen agregado** (métricas, cargos, plantas, patologías), nunca
  las predicciones individuales ni las bases.
