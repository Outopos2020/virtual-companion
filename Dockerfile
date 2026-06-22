FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt -q

COPY backend/ ./backend/
COPY frontend/ ./frontend/
COPY bots/ ./bots/

RUN mkdir -p data/characters data/images

ENV PORT=8080
EXPOSE 8080

CMD ["python", "backend/main.py"]
