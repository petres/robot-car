# Web app of the robot car: page + backend in one process (server/wsgi.py), one container per car.
# Config: mount it at /config/config.json (see deploy/). Port 8000.
FROM node:24-slim AS client
WORKDIR /src/client
COPY client/package.json client/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY client/ ./
RUN npm run build

FROM python:3.14-slim
WORKDIR /app
COPY server/requirements.txt server/
RUN pip install --no-cache-dir -r server/requirements.txt
COPY API.md ./
COPY server/ server/
COPY --from=client /src/client/dist client/dist
WORKDIR /app/server
ENV ROBOT_CAR_CONFIG=/config/config.json PYTHONUNBUFFERED=1
EXPOSE 8000
# one worker: the car connection and the dead-man state live in this process
CMD ["gunicorn", "--workers", "1", "--threads", "16", "--timeout", "0", "--bind", "0.0.0.0:8000", "wsgi:app"]
