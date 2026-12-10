FROM python:3.10-slim
ENV PYTHONUNBUFFERED=1 HF_HOME=/data/huggingface ZTURBO_OUTPUT=/data/outputs
WORKDIR /srv/zturbo
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --upgrade pip
RUN --mount=type=cache,target=/root/.cache/pip pip --timeout 300 install torch==2.7.1 --index-url https://download.pytorch.org/whl/cu128 && pip --timeout 300 install -r requirements.txt && useradd --create-home --uid 10001 app && mkdir -p /data/huggingface /data/outputs && chown -R app:app /data
COPY app app
COPY static static
USER app
EXPOSE 7603
# The host process must stay loopback-only; use host networking for this local service.
CMD ["python", "-m", "app.server"]
