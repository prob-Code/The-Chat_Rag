# RagGita — ek hi Dockerfile, teen jagah chalti hai.
#
#   AWS Lambda      -> Web Adapter extension isko HTTP server ki tarah chalata hai
#   App Runner/ECS  -> normal container
#   Local           -> docker run -p 8000:8000 raggita
#
# Web Adapter Lambda ke bahar inert rehta hai, isliye alag Dockerfile.lambda
# rakhne ki zaroorat nahi. Ek image, sab targets.

# ── AWS Lambda Web Adapter ──────────────────────────────────
# Yeh extension Lambda Runtime API handle karta hai aur invocations ko
# tumhare uvicorn server pe proxy karta hai — isi wajah se api.py me ek
# line bhi badalni nahi padti.
#
# --platform DONO jagah pin kiya hua hai (yahan aur neeche base image pe).
# Adapter image multi-arch hai; bina pin ke builder kabhi arm64 binary
# utha leta hai, aur phir Lambda pe yeh error aata hai:
#   Extension.LaunchError / ProcessSpawnFailed
# Lambda function ka architecture bhi x86_64 hi hona chahiye.
FROM --platform=linux/amd64 public.ecr.aws/awsguru/aws-lambda-adapter:1.1.0 AS adapter

FROM --platform=linux/amd64 python:3.11-slim

WORKDIR /app

COPY --from=adapter /lambda-adapter /opt/extensions/lambda-adapter

# NOTE: gcc yahan jaan-boojh ke install NAHI hota.
# Saari dependencies (faiss-cpu, numpy, pydantic, uvloop, tokenizers)
# prebuilt manylinux wheels me aati hain — kuch compile nahi hota.
# Pehle gcc install kar rahe the, aur wahi 40s ka step Docker Desktop ko
# memory pe maar raha tha. Agar kabhi koi package sach me compile maange,
# error saaf "gcc not found" bolega — tab yeh wapas add kar dena:
#   RUN apt-get update && apt-get install -y --no-install-recommends gcc \
#       && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
# HF Spaces use local all-MiniLM-L6-v2 embeddings to avoid paid feature-
# extraction requests. Keep this out of requirements.txt so Render's 512 MB
# service can continue using its remote-embedding configuration.
RUN pip install --no-cache-dir "sentence-transformers>=3.0.0"
# Download the public embedding model at image-build time. This prevents a
# Lambda cold start from waiting on Hugging Face and timing out before /health
# becomes ready. The same cache is used by HuggingFace Spaces.
ENV HF_HOME=/opt/huggingface
ENV SENTENCE_TRANSFORMERS_HOME=/opt/sentence-transformers
RUN mkdir -p /opt/huggingface /opt/sentence-transformers \
    && python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2', cache_folder='/opt/sentence-transformers')"

# Application code
COPY api.py .
COPY rag_core/ ./rag_core/
COPY static/ ./static/
COPY gita_vector_db/ ./gita_vector_db/

# ── Lambda Web Adapter config ───────────────────────────────
# Yeh env vars Lambda ke bahar bilkul ignore ho jaate hain.
ENV AWS_LWA_PORT=8000
ARG RAGGITA_BUILD_SHA=local
ENV RAGGITA_BUILD_SHA=$RAGGITA_BUILD_SHA
ENV APP_VERSION=2.2.0
# Readiness /health pe hai: woh models load hone tak 503 deta hai,
# toh adapter tab tak intezaar karega jab tak FAISS taiyar na ho.
ENV AWS_LWA_READINESS_CHECK_PATH=/health
# SSE (/chat/stream) ke liye zaroori. Python runtimes me native response
# streaming nahi hai — adapter hi woh kaam karta hai.
ENV AWS_LWA_INVOKE_MODE=response_stream

ENV PYTHONUNBUFFERED=1
# Use local embeddings by default. This avoids paid Hugging Face Inference API
# feature-extraction calls in Docker/Hugging Face Spaces. Render overrides this
# in render.yaml because its free 512 MB service cannot load torch reliably.
ENV USE_REMOTE_EMBEDDINGS=false

EXPOSE 8000

CMD ["uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
