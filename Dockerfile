FROM python:3.12-slim
WORKDIR /app
# Files sit flat in the repo root (GitHub web upload); rebuild the package layout here
COPY *.py /app/tgbot/
COPY *.sql /app/tgbot/migrations/
ENV PYTHONUNBUFFERED=1 DATABASE_PATH=/data/bot.db LOG_FILE=/data/bot.log
CMD ["python", "-m", "tgbot"]
