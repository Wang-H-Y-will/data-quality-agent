FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONUTF8=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --system --user-group --no-create-home app
COPY --chown=app:app packages ./packages
COPY --chown=app:app dq_agent ./dq_agent
COPY --chown=app:app frontend ./frontend
USER app
