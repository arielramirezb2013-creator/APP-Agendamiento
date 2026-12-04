# Servidor opcional (FastAPI + SQLite)

Guarda las corridas del modelo **por empresa** para todo el equipo, sirve la app y, si se configura `ANTHROPIC_API_KEY`,
genera la interpretación ejecutiva con Claude fuera de claude.ai. La app funciona sin él.

```bash
pip install -r servidor/requirements.txt
python app/build_app.py
API_TOKEN=mi-token uvicorn main:app --app-dir servidor --host 0.0.0.0 --port 8000
# → http://localhost:8000 (app) · http://localhost:8000/api/docs (API)
```

Docker: `cp servidor/.env.example servidor/.env` (edítelo) y `docker compose -f servidor/docker-compose.yml up -d --build`.

Variables de entorno, despliegue en Render/Railway/Azure y rutas de la API: ver `docs/DESPLIEGUE.md`, secciones 5 y 8.
