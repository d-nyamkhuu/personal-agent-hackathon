# Shared base for the stock `-a codex` baseline: the bench's python:3.12-slim plus what Harbor's codex
# adapter would install per trial (curl, bash, ripgrep, Node 22, @openai/codex). Harbor skips its install
# when `codex --version` works, so trials don't hit the 360 s agent-setup timeout.
# Build:  docker build -t codex-main:1 harbor_cancelguard/codex_image
FROM python:3.12-slim
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates bash ripgrep xz-utils \
 && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL https://nodejs.org/dist/latest-v22.x/SHASUMS256.txt | grep -oE 'node-v22[0-9.]*-linux-x64\.tar\.xz' | head -1 > /tmp/node.txt \
 && curl -fsSL "https://nodejs.org/dist/latest-v22.x/$(cat /tmp/node.txt)" | tar -xJ -C /usr/local --strip-components=1 \
 && node --version && npm install -g @openai/codex@latest && codex --version && rm -rf /root/.npm /tmp/node.txt
