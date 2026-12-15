# Gohvio MCP online, for one owner (README: "Run Gohvio MCP online"). Build context is this repository.
FROM python:3.14-slim
WORKDIR /app
COPY . /app
RUN pip install --no-cache-dir /app
# Online mode on the port the host gives (PORT). The owner key comes from the host's
# variables (GOHVIO_MCP_OWNER_KEY), never from this file. GOHVIO_HOME defaults to the demo:
# set it to your own installation folder (for example /app/gohvio-home) to use your rules.
ENV GOHVIO_MCP_HTTP=1 GOHVIO_MCP_HOST=0.0.0.0 GOHVIO_HOME=/app/demo/home PYTHONUNBUFFERED=1
CMD ["gohvio-mcp"]
