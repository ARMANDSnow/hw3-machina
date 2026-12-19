FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt /app/
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt
COPY __init__.py server.py pairing.py /app/services/
RUN chmod 0555 /app/services && chmod 0444 /app/services/*.py
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PORT=8080
USER 65532:65532
CMD ["python", "-m", "services.server"]
