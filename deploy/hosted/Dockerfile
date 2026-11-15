FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY gateway ./gateway
COPY scripts ./scripts
RUN pip install --no-cache-dir '.[identity,postgres,mcp]' \
    && useradd --create-home --uid 10001 gateway \
    && mkdir -p /app/data \
    && chown gateway:gateway /app/data
USER gateway
ENV GATEWAY_DEMO=false PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "gateway.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]
