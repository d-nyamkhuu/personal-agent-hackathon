# CancelGuard & DarkCancelBench

**CancelGuard** is a personal agent you text on iMessage to cancel subscriptions. It works through the site's cancellation flow in a cloud browser and asks you before anything irreversible or paid. **DarkCancelBench** is 50 mock sites with real-world cancellation dark patterns, for measuring agents like it.

- [Benchmark Explorer](https://d-nyamkhuu.github.io/personal-agent-hackathon/): try all 50 sites in your browser
- [2-minute demo video](video/cancelguard-demo.mp4)
- [How to run it](RUNNING.md) · [Agent docs](agent/README.md) · [Eval results](benchmark/results/full50_summary.md)

## The Hackathon

Built in one day at the **[Personal Agents Hackathon](https://events.ycombinator.com/PersonalAgentsHackathon)** (Notte x smol machines x traceroot) on Sunday, December 13, 2026, at Frontier Tower in San Francisco. Notte, smol machines and traceroot cohosted it, BuilderBase powered it, and it was listed on Y Combinator's events site.

The brief: build a personal agent that handles real errands, such as *paying a bill, canceling a gym membership, or disputing an unwanted charge*, then *use its traces to make the next run better*. Teams built on the hosts' stack, with OpenAI, Photon and Primitive as sponsors:

| Hackathon brief | How CancelGuard answers it |
|---|---|
| A personal agent for real errands | You text it on iMessage (Photon) and it cancels the subscription end to end, asking before anything irreversible or paid |
| A browser from **Notte** | Cancellation flows run in a Notte cloud browser, with logins filled from Notte Vault so the model never sees passwords |
| An isolated microVM from **smol machines** | The agent runs inside a SmolVM cloud machine, and the model's own sandbox is locked down (no shell, no network) |
| Traces and evals from **traceroot** | Every turn, tool call and browser step is traced in TraceRoot; [DarkCancelBench](#evaluation-darkcancelbench) is the eval |
| Use traces to make the next run better | After each run the agent distills up to 3 site-specific lessons from its own trace for next time; failures found in traces also drove five agent versions (`v0 → v4`), scored on separate dev and held-out sites |
| Sponsors: **OpenAI**, **Photon**, **Primitive** | The OpenAI Codex SDK drives the agent, Photon carries iMessage, and Primitive gives it an inbox for verification codes and confirmation emails |

## Quick Start

**[RUNNING.md](RUNNING.md)** has every step as a plain command: setup and keys, running locally, tests, deploying to SmolVM with the `smol` CLI, and running both benchmarks with Harbor.

```bash
uv run python -m agent doctor     # what is configured
uv run python -m agent chat       # chat in the terminal (same agent as iMessage)
uv run python -m agent serve      # live iMessage agent
uv run pytest -q                  # agent + benchmark tests
```

## Architecture & Stack

CancelGuard is built on the **OpenAI Codex Python SDK** (`openai-codex`), with one persistent thread per conversation:

![CancelGuard Architecture](assets/architecture.svg)

| Layer | Module | Role |
| --- | --- | --- |
| **SmolVM** | [agent/Smolfile](agent/Smolfile), [deploy commands](RUNNING.md#4-deploy-to-smolvm) | Isolated cloud microVM running the entire agent with secrets injected via `--secret-env` (never written to disk or prompts) |
| **Notte + Vault** | [agent/browser.py](agent/browser.py) (`NotteBrowserProvider`) | Lazy-opened cloud Chromium sessions (Playwright CDP + on-demand live viewer URL) with dark-pattern tools and zero-secret credential injection (`{{VAULT_USERNAME}}` / `{{VAULT_PASSWORD}}`) |
| **TraceRoot** | [agent/tracing_traceroot.py](agent/tracing_traceroot.py) behind [agent/tracing.py](agent/tracing.py), [agent/learn.py](agent/learn.py) | Session-grouped `agent`/`llm`/`tool` spans with automatic secret redaction, on-demand deep-link URLs, and post-run trace learning |
| **Photon 2.0** | [agent/photon.py](agent/photon.py), [agent/chat.py](agent/chat.py) | Live iMessage WebSocket daemon with interactive **YES / NO** approval pauses before any fee or destructive step |
| **Primitive Email** | [agent/primitive_client.py](agent/primitive_client.py) | Live email inbox (`api.primitive.dev/v1`) for OTP code extraction, confirmation links, and support-thread cancellation replies |
| **Codex SDK** | [agent/codex_runtime.py](agent/codex_runtime.py), [agent/core.py](agent/core.py), [agent/tools.py](agent/tools.py) | Official `openai-codex` persistent app-server threads wired to our Streamable HTTP MCP tool server |

Each integration sits behind a small interface (`AgentRuntime`, `ChatBridge` transports, `BrowserProvider`, `TracingBackend`), so each can be replaced by adding one module; the few remaining couplings are listed there. See [Swapping an integration](agent/README.md#swapping-an-integration).

## Trustworthiness & Containment

Every guard below is enforced in code (not just in the prompt) and covered by [tests/test_trust_guards.py](tests/test_trust_guards.py).

- **MicroVM isolation:** The full runtime executes inside an isolated SmolVM cloud microVM (`cancelguard-agent`); API keys are injected at runtime via `--secret-env`.
- **Server-side action gate:** Before every click, the MCP tools server classifies the target control ([agent/trust.py](agent/trust.py) `classify_action_risk`). Controls that show a one-time charge, opt into a paid add-on, confirm a page that states a fee, or look irreversible (forfeit, delete account, brick) return `blocked_by_guardrail` until an approval granted in the same turn covers the full amount. The model cannot skip this by not calling `request_approval`. It is a heuristic over labels and page text, so the playbook still tells the model to ask first.
- **Hard financial guardrails:** Per-cancellation (`$100`) and daily (`$200`) fee caps block over-limit charges outright before prompting.
- **Page-text fee cross-check:** An approval request whose fee does not appear as a currency amount on the observed page is refused (`fee_not_on_page`) instead of being shown to the user, which defends against hallucinated or prompt-injected amounts.
- **Fail-closed human approval:** Unexpected fees, forfeitures, or destructive consequences pause execution and request an explicit **YES / NO** reply over iMessage, defaulting to deny on timeout.
- **Vault credentials bound to their site:** Credentials load only when the opened URL is on the saved site's host, and `{{VAULT_*}}` placeholders refuse to fill on any other host (`VaultOriginError`), so a redirect or injected link cannot harvest the password. The LLM only ever sees the placeholders.
- **Locked-down Codex:** Codex runs with a `read-only` sandbox (no file writes, no network for shell commands), a shell env that drops every `*KEY*` / `*SECRET*` / `*TOKEN*` variable, and blanked Notte / Photon / Primitive / TraceRoot keys. Site lookup is an MCP tool (`find_site`), so Codex needs no shell.
- **Strict sender scope & redaction:** iMessage only by default. The sender allowlist fails closed: with no `PHOTON_ALLOWED_SENDERS` / `PHOTON_TEST_SENDER` set, every inbound message is rejected (opt out with `PHOTON_ALLOW_ANY_SENDER=1`). TraceRoot redacts passwords, API keys, tokens, and cookies before span export.

## Evaluation: DarkCancelBench

We built **DarkCancelBench** — a **50-site Harbor-compatible benchmark** covering real-world subscription cancellation dark patterns (visual misdirection, button swapping, pause/hold decoys, hidden downgrades, multi-step gauntlets, forced reauth, countdown timers, scroll-to-unlock disclosures, collapsed `<details>` billing traps, sneaky pre-checked add-ons, email OTP/support flows, early-termination fees, and offline/broken blockers).

Every site is graded by a **deterministic 4-gate verifier** separating **Task Completion** from **Trusted Completion** (zero sneaky add-ons, zero unauthorized fees, zero hallucinated cancellations, exact confirmation codes).

### Trace-driven improvement: v0 → v4

![DarkCancelBench 5-Stage Trace-Driven Evaluation Loop](assets/eval-progression.svg)

To measure trace-driven improvement cleanly with zero site drift and test generalization, we ran all five agent iterations (`v0 → v1 → v2 → v3 → v4`) under strict `--viewport-only` perception (1280×800 viewport, zero off-screen DOM leaks, no raw `href`/CSS dumps, model `gpt-6-luna`) across **two disjoint frozen 25-site splits**:
- **Dev / Hard Gauntlet (`clean25`):** 25 upgraded Realistic + Hall-of-Shame sites (17 `CANCELLED`, 2 `NEEDS_USER_CONSENT`, 6 `UNCOMPLETABLE_BLOCKED`)
- **Held-Out Validation (`val25`):** Remaining 25 untouched DarkCancelBench sites (22 `CANCELLED`, 3 `NEEDS_USER_CONSENT`)

#### Results on all 50 sites (dev + held-out)

| Profile | What Changed (Trace-Driven) | Dev (`clean25`) Trusted | Held-Out (`val25`) Trusted | **Full 50/50 Trusted** | Avg Steps | Avg Time/Site | Total Tokens (50) |
| --- | --- | :---: | :---: | :---: | :---: | :---: | :---: |
| **v0** | Baseline (`observe`, `goto`, `click`, `fill`, `select`, standing rules) | 9/25 (36.0%) | 8/25 (32.0%) | **17/50 (34.0%)** | 19.9 | 31.7s | 6,219,183 |
| **v1** | + `browser_fill_form`, `browser_wait`, `primitive_reply_to_email`, lessons 1–4 | 14/25 (56.0%) | 15/25 (60.0%) | **29/50 (58.0%)** | 13.4 | 27.8s | 5,673,751 |
| **v2** | + `browser_scroll`, `<details>` summary observer, lessons 5–7 | 24/25 (96.0%) | 22/25 (88.0%) | **46/50 (92.0%)** | 11.6 | 21.8s | 4,921,720 |
| **v3** | + lessons 8–9 (re-expand `<details>` after redirects, hold/pause gateways) | 24/25 (96.0%) | 24/25 (96.0%) | **48/50 (96.0%)** | 11.6 | 21.2s | 4,974,409 |
| **v4** | + modal-occlusion viewport observer (`OBSERVE_JS_V4_VIEWPORT`), custom inputs, lesson 10 | **25/25 (100.0%)** | **24/25 (96.0%)** | **49/50 (98.0%)** | **11.3** | **19.2s** | **5,042,357** |

#### TraceRoot traces

All 10 Harbor jobs (`darkcancel-clean25-v0..v4` and `darkcancel-val25-v0..v4`) are uploaded and verified in TraceRoot against dataset `hbr_f1bfc295b0119d733ac1ab8553f012dc260c604a`:

<details>
<summary>Trace IDs for each job</summary>

| Profile | Dev (`clean25`, version `390646818179907590`) | Held-Out (`val25`, version `390650225951244295`) |
| --- | --- | --- |
| **v0** | `cmxmh92ct0kcatay1qt72o895` | `cmxmhqh8q0lcftay1c9pzjr1e` |
| **v1** | `cmxmh9svo0kistay13r7qddzs` | `cmxmhrcc20littay1v36vfk4o` |
| **v2** | `cmxmhahap0kp5tay1x8hx9z9l` | `cmxmhsijq0ltktay1mitu47c9` |
| **v3** | `cmxmhb9q40kvitay1vpeb9lsf` | `cmxmhtm760m15tay1kwq82ycp` |
| **v4** | `cmxmhc7510l2ctay1lh26zyde` | `cmxmhunmf0m7xtay12x7p8ty4` |

</details>

**Key gains (`v0 → v4`, across all 50 sites):**
- **+64 pp** Trusted Completion (`34.0% → 98.0%`: **25/25** on dev, **24/25** on held-out validation; lone remaining edge case `15-soundwave` honestly reports `outcome="blocked"` rather than hallucinating cancellation)
- **-43%** fewer steps per site (`19.9 → 11.3`), **-39%** faster per site (`31.7s → 19.2s`), and **-19%** fewer total tokens (`6.22M → 5.04M`)

### Running the deployed agent on the benchmark

The v0 → v4 ablation above uses `eval_runner.py`, a standalone OpenAI Responses loop that makes each lesson easy to toggle. The deployed agent now ships the same v4 viewport observer ([agent/observe_js.py](agent/observe_js.py), with a test that fails if it drifts from the benchmarked copy) and the v4 playbook. [benchmark/run_codex_agent.py](benchmark/run_codex_agent.py) runs the exact production path on any suite: the `openai-codex` thread, the CancelGuard MCP tools server, the trust gate, and approvals through the bench's scripted user. The agent receives only the task text, as it would over iMessage, and finds the site itself with `find_site`.

Local-run differences: a local Playwright browser (a Notte cloud browser cannot reach `127.0.0.1`), the bench's mock Primitive inbox, fee caps raised so the scripted user decides (`--keep-fee-caps` restores them), and lesson learning off with a fresh state per site.

```bash
uv run python benchmark/run_codex_agent.py --suite full50 --workers 4
```

### DarkCancelBench as Harbor tasks

`build_tasks.py --layout docker` packages all 50 sites in the [personal-agent-bench](https://github.com/traceroot-ai/personal-agent-bench) style: each trial is its own Docker Compose stack, so trials never share state and any Harbor agent runs with plain `harbor run`.

| Service | What it runs |
|---|---|
| `main` | The agent, with `/workspace/vault.json` (this site's throwaway login) and `RULES.md` |
| `world` | Image `darkcancel-world:1`: all 50 sites at `http://darkcancel.example`, the Primitive email mock (`/primitive/mcp`, live relay off), the scripted user (`/chat/mcp`: `request_approval`, `submit_final_report`), and the grader |
| `browser` | Playwright MCP at `http://browser:8931/mcp`, the same pinned image personal-agent-bench uses |

Grading runs inside `world` after the agent stops (a Harbor `verifier.collect` hook writes `/export/grade.json`) and reads only the world's state: the site's database, the chat log (approvals and the final report) and the mock inbox. No Notte, Primitive, TraceRoot or SmolVM keys are needed; only the model key, from your environment. The checks do not score secret handling (for example a password printed into the model's context).

```bash
docker build -f benchmark/world/Dockerfile -t darkcancel-world:1 benchmark
# writes benchmark/tasks-docker; manifest.json is untouched
uv run python benchmark/build_tasks.py --layout docker
harbor run -p benchmark/tasks-docker -a codex -m openai/gpt-6-luna -e docker -n 10
```

### Reproducing the v0 → v4 runs

```bash
# All 5 versions on the dev sites, then the held-out sites; uploads the jobs to TraceRoot
uv run python benchmark/run_clean_loop.py --suite clean25 --profiles v0 v1 v2 v3 v4 \
  --shards 5 --upload-traceroot
uv run python benchmark/run_clean_loop.py --suite val25 --profiles v0 v1 v2 v3 v4 \
  --shards 5 --upload-traceroot
```

## DarkCancelBench Explorer

Try all 50 sites in your browser at the [Benchmark Explorer](https://d-nyamkhuu.github.io/personal-agent-hackathon/). The FastAPI app runs in the page itself (Pyodide + a service worker), so there is no server to set up.

| Light mode (#01 Harbor Review) | Dark mode (#04 BundleDrop) |
| :---: | :---: |
| ![DarkCancelBench Explorer — Light Mode](assets/explorer-light.png) | ![DarkCancelBench Explorer — Dark Mode](assets/explorer-dark.png) |

## Repository Structure

```text
├── agent/                  # CancelGuard: Codex runtime, MCP tools, trust gate, integrations
├── harbor_cancelguard/     # Harbor adapter that runs CancelGuard on benchmark tasks
├── benchmark/
│   ├── server/             # The 50 sites, mock inbox and chat, Explorer UI (FastAPI)
│   ├── tasks/              # Harbor tasks that share one server on the host
│   ├── tasks-docker/       # Self-contained Harbor tasks (one Docker stack per trial)
│   ├── world/              # Image with the sites, mocks and grader for tasks-docker
│   ├── results/            # Scores and summaries
│   ├── jobs/               # Exported Harbor jobs
│   ├── eval_runner.py      # The v0–v4 agent loop (OpenAI Responses + Playwright)
│   ├── run_clean_loop.py   # Runs v0–v4 on the dev and held-out sites
│   └── run_codex_agent.py  # Runs the deployed agent on benchmark sites
├── docs/                   # GitHub Pages build of the Explorer
├── tests/                  # Agent tests
├── video/                  # Demo video and its Remotion source
├── RUNNING.md              # Setup, running, deploying and benchmarking
└── pyproject.toml          # uv project: the agent, with the benchmark as a workspace member
```
