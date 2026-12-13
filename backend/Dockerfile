FROM scratch AS lfs

FROM python:3.12-slim AS kernels
WORKDIR /app
COPY data/ephemeris/*.bsp /app/data/ephemeris/
COPY deploy/kernels.py /app/deploy/kernels.py
RUN --mount=from=lfs,target=/lfs python /app/deploy/kernels.py expand --cache /lfs

FROM python:3.12-slim AS service

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

COPY backend /app/backend
# Explicit runtime inputs: catalog fixtures and tests never enter this image.
COPY data/*.py /app/data/
COPY data/catalog_config.json /app/data/catalog_config.json
RUN mkdir -p /app/data/runtime \
    && useradd --create-home --uid 10001 astroverse \
    && chown astroverse:astroverse /app/data/runtime

WORKDIR /app/backend
EXPOSE 8000

ENTRYPOINT ["python", "/app/backend/entrypoint.py"]
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]

FROM service AS remote
USER astroverse

FROM service AS offline
WORKDIR /app
COPY data/bootstrap/catalog.sqlite data/bootstrap/catalog.sqlite.manifest.json data/bootstrap/catalog.sqlite.sha256 data/bootstrap/release.json /app/data/bootstrap/
RUN python -m data.bootstrap_catalog verify /app/data/bootstrap/catalog.sqlite

FROM offline AS catalog
USER astroverse
CMD ["uvicorn", "backend.catalog:create_catalog_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

FROM offline AS runtime
COPY --from=kernels /app/data/ephemeris/ /app/data/ephemeris/
COPY data/ephemeris/solar-registry.sqlite /app/data/ephemeris/
COPY data/ephemeris/pilot*.json /app/data/ephemeris/
COPY data/ephemeris/solar-card-identities.json /app/data/ephemeris/
COPY data/physical /app/data/physical
COPY data/visual/solar-visuals.sqlite /app/data/visual/
COPY data/stellar/bright-stars.sqlite /app/data/stellar/
RUN python -m data.solar_visuals verify \
    && python -m data.stellar_catalog verify \
    && python -m data.physical_publication --root /app/data/physical verify
WORKDIR /app/backend
USER astroverse
