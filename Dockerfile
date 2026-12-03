FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY wsgi.py .

# Executa sem privilégios de root; /srv/data guarda o SQLite.
RUN useradd --system --uid 10001 appuser && mkdir -p /srv/data && chown appuser /srv/data
USER appuser

EXPOSE 8000
# Um worker com várias threads: SQLite aceita 1 escritor por vez e o gargalo é I/O (gateway).
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "1", "--threads", "8", "--timeout", "30", "wsgi:app"]
