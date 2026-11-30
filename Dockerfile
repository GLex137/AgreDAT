FROM python:3.14-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home appuser
COPY agredat ./agredat
COPY migrations ./migrations
COPY alembic.ini ./
USER appuser
EXPOSE 8000
CMD ["sh", "-c", "python -m alembic upgrade head && python -m uvicorn agredat.api:create_app --factory --host 0.0.0.0 --port 8000 --workers 1 --no-access-log"]
