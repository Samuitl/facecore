FROM python:3.11-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY facecore ./facecore
COPY tests ./tests
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1
EXPOSE 8080
