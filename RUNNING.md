# Running CancelGuard

Every step below is a plain command: `uv run python -m agent` for the agent itself, `smol` for SmolVM, `harbor` for benchmarks and `cloudflared` for tunnels. Run them from the repository root.

- [1. Set up](#1-set-up)
- [2. Run it on your machine](#2-run-it-on-your-machine)
- [3. Run the tests](#3-run-the-tests)
- [4. Deploy to SmolVM](#4-deploy-to-smolvm)
- [5. Run the benchmarks](#5-run-the-benchmarks)

## 1. Set up

You need [uv](https://docs.astral.sh/uv/). It installs Python 3.12 if you don't have it. For the benchmarks you also need Docker.

There's no separate install step: the first `uv run` creates `.venv` and installs everything (the agent, the benchmark server and the test tools) from `pyproject.toml` and the pinned `uv.lock`. Later runs only update it when those files change. To install up front instead, run `uv sync`.

uv doesn't install the Chromium browser that Playwright drives, so add it once:

```bash
uv run playwright install chromium
```

Chromium is only needed when the agent runs the browser locally (no Notte key, or `BROWSER_BACKEND=local`).

Put your keys in `.env` (or `.env.local`; both are read and both are gitignored):

| Variable | Needed for | Notes |
|---|---|---|
| `OPENAI_API_KEY` | Everything | The model key for Codex. |
| `CODEX_MODEL` | Optional | Model for the agent, e.g. `gpt-6-luna`. Codex's default if unset. |
| `PHOTON_PROJECT_ID`, `PHOTON_API_KEY`, `PHOTON_AGENT_HANDLE` | iMessage (`serve`) | From your Photon project. |
| `PHOTON_ALLOWED_SENDERS` or `PHOTON_TEST_SENDER` | iMessage (`serve`) | Who may message the agent (comma-separated handles). With neither set, every message is rejected. |
| `NOTTE_API_KEY` | Cloud browser | Without it the agent uses local Chromium. |
| `BROWSER_BACKEND` | Optional | `auto` (default: Notte if keyed, else local), `notte` or `local`. |
| `PRIMITIVE_API_KEY`, `PRIMITIVE_EMAIL_ADDRESS` | Email | The agent's inbox for codes and confirmations. |
| `TRACEROOT_API_KEY`, `TRACEROOT_PROJECT_ID` | Tracing | Optional. Set `TRACEROOT_ENABLED=false` to turn tracing off. |
| `MAX_FEE_PER_CANCEL_USD`, `MAX_DAILY_FEES_USD` | Optional | Hard fee caps, default `$100` / `$200`. |

The agent reads `.env` itself. The `smol` and `harbor` commands below read keys from your shell instead, so load them once in each new terminal before using those (add `. ./.env.local` after `. ./.env` if you use one):

```bash
set -a; . ./.env; set +a
```

Check what is configured:

```bash
uv run python -m agent doctor
```

## 2. Run it on your machine

Chat with the agent in your terminal (same agent and tools as iMessage, approvals are typed YES/NO):

```bash
uv run python -m agent chat
```

Run the live iMessage agent (needs the Photon variables):

```bash
uv run python -m agent serve
```

Add `--browser-backend local` or `--browser-backend notte` to either command to force a browser.

## 3. Run the tests

This runs the agent and benchmark tests together:

```bash
uv run pytest -q
```

## 4. Deploy to SmolVM

The agent runs in a SmolVM cloud machine with the iMessage server started in the background. Keys are passed with `--secret-env`: `smol` reads them from your shell (load `.env` first, as in [Set up](#1-set-up)) and never writes them to disk.

Log in once:

```bash
smol auth login
```

### Build the image (once, or when `uv.lock` changes)

Write the agent's runtime dependencies (pinned, from `uv.lock`; no benchmark or test tools) to a file:

```bash
uv export --no-dev --no-emit-project --frozen -o /tmp/cancelguard-requirements.txt
```

Start a builder machine, install them into `/opt/venv`, and export it as an image:

```bash
smol cloud deploy python:3.12-slim -n cancelguard-agent-builder \
  --cpus 2 --memory 2048 --network --command "sleep infinity"
```

```bash
smol machine cp --cloud /tmp/cancelguard-requirements.txt \
  cancelguard-agent-builder:/tmp/requirements.txt
```

```bash
smol cloud exec -n cancelguard-agent-builder --stream --timeout 600 -- bash -lc '
  set -e
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq --no-install-recommends ca-certificates curl git libatomic1
  rm -rf /var/lib/apt/lists/*
  python3 -m venv /opt/venv
  /opt/venv/bin/pip install --no-cache-dir -q -r /tmp/requirements.txt
  rm -f /tmp/requirements.txt
'
```

```bash
smol machine stop --cloud --name cancelguard-agent-builder
```

```bash
smol cloud export cancelguard-agent-builder --tag v3
```

It prints `Exported <image>`. Use that image reference below (and in `agent/Smolfile`). Then remove the builder:

```bash
smol cloud rm -n cancelguard-agent-builder
```

### Deploy the agent

Start the machine. Replace `<image>` with your image reference, and drop any `--secret-env` for a key you don't use:

The machine doesn't get `.traceroot/config.json`, so if `traceroot setup` saved your project id only there, copy it into `.env` as `TRACEROOT_PROJECT_ID` first (otherwise trace links in replies are missing).

```bash
smol cloud deploy <image> -n cancelguard-agent --cpus 2 --memory 2048 --network \
  -e IN_SMOLVM=1 -e BROWSER_BACKEND=notte -e PYTHONUNBUFFERED=1 \
  -e PHOTON_ALLOWED_PLATFORMS=imessage \
  -e PHOTON_PROJECT_ID="$PHOTON_PROJECT_ID" \
  -e PHOTON_AGENT_HANDLE="$PHOTON_AGENT_HANDLE" \
  -e PHOTON_ALLOWED_SENDERS="$PHOTON_ALLOWED_SENDERS" \
  -e PHOTON_TEST_SENDER="$PHOTON_TEST_SENDER" \
  -e PRIMITIVE_EMAIL_ADDRESS="$PRIMITIVE_EMAIL_ADDRESS" \
  -e TRACEROOT_PROJECT_ID="$TRACEROOT_PROJECT_ID" \
  --secret-env OPENAI_API_KEY=OPENAI_API_KEY \
  --secret-env PHOTON_API_KEY=PHOTON_API_KEY \
  --secret-env NOTTE_API_KEY=NOTTE_API_KEY \
  --secret-env PRIMITIVE_API_KEY=PRIMITIVE_API_KEY \
  --secret-env TRACEROOT_API_KEY=TRACEROOT_API_KEY \
  --command "sleep infinity"
```

Variables you haven't set arrive empty, which the agent treats as unset. The command forwards only the common settings: for any of these that you set in `.env`, add `-e NAME="$NAME"` to it, or the machine runs without them:

- `MAX_FEE_PER_CANCEL_USD`, `MAX_DAILY_FEES_USD` (fee caps; the machine otherwise uses $100 / $200)
- `CODEX_MODEL`, `AGENT_MODEL`, `OPENAI_BASE_URL`, `CODEX_BIN`
- `NOTTE_VAULT_ID`, `PHOTON_ALLOW_ANY_SENDER`
- `TRACEROOT_HOST_URL`, `TRACEROOT_ENABLED`
- `PRIMITIVE_MODE`, `PRIMITIVE_API_URL`, `PRIMITIVE_MCP_URL`, `DARKCANCEL_BENCH_URL`

Copy the code in. The bundle also carries the DarkCancelBench site list and its throwaway logins, so the deployed agent can work on the benchmark sites:

```bash
tar czf /tmp/cancelguard.tgz --exclude=__pycache__ \
  agent benchmark/manifest.json benchmark/tasks/*/environment/vault.json
```

```bash
smol machine cp --cloud /tmp/cancelguard.tgz cancelguard-agent:/tmp/cancelguard.tgz
```

```bash
smol cloud exec -n cancelguard-agent -- sh -c '
  mkdir -p /workspace/.data /workspace/.photon /workspace/.smol/logs
  tar xzf /tmp/cancelguard.tgz -C /workspace
  rm /tmp/cancelguard.tgz
'
```

Check it, then start the iMessage server in the background:

```bash
smol cloud exec -n cancelguard-agent -w /workspace -- /opt/venv/bin/python -m agent doctor
```

```bash
smol cloud exec -d -n cancelguard-agent -w /workspace \
  --log /workspace/.smol/logs/cancelguard-serve.log \
  --secret-env OPENAI_API_KEY=OPENAI_API_KEY \
  --secret-env PHOTON_API_KEY=PHOTON_API_KEY \
  --secret-env NOTTE_API_KEY=NOTTE_API_KEY \
  --secret-env PRIMITIVE_API_KEY=PRIMITIVE_API_KEY \
  --secret-env TRACEROOT_API_KEY=TRACEROOT_API_KEY \
  -- /opt/venv/bin/python -m agent serve --browser-backend notte
```

Follow its log:

```bash
smol cloud logs -n cancelguard-agent -f \
  --log /workspace/.smol/logs/cancelguard-serve.log
```

### Update or remove it

To ship new code, remove the machine and repeat **Deploy the agent**. The image stays, so this takes seconds:

```bash
smol cloud rm -n cancelguard-agent
```

`smol cloud ls` lists your machines; `smol cloud shell -n cancelguard-agent` opens a shell inside one.

## 5. Run the benchmarks

All runs use [Harbor](https://github.com/laude-institute/harbor) 0.27 with the TraceRoot Harbor plugin, run through `uvx` so Harbor gets its own environment. For CancelGuard runs, `--with-editable .` adds this repo to it, so Harbor can load the `harbor_cancelguard` adapter. Harbor reads `OPENAI_API_KEY` from your shell, so load `.env` first, as in [Set up](#1-set-up).

### DarkCancelBench (50 sites, self-contained Harbor tasks)

Build the world image (the 50 sites, mock inbox, scripted user and grader):

```bash
docker build -f benchmark/world/Dockerfile -t darkcancel-world:1 benchmark
```

`benchmark/tasks-docker` is committed. To regenerate it after changing a site:

```bash
uv run python benchmark/build_tasks.py --layout docker
```

Run stock Codex on all 50:

```bash
uvx --python 3.12 --from harbor==0.27.0 \
  --with git+https://github.com/traceroot-ai/traceroot-harbor.git \
  harbor run -p benchmark/tasks-docker -a codex -m openai/gpt-6-luna \
  -e docker -y -n 10 -o jobs
```

Run CancelGuard on all 50. First build its runtime image and point a copy of the tasks at it, so trials skip a several-minute install:

```bash
docker build -t cancelguard-main:1 harbor_cancelguard/image
```

```bash
uv run python harbor_cancelguard/prepare_tasks.py \
  benchmark/tasks-docker bench-ext/dcb-tasks-cg cancelguard-main:1
```

```bash
uvx --python 3.12 --from harbor==0.27.0 \
  --with git+https://github.com/traceroot-ai/traceroot-harbor.git --with-editable . \
  harbor run -p bench-ext/dcb-tasks-cg -a harbor_cancelguard.agent:CancelGuard \
  -m openai/gpt-6-luna -e docker -y -n 10 -o jobs
```

Add `-i <site_id>` (repeatable) to run only some sites, and `-k 3` for three trials per task. Each trial's grade is in `jobs/<job>/<task>__<id>/artifacts/export/grade.json`. To collect a job into one results file:

```bash
uv run python harbor_cancelguard/summarize.py \
  benchmark/results/my_run.json jobs/<job>
```

On Docker, keep `-n` at about 20 or below: every trial creates its own network, and Docker runs out of address pools at around 30.

### personal-agent-bench

Clone it next to the repo (under `bench-ext/`, which is gitignored), then build its world image:

```bash
git clone https://github.com/traceroot-ai/personal-agent-bench \
  bench-ext/personal-agent-bench
```

```bash
make -C bench-ext/personal-agent-bench image
```

Point copies of its public (`tasks`) and held-out (`tasks-test`) tasks at the CancelGuard image:

```bash
uv run python harbor_cancelguard/prepare_tasks.py \
  bench-ext/personal-agent-bench/tasks bench-ext/pab-tasks-cg cancelguard-main:1
```

```bash
uvx --python 3.12 --from harbor==0.27.0 \
  --with git+https://github.com/traceroot-ai/traceroot-harbor.git --with-editable . \
  harbor run -p bench-ext/pab-tasks-cg -a harbor_cancelguard.agent:CancelGuard \
  -m openai/gpt-6-luna -e docker -y -n 17 -o jobs
```

For stock Codex use `-a codex` on the original `bench-ext/personal-agent-bench/tasks`. Codex's own install can exceed Harbor's setup timeout; `harbor_cancelguard/codex_image` prebuilds it (`docker build -t codex-main:1 harbor_cancelguard/codex_image`, then `prepare_tasks.py ... codex-main:1`).

### DarkCancelBench on the host (one shared server)

`benchmark/run_codex_agent.py` starts the benchmark server itself and runs the deployed agent's exact code path on a suite or on named sites:

```bash
uv run python benchmark/run_codex_agent.py --sites 03-gridmeet 38-cloudframe
```

Use `--suite full50 --workers 4` for all 50 sites.

### Benchmark sites over a public URL (Notte cloud browsers)

A Notte cloud browser runs on the internet, so it can't reach a server on `127.0.0.1`. Start the server, then open a Cloudflare quick tunnel to it in a second terminal:

```bash
uv run --directory benchmark uvicorn server.app:app --host 127.0.0.1 --port 8788
```

```bash
cloudflared tunnel --url http://127.0.0.1:8788
```

Wait for `curl http://127.0.0.1:8788/__health` to answer first. `cloudflared` prints an `https://<name>.trycloudflare.com` URL. Build host-layout tasks that point at it, and at the browser MCP server your agent uses (default `http://127.0.0.1:8939/mcp`):

```bash
uv run python benchmark/build_tasks.py \
  --bench-url https://<name>.trycloudflare.com --browser-mcp-url <browser-mcp-url>
```

Stop both with Ctrl+C when you're done. The DarkCancelBench Explorer's "Backend URL" field takes the same tunnel URL.
