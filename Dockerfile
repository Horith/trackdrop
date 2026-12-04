FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    DATA_DIR=/data

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py .

# L'utente (1000:1000) e il volume /data sono definiti in compose.yaml
CMD ["python", "bot.py", "--daemon"]
