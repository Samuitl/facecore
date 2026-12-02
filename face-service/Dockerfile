FROM python:3.11-slim

# insightface kompiliert eine Cython-Erweiterung -> Build-Tools nötig
RUN apt-get update && apt-get install -y --no-install-recommends build-essential libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

ARG ORT_PACKAGE=onnxruntime-openvino
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt "${ORT_PACKAGE}" \
    && pip install --no-cache-dir --no-deps "rapidocr_onnxruntime>=1.3,<1.5"

COPY app.py .
ENV MODEL_ROOT=/models
EXPOSE 8000
# Das Modellpaket (buffalo_l) wird beim ersten Start nach /models geladen
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
