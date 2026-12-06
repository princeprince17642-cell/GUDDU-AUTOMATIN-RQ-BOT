FROM python:3.12-slim
WORKDIR /app
COPY tgbot ./tgbot
ENV PYTHONUNBUFFERED=1 DATABASE_PATH=/data/bot.db LOG_FILE=/data/bot.log
CMD ["python", "-m", "tgbot"]
