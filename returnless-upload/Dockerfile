# Page and API in one container. Build from the repo root.
FROM python:3.12-slim
WORKDIR /srv
COPY backend/requirements.txt backend/
RUN pip install --no-cache-dir -r backend/requirements.txt
COPY backend/app backend/app
COPY backend/sample backend/sample
COPY web/index.html web/index.html
WORKDIR /srv/backend
ENV DB_PATH=/tmp/returnless.db PORT=8000
CMD ["sh","-c","uvicorn app.main:app --host 0.0.0.0 --port $PORT"]
