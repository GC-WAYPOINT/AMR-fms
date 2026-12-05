FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CHECKPOINT_DIR=/workspace/checkpoints

WORKDIR /app
COPY requirements.txt /tmp/fms-requirements.txt
COPY ai/requirements.txt /tmp/ai-requirements.txt
RUN pip install --no-cache-dir -r /tmp/fms-requirements.txt \
    -r /tmp/ai-requirements.txt
COPY . /app
COPY deploy/ai/entrypoint.sh /usr/local/bin/ai-entrypoint
RUN chmod +x /usr/local/bin/ai-entrypoint

VOLUME ["/workspace"]
ENTRYPOINT ["/usr/local/bin/ai-entrypoint"]
