FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY auth.py config_schema.py config_store.py db.py external_ogc_service.py \
     geoserver_client.py server.py shapefile_service.py sld_builder.py \
     spatial_service.py wms_renderer.py index.html ./
COPY css ./css
COPY js ./js
COPY logo ./logo
COPY templates ./templates
COPY sql ./sql
COPY scripts ./scripts

RUN useradd --create-home --shell /bin/bash appuser \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

CMD ["sh", "-c", "uvicorn server:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --proxy-headers"]
