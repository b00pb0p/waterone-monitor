FROM mcr.microsoft.com/playwright/python:v1.44.0-jammy
WORKDIR /app
ENV TZ=America/Chicago PYTHONUNBUFFERED=1
# Install Python deps
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Copy app code
COPY backend/ ./
COPY frontend/ ./frontend/
# Data volume (SQLite + logs + screenshots)
VOLUME ["/app/data"]
EXPOSE 5000
CMD ["python", "app.py"]
