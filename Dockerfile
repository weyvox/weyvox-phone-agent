FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_COMPILE_BYTECODE=1
COPY pyproject.toml uv.lock README.md LICENSE NOTICE ./
RUN uv sync --frozen --no-dev --no-install-project --no-cache
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable --no-cache

RUN useradd --create-home --uid 10001 agent && mkdir /data && chown agent /data
USER agent
VOLUME /data
# Inside the container the program listens to all addresses. Publish the port for this computer only (see compose.yaml).
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 \
    PHONE_AGENT_HOME=/data PHONE_AGENT_KEYS=file PHONE_AGENT_HOST=0.0.0.0
EXPOSE 4780
CMD ["weyvox-phone-agent", "--no-browser"]
