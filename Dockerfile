# VoxReady · imagen del backend (RNF-13)
# El mismo app.py que corre en Vercel: FastAPI + la página (public/) servida por uvicorn.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Primero las dependencias (se reaprovecha la capa si solo cambia el código)
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app.py base_datos.py ./
COPY public ./public

# Usuario sin privilegios
RUN useradd --create-home --uid 10001 voxready
USER voxready

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/salud', timeout=4).status == 200 else 1)"

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
