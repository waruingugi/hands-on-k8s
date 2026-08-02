FROM python:3.12-alpine
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
# create a non-root user and own the app dir
RUN adduser -D -u 10001 appuser && chown -R appuser /app
USER appuser
ENV APP_VERSION=1.3
EXPOSE 5000
CMD ["python", "app.py"]