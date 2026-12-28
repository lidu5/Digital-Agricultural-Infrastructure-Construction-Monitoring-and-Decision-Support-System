# Backend image: Django 6.1 + GeoDjango (needs GDAL/GEOS system libs)
FROM python:3.13-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# gdal-bin pulls libgdal + libproj; libgeos-c1v5 gives Django libgeos_c.
# Runtime libraries only — wheels in requirements.txt need no compiler.
RUN apt-get update && apt-get install -y --no-install-recommends \
        gdal-bin \
        libgeos-c1v5 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

COPY docker-entrypoint.sh /docker-entrypoint.sh
RUN sed -i 's/\r$//' /docker-entrypoint.sh \
    && chmod +x /docker-entrypoint.sh \
    && mkdir -p /app/staticfiles /app/media /app/private

EXPOSE 8000

ENTRYPOINT ["/docker-entrypoint.sh"]
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "120"]
