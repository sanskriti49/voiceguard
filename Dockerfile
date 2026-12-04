FROM ghcr.io/astral-sh/uv:0.13.12@sha256:9a080616fc96583cc7014041433121eec66b0e00d255a25b4d9ba81397716fbb AS uv
FROM python:3.12.12-slim-bookworm@sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c AS python-base

FROM python-base AS build
WORKDIR /app
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY src/ src/
COPY policies/ policies/
RUN uv sync --locked --no-dev --no-editable

FROM python-base AS runtime
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY data/sample_calls.jsonl data/public_samples.jsonl /app/data/
COPY reports/phase2_benchmark.json reports/phase2_evaluation.json reports/phase3_review.json reports/metrics.json /app/reports/
COPY README.md SUBMISSION.md SPEC.md AI_LOG.md /app/
USER 65532:65532
ENTRYPOINT ["voiceguard"]
CMD ["audit", "data/sample_calls.jsonl"]
