# Imagen del servidor opcional (app + API de resultados + interpretación con Claude)
FROM python:3.12-slim
WORKDIR /srv
COPY servidor/requirements.txt /srv/servidor/requirements.txt
RUN pip install --no-cache-dir -r /srv/servidor/requirements.txt
# Se copian el núcleo y la app para construir el HTML dentro de la imagen
COPY core /srv/core
COPY app /srv/app
COPY servidor /srv/servidor
RUN python /srv/app/build_app.py
ENV DATA_DIR=/data PORT=8000
VOLUME ["/data"]
EXPOSE 8000
CMD ["sh", "-c", "uvicorn main:app --app-dir /srv/servidor --host 0.0.0.0 --port ${PORT}"]
