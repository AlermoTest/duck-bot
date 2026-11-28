FROM python:3.11-slim

WORKDIR /app

COPY bot/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY miniapp ./miniapp
COPY bot ./bot

WORKDIR /app/bot
EXPOSE 8080

CMD ["python", "bot.py"]
