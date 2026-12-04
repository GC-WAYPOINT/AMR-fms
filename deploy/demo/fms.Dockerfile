FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FMS_DATA_ROOT=/var/lib/amr-fms

WORKDIR /app
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY common /app/common
COPY ai /app/ai
COPY fms_server /app/fms_server

RUN useradd --system --uid 10001 --create-home fms \
    && mkdir -p /var/lib/amr-fms \
    && chown -R fms:fms /var/lib/amr-fms
USER fms

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=6 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"
CMD ["uvicorn", "fms_server.main:app", "--host", "0.0.0.0", "--port", "8000"]
