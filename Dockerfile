FROM python:3.12-slim

ARG INSTALL_LOCAL_EMBEDDINGS=false

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    ANONYMIZED_TELEMETRY=False \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1

WORKDIR /app

# Install lean runtime dependencies by default for 2C2G servers (avoids ~1GB+ torch/local transformers).
# Pass --build-arg INSTALL_LOCAL_EMBEDDINGS=true only if running EMBEDDING_PROVIDER=local inside container.
RUN pip install --upgrade pip \
    && pip install \
        fastapi \
        "uvicorn[standard]" \
        langgraph \
        langgraph-checkpoint-sqlite \
        langchain-chroma \
        langchain-openai \
        pydantic \
        python-dotenv \
        httpx \
    && if [ "$INSTALL_LOCAL_EMBEDDINGS" = "true" ]; then \
        pip install langchain-huggingface sentence-transformers; \
    fi

COPY main.py pyproject.toml ./
COPY src/ ./src/
COPY static/ ./static/
COPY knowledge/ ./knowledge/
COPY scripts/ ./scripts/
COPY data/latest_eval_report.json ./data/latest_eval_report.json

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" || exit 1

# Single Uvicorn worker keeps RSS safely inside 1G container limit on 2-core 2GB hosts
CMD ["uvicorn", "src.fde_agent.api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers", "--forwarded-allow-ips=*"]
