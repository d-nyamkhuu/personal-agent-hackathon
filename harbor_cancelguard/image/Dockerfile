# Shared base for the task's `main` container: the bench's python:3.12-slim plus CancelGuard's runtime
# (pip deps + Playwright Chromium), so trials skip the ~4 min per-trial install.
# Build:  docker build -t cancelguard-main:1 harbor_cancelguard/image
FROM python:3.12-slim
ENV DEBIAN_FRONTEND=noninteractive PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright PIP_ROOT_USER_ACTION=ignore
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates libatomic1 && rm -rf /var/lib/apt/lists/*
RUN python3 -m pip install --no-cache-dir -q "openai-codex>=0.177.4" "httpx>=0.27.0" "python-dotenv>=1.0.0" \
      "playwright>=1.49.0" "photonhq-api~=0.12.0" "python-socketio[asyncio_client]==5.18.1" "aiohttp>=3.10.0" \
 && python3 -m playwright install --with-deps chromium && rm -rf /var/lib/apt/lists/* && chmod -R a+rX /opt/ms-playwright
RUN touch /opt/cancelguard-runtime-ready
