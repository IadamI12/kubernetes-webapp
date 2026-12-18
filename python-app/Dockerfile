FROM python:3.11-slim

ENV PYTHONUNBUFFERED = 1
ENV APP_MODE = server

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .

EXPOSE 5000
CMD ["python", "app.py"]
