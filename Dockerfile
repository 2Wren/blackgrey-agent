FROM python:3.12-slim

WORKDIR /app
ENV PYTHONPATH=/app/backend

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN python -m playwright install --with-deps chromium

COPY backend ./backend
COPY public ./public
COPY scripts ./scripts
COPY tests ./tests
COPY config ./config
COPY docs ./docs
RUN mkdir -p data

EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
