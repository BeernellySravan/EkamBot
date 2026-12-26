FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 USE_MODEL=0
WORKDIR /service
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home --uid 11000 querymind
COPY app.py answers.py database.py engine.py intent.py language.py planner.py schema_match.py ./
USER querymind
EXPOSE 8080
CMD ["sh", "-c", "exec python -m uvicorn app:app --host 0.0.0.0 --port ${PORT:-8080} --workers 1 --no-access-log --log-level warning"]
