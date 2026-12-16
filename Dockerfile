FROM python:3.13-slim
WORKDIR /app
COPY monitor.py .
USER 10001:10001
EXPOSE 9108
ENTRYPOINT ["python", "-IBu", "/app/monitor.py"]
