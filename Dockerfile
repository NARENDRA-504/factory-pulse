FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATABASE_PATH=/app/data/simulator.db
WORKDIR /app/backend
COPY backend/requirements-deploy.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY backend/app /app/backend/app
COPY machine-name.json available-machine-ids.json /app/
RUN addgroup --system app && adduser --system --ingroup app --no-create-home app && mkdir /app/data && chown app:app /app/data
USER app
EXPOSE 8002
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8002", "--workers", "1", "--no-proxy-headers"]
