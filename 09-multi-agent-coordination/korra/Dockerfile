# ============================================================
# Korra (Project 17): multi-agent coordination on the Project 16 hazard-controlled
# pipeline. Two-stage build.
#   Stage 1 compiles and tests the Project 07 C tool (file_stats); the build
#           stops if any of its 28 checks fails, so no image is produced.
#   Stage 2 runtime: Project 12 package (korra_react) + Project 14 agents
#           (korra_multipath) + Project 15/16 pipeline and hazard unit
#           (korra_pipeline) + Project 17 coordinator (korra_coord)
#           + the Project 08 wrapper and the Linux binary.
# tests/, samples/ and prompts/ are mounted READ-ONLY by compose; evidence/,
# diagrams/ and contracts/ are writable. No key or password is copied into the image.
# ============================================================

# ---------- Stage 1: build and test the C tool ----------
FROM python:3.11-slim AS c-build
RUN apt-get update \
 && apt-get install -y --no-install-recommends gcc make libc6-dev \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY tools/ ./
RUN make rebuild && make test

# ---------- Stage 2: runtime ----------
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PROMPTS_DIR=/app/prompts SAMPLES_DIR=/app/samples TOOLS_DIR=/app/tools \
    ROUTING_LOG=/app/evidence/routing_log.jsonl
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY pyproject.toml ./
COPY src/ ./src/
RUN pip install --no-cache-dir --no-deps -e .
COPY tools/file_stats_tool.py tools/test.txt ./tools/
COPY --from=c-build /build/file_stats ./tools/file_stats
ENV MPLBACKEND=Agg MPLCONFIGDIR=/tmp/mpl
ENTRYPOINT ["python", "-m", "korra_coord"]
CMD ["--help"]
