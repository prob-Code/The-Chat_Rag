# ============================================================
# RAGGITA - Production Dockerfile for AWS Lambda
# ============================================================
# Platform: linux/amd64 (REQUIRED for AWS Lambda)
# Runtime: Python 3.11-slim with AWS Lambda Web Adapter
#================================================================
# This Dockerfile builds a production-ready Lambda container image
# that supports Groq-only mode, local embeddings, and TTS disabled
# to prevent crashes and stay within free tier limits.
#================================================================

# ── STAGE 1: Lambda Web Adapter ────────────────────────────────────────────
# Download the multi-arch adapter image (pin to x86_64 to avoid arm64 issues
# that cause "Extension.LaunchError / ProcessSpawnFailed" on Lambda)
FROM --platform=linux/amd64 public.ecr.aws/awsguru/aws-lambda-adapter:1.1.0 AS adapter

# ── STAGE 2: Final Lambda Runtime Image ────────────────────────────────────
FROM --platform=linux/amd64 python:3.11-slim

# ── Security & Workspace Setup ─────────────────────────────────────────────
WORKDIR /app

# Copy Lambda Web Adapter from Stage 1 (essential for Lambda HTTP proxy)
COPY --from=adapter /lambda-adapter /opt/extensions/lambda-adapter

# ── Dependency Installation (Layer Caching Optimized) ──────────────────────
# Copy requirements FIRST so pip install is cached when only code changes
COPY requirements.txt ./

# Install dependencies with optimization:
# --no-cache-dir: removes pip cache permanently (reduces image size)
# --quiet: reduces verbosity (optional)
RUN pip install --no-cache-dir --quiet -r requirements.txt

# ── Application Code (Copy after deps for layer caching) ───────────────────
# Copy core application files
COPY api.py .
COPY rag_core/ ./rag_core/
COPY static/ ./static/
COPY gita_vector_db/ ./gita_vector_db/

# ── 🔥 CRITICAL: Pre-load sentence-transformers at BUILD TIME ──────────────
# This prevents 30-60s cold start on first request by downloading the model
# once during image build instead of on every cold start.
# The local embeddings (all-MiniLM-L6-v2) are used since Render free tier
# cannot reliably load torch, and this keeps costs at $0.
ENV HF_HOME=/opt/huggingface
ENV SENTENCE_TRANSFORMERS_HOME=/opt/sentence-transformers

RUN mkdir -p /opt/huggingface /opt/sentence-transformers \
    && python -c "from sentence_transformers import SentenceTransformer; \
        SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2', \
        cache_folder='/opt/sentence-transformers')" \
    && echo "✅ Embedding model pre-loaded successfully at build time"

# ── 🔧 Lambda Web Adapter Configuration ─────────────────────────────────────
# These environment variables are set at build time and used by the Web Adapter.
# They can be overridden at runtime via Lambda console/environment variables.
ENV AWS_LWA_PORT=8000
ENV AWS_LWA_READINESS_CHECK_PATH=/health
ENV AWS_LWA_INVOKE_MODE=response_stream

# ── 🌍 Application Configuration (Environment Variables at Runtime) ───────────
# USE_REMOTE_EMBEDDINGS: false = local embeddings (default, keeps costs at $0)
# APP_VERSION: app version string
# RAGGITA_BUILD_SHA: build SHA for traceability
ENV PYTHONUNBUFFERED=1
ENV USE_REMOTE_EMBEDDINGS=false
ENV APP_VERSION=2.2.0
ARG RAGGITA_BUILD_SHA=local
ENV RAGGITA_BUILD_SHA=$RAGGITA_BUILD_SHA

# ── 📡 Expose Port 8000 (Lambda Web Adapter Listens Here) ───────────────────
EXPOSE 8000

# ── 🏁 Lambda Entry Point ────────────────────────────────────────────────────
# uvicorn with 1 worker (MANDATORY with Web Adapter)
# The Web Adapter (extension) proxies HTTP requests from Lambda runtime
# to this uvicorn server. Without --workers 1, you get:
#   Extension.LaunchError / ProcessSpawnFailed
CMD ["uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]