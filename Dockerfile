FROM python:3.12-slim
WORKDIR /app
COPY *.py /app/tgbot/
COPY 001_initial.sql /app/tgbot/migrations/001_initial.sql
ENV PYTHONUNBUFFERED=1 DATABASE_PATH=/data/bot.db LOG_FILE=/data/bot.log
CMD ["python", "-m", "tgbot"]
