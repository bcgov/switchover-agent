# AGENTS.md

Guidance for AI agents and contributors working in this repo. Keep it short; update it when conventions change.

## What this is

Switchover Agent: a Python service that, alongside an F5 GSLB, manages failover of a Patroni Postgres cluster (and Keycloak/Kong) between the `gold` and `golddr` data centres. It runs on both the active and passive sites and they coordinate over a secure websocket. See `README.md` for the full domain description and deployment details.

## Architecture (the mental model)

- The app is a set of **independent processes** spawned from `src/main.py` via `multiprocessing.Process`, plus a FastAPI process on port 8000 (`/health`, `/metrics` and manual operation endpoints). Which processes start is controlled by the `PROCESS_LIST` env var (see `is_enabled.py`). The code default leaves out `kube_watch`, `tekton_watch` and `patroni_worker`; api-serv-infra (`app-bcgov-switchover.tf`) and `docker-compose.yml` set all nine.
- Every watcher/worker pushes events onto a single **`logic_q` queue**. `Logic.handler` in `src/logic.py` is the single consumer and the brain. Events: `switchover_state` (the state configmap, from `kube_watch` in `clients/kube.py`), `kube_stream` (Tekton PipelineRuns, from `tekton_watch` in `clients/kube_stream.py`), `patroni`, `dns`, `peer` (connection state from `peer_client`), `from_peer` (messages from the other site's agent) and `tick`.
- Transitions live in `src/transitions/` (`initiate_*`, `shared.py`, `wait_for.py`). External I/O is isolated in `src/clients/` (`kube`, `kube_stream`, `tekton`, `patroni`, `dns`, `maintenance`, `keycloak`, `tick`). `clients/prom.py` is an unused dummy; metrics are served by the FastAPI process through the Prometheus multiprocess collector.
- Config is **env-var driven**, centralized in `src/config.py`. Don't read `os.environ` ad hoc in new code; add to `config.py`.
- Pipeline retry behaviour is configurable via `PIPELINE_RETRY_INTERVAL_SECONDS` (default 30, post-failure backoff), `PIPELINE_ATTEMPT_TIMEOUT_SECONDS` (default 360, per-attempt hang timeout), `PIPELINE_MAX_RETRIES` (default 2), and `PIPELINE_RETRY_TOTAL_CAP_SECONDS` (default 900). Failed or timed-out pipelines are automatically retried up to the configured count; after the cap, no new attempts start but any in-flight run finishes. A failed transition (all retries exhausted) keeps maintenance on and emits a dedicated metric. api-serv-infra sets none of the `PIPELINE_*` or `DNS_*` variables, so the defaults apply in every environment.
- `dns_watch` only sends a `dns` event once a change has lasted `DNS_CONFIRM_SECONDS` (default 6, polled every `DNS_POLL_INTERVAL_SECONDS`, default 2) and the last two lookups agree on it, via `DnsDebouncer` in `clients/dns.py`. In active-passive both sites run the health-api (2 replicas), so when Gold fails its health check the GSLB answers with the passive IP; the active site's logic still treats `error` as "not Gold", which is why a resolver blip must be debounced. `detection_bound_seconds()` is the worst case from a sustained change to the logic (8s with fast lookups / 14s when every lookup waits 5s for the resolver, with the defaults); keep it in mind when changing defaults, and per-environment values can be longer. Don't add a lookup timeout shorter than the resolver's: it turns slow but correct answers into `error`. `switchover_dns_debounce_total{outcome=initial|confirmed|recovered}` records how each change ended.

### Pipeline / Tekton tracking and retry

- A transition triggers a Tekton build (`trigger_tekton_build`) and records the in-flight run via `Logic.set_pipeline()`, which sets both `Logic.pipeline = {event_id, start_ts, maintenance, name, cancelling}` and `Logic.retry_state = {event_id, transition_started_ts, attempts_made, retry_at, maintenance, release}`.
- `tekton_watch` feeds `PipelineRun` events into the inline PipelineRun branch of `Logic.handler()`, which matches on `triggers.tekton.dev/triggers-eventid`.
- On a tracked terminal state:
  - **Success** (`Completed`/`Succeeded`): normal maintenance handling, clear pipeline/retry state.
  - **Failure** (`Failed`/`Cancelled`/`PipelineRunCancelled`): schedule a fast retry (`retry_at = now + interval`) if attempts remain and the cap (from first attempt start) has not elapsed; otherwise call `_declare_transition_failed()`.
- Retries are driven by `tick` events (30s heartbeat from `clients/tick.py`). `_maybe_retry()` cancels hung runs past `PIPELINE_ATTEMPT_TIMEOUT_SECONDS` (patch `CancelledRunFinally`), then fires `retry_deploy()` when `retry_at` is due; re-triggers Tekton only (no full transition side-effects).
- Cap behaviour: stop starting new attempts after `PIPELINE_RETRY_TOTAL_CAP_SECONDS`; any in-flight run may finish. Declare failed when retries exhausted or cap elapsed with no success/in-flight attempt.
- `release` on retry/failed metrics comes from Tekton param `release-namespace` (updated on PipelineRun events), seeded from `config.solution_namespace` (`KUBE_NAMESPACE`) at first trigger.
- **Untracked success** (`_on_untracked_env_success`): after a failed transition, any `Completed`/`Succeeded` PipelineRun whose `release-namespace` is `KUBE_NAMESPACE` clears the failure and applies the transition's maintenance setting (usually maintenance off). This is how a manual re-run recovers a failed transition. Caveat: the PipelineRun watch restarts every 600s and replays existing runs as `ADDED`, so a run that finished *before* the failure also triggers it (seen in dev on 2026-12-01).

**Metrics** (class attrs on `Logic`):

| Metric | Labels | Notes |
| --- | --- | --- |
| `switchover_pipeline` | `release`, `state` | Incremented for MODIFIED events matching `retry_state.event_id` (excludes untracked runs; may count duplicate watch events; terminal success often not counted). `state="Timeout"` on agent-initiated hang cancel, `state="Retry"` when a retry fires. |
| `switchover_transition_failed` | `release` | Counter; incremented **once** per failed transition — use for alerting |
| `switchover_transition` | `release` | Gauge; `3` = failed, `0` = success/cleared — per-release status |
| `switchover_logic_gauge` | `resource` | Legacy aggregate; `transition` = `0` idle, `1` in progress, `3` failed (no `release` label) |
| `switchover_logic` | `resource`, `state` | General logic events |

Other metrics: `switchover_dns` (`ip`, every lookup result), `switchover_dns_debounce` (`outcome`, `result`; see above), `switchover_maintenance` (gauge, `transitions/shared.py`; written to a state file and published by the metrics process), `switchover_patroni` (`clients/patroni.py`) and `switchover_peer` (`peers/client.py`).

**Structure** (for tests): retry logic lives in `_on_pipeline_success/failure`, `_declare_transition_failed`, `_maybe_retry`, `_fire_retry`. Tests call those directly (with the same event_id guard the handler uses); inject a fake clock via `logic._now_fn`.

## Build / run / dev

- Python managed by **Poetry**; deps in `pyproject.toml`. Containerized via `Dockerfile` (agent) and `Dockerfile.mock` (mock).
- Local run: `poetry install` then `poetry run python src/main.py` (needs the full env-var set — see `README.md`).
- Full local stack: `docker compose build && docker compose up` (two agents + two mocks).

## Testing (read before changing behavior)

Current reality:

- **Unit tests** in `tests/` (pytest, `pytest.ini` sets `testpaths`): `test_pipeline_retry.py` feeds crafted PipelineRun/tick events into `Logic` with a fake clock and asserts retry scheduling, bounds, cap and metrics; `test_untracked_env_success.py` covers recovery by an untracked run; `test_dns_debounce.py` DNS confirmation and lookups; `test_maintenance_gauge.py` the maintenance state file; `test_tekton_signature.py` the webhook signatures. Run: `pytest tests/` on Python 3.11+ (`logic.py` uses `datetime.UTC` and `Any | None` at runtime; the image is `python:3.11-alpine`, although `pyproject.toml` still says `^3.7`). CI does not run pytest.
- `src/tests/*.json` are stale Patroni fixtures, not loaded by any code.
- The de-facto integration harness is **`docker-compose` + the FastAPI mock** in `mock/`, which emulates k8s/Tekton/Patroni/DNS/maintenance APIs from canned JSON in `mock/data/`.
- Manual integration flow: bring up the stack, drive transitions with `curl .../phase/<name>` and `.../initiate/<event>` (see `README.md`), then inspect `GET /activity`.
- `local/bin/cycle-through-transitions.sh` is a **snapshot test**: it runs the transition cycle and `diff`s the captured activity log against `local/baseline/activity_{a,p}.json`. This test is run in CI via `.github/workflows/test.yml` on pushes to `dev` (not on pull requests).
- `local/bin/retry-scenario-golddr-primary.sh`, `retry-scenario-golddr-primary-exhaust.sh` and `retry-scenario-golddr-primary-recovery.sh` exercise the retry paths manually (use `--fresh` for a clean stack).

Mock retry support (added):

- `mock/data/k8s/pipelineruns-failed.json` — failed terminal PipelineRun fixture.
- `PUT /tekton/mode/{normal|fail-then-succeed|always-fail|hang}` — control failure simulation; `fail_count` query param for fail-then-succeed.

Remaining gaps:

- No mock hook yet for untracked ("Track none") MODIFIED PipelineRun events (AC #3 follow-up).
- Snapshot/CI path does not exercise retry/failure scenarios by default.

## Conventions

- Match the existing style; this is a small, pragmatic codebase. Logging via the stdlib `logging` module with module-level `logger`.
- Do not add narration comments that restate the code. Comment only non-obvious intent/constraints.
- New external calls go in `src/clients/`; new env/config in `src/config.py`.

## Workflow

- Larger changes are planned with **OpenSpec** in `openspec/` (`specs/pipeline-retry/` and the archived `changes/archive/2026-06-30-retry-failed-pipelines/`). The OpenSpec tooling (`/opsx-*` commands, skills) is not in this repo; install it locally if you use it.
