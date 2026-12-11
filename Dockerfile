FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CITERADAR_ENV=production \
    CITERADAR_DB_PATH=/data/citeradar.db

WORKDIR /app

COPY pyproject.toml ./
RUN pip install --no-cache-dir .

COPY citeradar ./citeradar
RUN mkdir -p /data

EXPOSE 8080

CMD ["uvicorn", "citeradar.main:app", "--host", "0.0.0.0", "--port", "8080"]
