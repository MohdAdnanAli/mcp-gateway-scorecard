FROM python:3.12-slim
WORKDIR /app
COPY server.py /app/server.py
ENV PYTHONUNBUFFERED=1 MOCK_MCP_PORT=8931
EXPOSE 8931
CMD ["python3", "/app/server.py"]
