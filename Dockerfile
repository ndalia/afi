FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY gateway ./gateway
RUN useradd --create-home --uid 10001 gateway && mkdir -p /app/data && chown gateway:gateway /app/data
USER gateway
ENV GATEWAY_DB_PATH=/app/data/gateway.db GATEWAY_DEMO=true
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "gateway.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
