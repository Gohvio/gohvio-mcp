# Lumi online, for one owner (README: "Run Lumi online"). Build context is this repository.
FROM python:3.14-slim
WORKDIR /app
COPY . /app
RUN pip install --no-cache-dir /app
# Online mode on the port the host gives (PORT). The owner key comes from the host's
# variables (LUMI_OWNER_KEY), never from this file. GOHVIO_HOME defaults to the demo:
# set it to your own installation folder (for example /app/lumi-home) to use your rules.
ENV LUMI_HTTP=1 LUMI_HOST=0.0.0.0 GOHVIO_HOME=/app/demo/home PYTHONUNBUFFERED=1
CMD ["gohvio-lumi-mcp"]
