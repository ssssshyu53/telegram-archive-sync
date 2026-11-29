FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ENABLE_HEALTH_SERVER=1 \
    PORT=8080

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && pip install --no-cache-dir -r requirements.txt

COPY channels.json ./
COPY src/ ./src/
COPY state/ ./state/
COPY catalog/ ./catalog/

EXPOSE 8080

CMD ["python", "-m", "src.daemon_worker"]
