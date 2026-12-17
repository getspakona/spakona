FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir spakona==0.1.3
WORKDIR /workspace
CMD ["spakona-mcp", "--root", "/workspace"]
