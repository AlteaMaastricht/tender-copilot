# Plan: deployment on one OVH VPS

Status: plan, 7 Dec 2026. Nothing in this file is built. Written for an implementer who follows it step by step. Every design choice is either made here or listed under "Open decisions" with a recommendation. Written by the decider (Arthur-proxy, Opus) for queue entry 15. Arthur approved the scope: one VPS (OVH, APD24; first written for Hetzner), Docker compose, Postgres, a BGE-M3 embeddings index, HTTPS via Caddy, secrets from `.env`, the daily job started by cron, and backups. No code is written in entry 15.

**Amendment, 14 Dec 2026 (APD24, Arthur).** The target is the OVH VPS at 162.19.229.149 (`tenders.02one.work`, APD23). Where this plan names Hetzner, a `deploy` user or `infra/compose.prod.yml`, read this instead:

- **Provider.** OVH, not Hetzner. Provider-console items (firewall, automated backups, web console) are OVH's equivalents, and Arthur checks what the plan offers.
- **Compose.** One file, the root `docker-compose.yml`. It already holds `db`, `api`, `app` (Streamlit) and `caddy`. Only `caddy` publishes ports (80 and 443). `db`, `api` and `app` publish none, so there is no 127.0.0.1 binding and no production override file. Deploy commands use plain `docker compose`, with no `-f infra/compose.prod.yml`.
- **SSH.** Deploys go over SSH as `ubuntu` through the `tender-ovh` alias in Arthur's SSH config, which holds host, user and key. DEPLOY_HOST, DEPLOY_SSH_KEY and DEPLOY_DOMAIN are not used; the hostname is passed to `deploy.sh` as `--domain`. A separate `deploy` user, `lock-root` and the sshd changes are deferred until after the first deploy (open item below).
- **Caddyfile.** The site address `tenders.02one.work` and the upstream `app:8501` are written in `infra/Caddyfile`. Only `BASIC_AUTH_USER` and `BASIC_AUTH_HASH` come from the VM `.env`.
- **Still open from this amendment.** Add `ubuntu` to the `docker` group if it is not in it. Pin `caddy` and `pgvector` by digest. Add `mem_limit` values to the root compose. Add the CI `docker compose config -q` and `caddy validate` checks. Create the `deploy` user later (hardening).

The scope comes from `ARCHITECTURE.md` 2.2 (daily job, 06:00 Amsterdam), 2.8 (privacy and retention), 2.9 (deployment); `database.md` B10 (worker service, migrate on start, Dockerfile from `uv.lock`, `infra/backup.sh`); `search.md` S0, S4, S8 and S9 (BGE-M3, snapshot index, hybrid compared with lexical); `pipeline.md` P14 (`jobs/daily.py` `main`, `DAILY_STAGE2_CAP_USD`); and queue entry 18 ("Deployment and hybrid search").

Read first: `CLAUDE.md`; `docs/ARCHITECTURE.md` 2.2, 2.8, 2.9; `docs/DECISIONS.md` (SD2 and its amendment, SD3, SD7, DD1, DD10, Q12, Q14, Q16, Q18, APD7, APD8); `docs/plans/database.md` B2, B9, B10; `docs/plans/search.md` S0, S4, S8, S9; `docs/plans/pipeline.md` P14; `docs/BUILD_QUEUE.md` entries 12, 13, 16 and 18.

## 0. Scope and what already exists

| Part | File | Status today |
|---|---|---|
| App image | `Dockerfile` | Exists: `python:3.12-slim`, `pip install .` (not from `uv.lock`), uvicorn health only, no `prompts/`, `kb/` or `COMPANY.md` |
| Build context filter | `.dockerignore` | Exists: excludes `.env`, `.env.*`, `data`, `docs`, `.git`, `tests`, `scripts` (so `docs/COMPANY.md` is excluded too) |
| Compose | `docker-compose.yml` | `db` (`pgvector/pgvector:pg16`, port 5432 published on every interface, default password `tender`) and `app` (uvicorn on 8000, published on every interface) |
| Health API | `app/main.py` | FastAPI `/health` |
| Embedders | `rag/embed.py` | Built (S0): BGE-M3 pinned at revision `5617a9f6…`, `allow_download=False`, `python -m rag.embed --download bge-m3` |
| Embedding stack | `pyproject.toml` extra `embed` | sentence-transformers 6.2.0, torch 2.14.1 (CPU index), transformers 5.22.0, huggingface-hub 2.4.0. `uv.lock` has CPU torch wheels for manylinux x86_64 and aarch64 |
| Retrieval eval | `evals/run.py`, `rag/snapshot_index.py` | Built (S4). Runs hybrid and vector_only when an embedder loads, lexical otherwise (SD2 amendment, SD7). Results are named `<date>_<commit>.json`, with the commit from `git rev-parse` ("nogit" in a container) |
| Daily job | `jobs/daily.py` | Missing (pipeline.md P13–P14, queue 13) |
| Migrations | `db/migrate.py` | Missing (database.md B2, queue 12) |
| Streamlit UI | `app/` | Missing (queue 16, `docs/plans/ui.md`) |
| `infra/` | — | Empty |
| CI | `.github/workflows/ci.yml` | ruff and pytest with a Postgres service container. No image build |

Not covered here: the UI itself (`ui.md`), the HubSpot client (`crm.md`), the daily job's steps (`pipeline.md`, `documents.md`, `search.md` S6–S8), and choosing between embedding models (search.md SD4).

### Which steps need which entries

| Step | Needs |
|---|---|
| V0–V4 (files and local tests) | Nothing beyond entry 15. V1 calls `python -m db.migrate`, which entry 12 (B2) builds; the V1 tests stub it |
| V5 (first deploy) | Entry 12 done (B2 migrations), the `tender-ovh` SSH alias, and Arthur's prerequisites (V5) |
| V6 (BGE-M3 index, hybrid compared with lexical) | V5. Retrieval labels (entry 8, `retrieval.jsonl` committed) |
| V7 (backups live, restore drill) | V5 |
| V8 (Streamlit behind Caddy) | Entry 16 done |
| V9 (daily job by cron) | Entry 13 done (P14, B4–B6, S6–S8), plus Arthur's daily caps in a queue entry (DV9) |

Entry 18 builds V0–V7. It also builds V8 and V9 when their entries are done and approved; otherwise they move to a later queue entry.

### Fixed rules for every step

1. **No secrets in images, logs, git, command lines or the build context.** `.dockerignore` excludes `.env*` and `data/`. No `ARG` or `ENV` carries a key. Scripts never `source .env`, never `set -x`, and never echo a value. A test plants canary values and checks they appear in no output.
2. **Keys only from `.env` on the VM.** Arthur writes `/srv/tender-copilot/shared/.env` on the VM himself (DV3). Compose passes it to containers through `env_file`. The loop never reads, writes, copies or prints any `.env`, local or remote. There is no exception: `infra/deploy.sh` reads no `.env`. It takes the hostname as a required argument (`--domain tenders.02one.work`), and the SSH alias `tender-ovh` replaces DEPLOY_HOST and DEPLOY_SSH_KEY (APD24). Checks report variable names, never values.
3. **No push from the loop.** Commits only as in CLAUDE.md. No images are pushed to any registry (DV2). CI image builds run only when Arthur pushes.
4. **Only Caddy faces the internet.** Caddy publishes 80 and 443. Every other port is either internal to the compose network or bound to `127.0.0.1`. Docker-published ports bypass a host firewall such as ufw, so this rule is the real control and the Hetzner firewall is a second layer.
5. **Everything is pinned.** Base images are pinned by exact tag and `@sha256` digest. Python packages come from `uv.lock` (`uv sync --frozen`). The model is pinned by revision and never downloaded at container start (`allow_download=False`). Only the explicit V6 command downloads it.
6. **Frozen data stays frozen.** `data/raw/` and `data/snapshot/` on the Mac are only read (rsync source). The VM copy of the snapshot is mounted read-only.
7. **VM steps are gated.** V5–V9 start only when `ssh tender-ovh` works and Arthur has confirmed his prerequisites (V5). Entry 18a is a hard stop that Arthur runs; the loop never does. Every VM command is idempotent. BUILD_LOG records what ran, without values.
8. **No model calls in V0–V8.** The retrieval eval makes none (SD7). V9 spends only within an explicit queue approval.
9. **Done means**, for every step: `make test` passes, `make lint` is clean, and for VM steps the listed acceptance checks pass and are recorded in BUILD_LOG.

## 1. Dependencies to approve

Python packages (released at least 14 days ago; dates are PyPI upload dates, checked 7 Dec 2026):

| Package | Version | Released | Licence | Needed for |
|---|---|---|---|---|
| uv (in the image's build stage only, installed from PyPI) | 0.13.6 (same as the Mac) | 27 Oct 2026 | MIT OR Apache-2.0 | `uv sync --frozen` from `uv.lock` in the Dockerfile (B10). Not a project dependency |
| pyyaml (dev extra) | 6.0.3 | 25 Sep 2025 | MIT | V1–V2 tests parse the compose files. It is already in `uv.lock` (pulled in by the embed stack), so the lock changes only its marker lines and no version changes |

Container images. Each is pinned to an exact patch tag plus its digest. The builder picks the newest patch tag published at least 14 days before the step and records tag, digest and date in DECISIONS.md. To read tags and digests, the builder may make read-only, anonymous GETs to Docker Hub (`hub.docker.com`, `registry-1.docker.io`), which the project already uses through CI and compose.

| Image | Pin form | Licence | Needed for |
|---|---|---|---|
| `python` | `3.12.<patch>-slim-trixie@sha256:…` | PSF (Python). Debian packages under their own licences | Base of `app` and `worker` (already used, unpinned). Debian 13: bookworm's regular security support ended in 2026 |
| `pgvector/pgvector` | `0.8.<x>-pg16@sha256:…` | PostgreSQL Licence (Postgres and pgvector) | `db` (already used, unpinned) |
| `caddy` | `2.<x>.<y>-alpine@sha256:…` | Apache-2.0 | HTTPS, certificates, basic auth (new) |

VM packages from the Ubuntu 24.04 archive (operating system, not project code): `docker.io` and `docker-compose-v2` (Apache-2.0). V5 needs Compose 2.24 or newer. If the archive version is older, stop and ask: Docker's own apt repository is a new host.

LibreOffice (`libreoffice-writer-nogui`, Debian package, MPL-2.0) goes into the `worker` image only when documents.md D5 (legacy DOC conversion) is built in entry 13. It is approved for that, and added in V9. It runs as a separate binary through a subprocess and is not linked into the code.

BGE-M3 weights (`BAAI/bge-m3`, MIT, about 2.3 GB) are downloaded once on the VM from Hugging Face (a host already used in S0) at the pinned revision.

Considered, not recommended:

| Item | Why not |
|---|---|
| GHCR (or another registry) | Needs a registry token on the VM (a new credential) and a push path. DV2 |
| supercronic / cron in a container | One more binary. Host cron is what ARCHITECTURE 2.9 says. DV5 |
| fail2ban | GPL-2.0, and of little value once SSH is key-only. DV6 |
| ufw rules | Docker-published ports bypass them. a provider firewall plus rule 4 instead. DV6 |
| Provider storage box, S3, Backblaze | A new account and credential. DV4 |
| Streamlit OIDC login, Cloudflare Access, Tailscale | A new identity-provider account. DV7 |
| Watchtower or auto-pulled images | Unpinned updates. They need a registry |

## 2. Open decisions for Arthur

| # | Question | Recommendation | Consequence of each option | Step |
|---|---|---|---|---|
| DV1 | VM size and type for BGE-M3 on CPU, Postgres, Streamlit and the job | The OVH VPS at 162.19.229.149 (APD24). Aim for at least **4 vCPU / 8 GB RAM / 80 GB disk**, Ubuntu 24.04 LTS; Arthur checks the actual plan in V5 and records it. Plus a 4 GB swap file. Resize to 16 GB if V6 measures more than 6 GB peak for the worker | **4/8 x86:** BGE-M3 needs about 2.3 GB of weights plus activations (expected 3–5 GB peak with batches of 16; measured in V6), Postgres about 0.5 GB, Streamlit about 0.3 GB. It matches the x86 CI runner and the locked x86 torch wheel. **2/4:** cheapest, but likely OOM while embedding and slow image builds. **8/16:** about twice the cost, faster indexing; not needed for about 20 tenders a day. **ARM (CAX):** cheaper per core; the aarch64 torch wheel is in the lock but never tested here | V5, V6 |
| DV2 | Image registry: push to GHCR from CI, or build on the VM? | **Build on the VM** from `git archive` of a committed SHA, sent over SSH (`infra/deploy.sh`). CI also builds both image targets as a check (no push, `permissions: contents: read`). The image carries `org.opencontainers.image.revision` and `APP_GIT_COMMIT` | **Build on VM:** no registry account or token, nothing leaves the repo except over SSH, only committed code is deployed; a deploy takes a few minutes of VM CPU, and the image is not byte-identical to CI's (the lock and digests make them equivalent). **GHCR:** one built artefact, faster deploys; needs `packages: write` in CI, a pull token on the VM, and a push, all outside the loop's rules | V0, V4, V5 |
| DV3 | How does `.env` reach the VM? | **Arthur writes it on the VM** (`/srv/tender-copilot/shared/.env`, owner `deploy`, mode 600), using `infra/env.prod.example` (names and comments only). `python -m jobs.check_env` inside the container checks names, formats and the file mode, and prints names only. Recommended, Arthur's action only: a **separate Anthropic API key for the VM** in its own workspace with a spend limit, so a compromised VM cannot spend the main credit | **Arthur by hand:** the loop never handles a secret (rule 2); one manual step per new key. **Copied by `deploy.sh`:** convenient, but the loop would move secrets and a script would hold them; the hard stop on `.env` changes applies. **A secrets manager:** a new account; too much for one VM | V4, V5 |
| DV4 | Backup target and retention | **Nightly `pg_dump` to `/srv/tender-copilot/shared/backups/<YYYY-MM-DD>.sql.gz`** (mode 600), **14 daily copies kept on the VM**. Off-host copy: **the provider's automated VPS backups** (OVH backup option; Arthur checks availability, retention and price, and enables it). The documents folder is covered only by the server backups (it can be fetched again from TenderNed). A restore drill in V7 | **Recommended:** no new account; a dump on the same disk protects against bad writes and migrations, the server backups against losing the disk or VM. Contacts survive a purge for up to 14 days in dumps and 7 days in server backups; the README states this (Q14, DD9). **Local only:** free, but lost with the VM. **Storage Box or S3:** a true off-site copy; a new account and credential. **Pull to the Mac weekly:** free off-site; personal data on a laptop | V3, V7 |
| DV5 | Daily job: cron on the host or in a container? | **Host cron** (`/etc/cron.d/tender-copilot`), as ARCHITECTURE 2.9 says. VM timezone `Europe/Amsterdam`, so `0 6 * * *` is 06:00 local across DST. It runs `infra/run_daily.sh`: `flock`, then `docker compose --profile job run --rm worker`, then the backup. Output goes to journald through `systemd-cat -t tender-copilot` (rotated by journald) | **Host cron:** no extra binary; the job container exists only while it runs, so the model is not in RAM all day. **Cron container:** portable compose file; needs supercronic or the Docker socket inside a container (root-equivalent). **systemd timer:** better logs and `Persistent=` catch-up; more files to explain. A fine alternative | V3, V7, V9 |
| DV6 | Firewall and SSH hardening | **Provider firewall** (OVH control panel, if the plan offers one; Arthur checks): inbound TCP 22, 80, 443 and ICMP only. Without it, rule 4 is the only control. **SSH:** keys only (`PasswordAuthentication no`, `KbdInteractiveAuthentication no`), and, after the first deploy, a dedicated `deploy` user with `PermitRootLogin no` and `AllowUsers deploy` (deferred, APD24). Until then deploys run as `ubuntu`, which is in the `docker` group (root-equivalent; accepted for a single-admin VM). Unattended security upgrades on (Ubuntu default; V5 checks). No fail2ban. SSH not restricted by IP | **Recommended:** small and explainable; key-only SSH makes brute force pointless. **SSH limited to Arthur's IP:** stronger, but a changing home IP locks him out (the provider's web console is the way back in). **Rootless Docker:** smaller blast radius; more setup and some compose limits | V4, V5 |
| DV7 | Authentication for the Streamlit UI on a public domain (it shows memos and, for approved memos, contacts) | **Caddy `basic_auth`** (bcrypt hash in the VM `.env`) over HTTPS. One shared login per Q16 (Caddy accepts more users the same way). Caddy removes any incoming `X-Forwarded-User` and sets it from the authenticated user; `ui.md` may use it for `approvals.decided_by`. The app is reachable only through Caddy (rule 4), so the header cannot be forged from outside | **Basic auth:** no account, no code, one Caddy block; the browser login is plain and has no logout. **Streamlit OIDC (`st.login`):** proper login; needs an identity-provider account (new credential). **Tailscale or Cloudflare Access:** strong; a new account, and reviewers need an invite. **No auth:** the contacts view would be public. Not acceptable | V2, V5, V8 |
| DV8 | Search mode for chat in the `app` image | **Lexical** (BM25), because SD3 (Arthur, Decided) keeps the embed extra out of the app image. The daily job's matching runs in `worker` and uses hybrid if V6 shows hybrid hit@5 ≥ lexical | **Lexical in app:** follows SD3; the app container stays small and the model is not in RAM all day; chat can miss paraphrases. **Embed extra in app:** hybrid chat; about 2–3 GB more RAM and a larger image; needs Arthur to change SD3 | V6, V8 |
| DV9 | Daily job spend on the VM, compared with the queue budget | **Cron for the job stays off until Arthur sets, in a queue entry, `DAILY_STAGE2_CAP_USD`, `DAILY_STAGE2_MAX_TENDERS` and a total for the period.** Until then the VM runs only backups and evals. Entry 13's interim 5 USD/day for 30 days (150 USD) would exceed the 60 USD budget | **Off until set:** no surprise spend. **Enable with the entry-13 interim caps:** live data sooner; can exceed the budget, which is a hard stop | V9 |
| DV10 | The snapshot on the VM (it includes `contacts.json`, which the manifest requires) | rsync `data/snapshot/` to `shared/snapshot/` (mode 700, mounted read-only), used only by the evals. Deleted from the VM after entry 19's last rerun | **Recommended:** hybrid evals are impossible on the Mac (no torch wheel for Intel macOS 12); public-notice business contacts sit on the same EU VM that will hold the live `contacts` table anyway. **Strip `contacts.json`:** less personal data, but `open_snapshot` fails and the frozen snapshot would be altered | V6 |

Decisions taken in this plan without asking:

- Compose gets a fixed project name (`name: tender-copilot`), so named volumes (`pgdata`, `models`, `caddy_data`) survive the per-release folders. Without it, each release folder would start an empty database.
- In the root `docker-compose.yml` only `caddy` publishes ports (80 and 443); `db`, `api` and `app` publish none (APD24, replacing the 127.0.0.1 bindings and the `infra/compose.prod.yml` override). Restart policies and log limits are in the same file; memory limits are added there too (open item).
- The FastAPI health service is renamed `api` and stays internal. `app` is the Streamlit service from V8 (ARCHITECTURE 2.9 names `app` as Streamlit). Until V8, Caddy proxies to `api` behind basic auth, so TLS and auth can be checked before the UI exists.
- `POSTGRES_PASSWORD` has no default (`${POSTGRES_PASSWORD:?…}`). `DATABASE_URL` in the VM `.env` points at host `db`.
- An entrypoint `infra/entrypoint.sh` runs `python -m db.migrate`, then `exec "$@"`, in `api`, `app` and `worker` (B10). The B2 advisory lock makes parallel starts safe.
- `evals/run.py` `git_state()` falls back to `APP_GIT_COMMIT` when git is missing, with `dirty = False`. `deploy.sh` refuses a tree with tracked changes, so the image's commit is exact.
- `make ingest` stays the local command (P14). On the VM, cron calls `infra/run_daily.sh`. This refines B10's sentence on `make ingest`.
- Backups are `.sql.gz`, as B10 says. Until V9, the backup has its own cron line.
- Caddy writes no access log (visitor IPs are personal data). Errors go to the container log, capped at 3 × 10 MB.
- Releases live in `/srv/tender-copilot/releases/<sha>` with a `current` symlink. Rollback is allowed only when both releases have the same `db/migrations/` file list (migrations are forward only).
- LibreOffice joins the worker image only with documents.md D5 (V9).

## 3. Build steps

Ten steps (V0–V9). V0–V4 write files and test them locally without Docker (the Mac has none) and without the VM. V5–V9 touch the VM and are gated (rule 7). database.md B10 is split over V0 (Dockerfile from `uv.lock`), V1 (worker service, migrate on start) and V3 (`infra/backup.sh`).

### V0. Image from `uv.lock` (B10, part 1)

**Files.**

- `Dockerfile`, multi-stage:
  - `base`: `python:3.12.<patch>-slim-trixie@sha256:…`. `PYTHONDONTWRITEBYTECODE=1`, `PYTHONUNBUFFERED=1`, `UV_COMPILE_BYTECODE=1`, `UV_LINK_MODE=copy`. User `appuser` (uid 1000).
  - `build`: `pip install --no-cache-dir uv==0.13.6`. Copy `pyproject.toml`, `uv.lock`, `CLAUDE.md` (the readme). `ARG EXTRAS=""`. Run `uv sync --frozen --no-install-project --no-editable $EXTRAS_FLAG` (the dependency layer, cached), then copy the packages and run `uv sync --frozen --no-editable $EXTRAS_FLAG`. `EXTRAS_FLAG` is empty for `app` and `--extra embed` for `worker`. Never `--extra dev`.
  - `app` target: `FROM base`. Copy `/srv/.venv` from a build stage with no extras. Copy the code packages, `prompts/`, `kb/`, `docs/COMPANY.md`, `evals/` (with `datasets/`) and `infra/entrypoint.sh`. `ARG GIT_COMMIT=unknown`, `ENV APP_GIT_COMMIT=$GIT_COMMIT`, `LABEL org.opencontainers.image.revision=$GIT_COMMIT`. `ENV PATH=/srv/.venv/bin:$PATH`. `USER appuser`. `ENTRYPOINT ["/srv/infra/entrypoint.sh"]`. Default `CMD` is uvicorn on 8000.
  - `worker` target: the same, with the venv from the build stage with `--extra embed` and `ENV MODEL_CACHE_DIR=/models`.
- `.dockerignore`: keep the current entries; add `.claude`, `data/`, `*.egg-info`, `evals/results/`; add `!docs/COMPANY.md` after `docs`.
- `evals/run.py` `git_state()`: when git fails and `APP_GIT_COMMIT` is set and not `unknown`, return `(APP_GIT_COMMIT[:7], False)`; otherwise `("nogit", False)` as today. When git works, git wins.
- CI (`.github/workflows/ci.yml`), new job `images`: `docker build --target app` and `--target worker` with `--build-arg GIT_COMMIT=${{ github.sha }}`; then in each image `test ! -e /srv/.env`, `python -c "import app, pipeline, rag, llm"`, and in `worker` `python -c "import sentence_transformers"`. Fail if `docker image inspect` lists an env name matching `KEY|TOKEN|SECRET|PASSWORD|HASH`. No push, no login.

**Tests** (`tests/test_infra_image.py`, plain text checks, run locally):

- Every `FROM` with an external image has a `@sha256:` digest.
- `uv sync --frozen` appears; `pip install .` does not.
- `prompts/`, `kb/` and `docs/COMPANY.md` are copied.
- No `COPY . ` and no `COPY` of `.env` or `data`.
- The last `USER` in each target is not root.
- `worker` uses `--extra embed`; `app` does not.
- `.dockerignore` contains `.env`, `.env.*`, `data`, `.claude`, `.git`, and `!docs/COMPANY.md` after `docs`.
- `git_state()`: with git failing and `APP_GIT_COMMIT=abc1234def` it returns `("abc1234", False)`; without the variable, `("nogit", False)`; with git working, the variable is ignored.

**Done when.** The tests pass and `make lint` is clean. The CI job is written; it runs when Arthur pushes.

---

### V1. Compose services, migrate on start (B10, part 2)

**Files.**

- `docker-compose.yml`:
  - top-level `name: tender-copilot`.
  - `db`: pinned digest; `POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?set POSTGRES_PASSWORD in .env}`; `ports: ["127.0.0.1:5432:5432"]`; `pgdata` volume.
  - `api`: `build: {context: ., target: app}`, `env_file` `.env` (`required: false`), `127.0.0.1:8000:8000`, the existing healthcheck, `depends_on: db (service_healthy)`.
  - `worker`: `target: worker`; `profiles: ["job"]`; `command: ["python", "-m", "jobs.daily"]`; no restart; volumes `models:/models`, `./data/documents:/srv/data/documents` (`DOCUMENTS_DIR`), `./data/raw/notices:/srv/data/raw/notices` (`NOTICE_DIR`); `depends_on: db`.
  - Every service: `logging: {driver: json-file, options: {max-size: "10m", max-file: "3"}}`.
- `infra/entrypoint.sh`: `set -eu`; `python -m db.migrate`; `exec "$@"`. No output of the environment.
- `pyproject.toml`: `pyyaml==6.0.3` in the `dev` extra. Run `uv lock` (no version changes; checked by the diff).

**Tests** (`tests/test_infra_compose.py`, pyyaml):

- `name == "tender-copilot"`.
- Only `caddy` has a `ports` entry (V2 pins the values).
- `db` has no default password (no `:-` in its password value).
- `worker` has profile `job` and no `restart`.
- `api` and `worker` use the image's entrypoint (no `entrypoint` override that skips migrate).
- No service has a literal value for a name matching `KEY|TOKEN|SECRET|PASSWORD` (only `${…}` references or `env_file`).
- Every service has the log limits.

`tests/test_infra_scripts.py`: run `entrypoint.sh` with a stub `python` on `PATH` in `tmp_path` that records its arguments. `db.migrate` runs before the command. A failing migrate exits non-zero and the command never runs.

**Done when.** The tests pass. `docker compose config -q` runs in the CI `images` job.

---

### V2. Caddy and the production override

**Files.**

- `infra/Caddyfile` (as built; the site address and the upstream are fixed in the file, APD24):
  ```
  tenders.02one.work {
      encode zstd gzip
      header {
          Strict-Transport-Security "max-age=31536000"
          X-Content-Type-Options "nosniff"
          Referrer-Policy "no-referrer"
          X-Frame-Options "DENY"
          -Server
      }
      route {
          basic_auth {
              {$BASIC_AUTH_USER} {$BASIC_AUTH_HASH}
          }
          request_header -X-Forwarded-User
          request_header X-Forwarded-User {http.auth.user.id}
          reverse_proxy app:8501
      }
  }
  ```
  `route` fixes the order (auth, then header, then proxy). There is no `log` directive (no access log).
- Root `docker-compose.yml` (no override file):
  - `caddy`: `caddy:2-alpine` (to be pinned by digest), `ports: ["80:80", "443:443"]`, volumes `./infra/Caddyfile:/etc/caddy/Caddyfile:ro`, `caddy_data:/data`, `caddy_config:/config`. `env_file` `.env` for `BASIC_AUTH_USER` and `BASIC_AUTH_HASH`.
  - `restart: unless-stopped` on `db`, `api`, `app`, `caddy`.
  - `mem_limit` (open item): `db` 1g, `api` 512m, `app` 1g, `caddy` 128m, `worker` 5g (resized after V6).
  - The worker's eval mounts and `eval` profile are added to the same file when the `worker` service is built (V1/V6).
- CI `images` job: write a throwaway `.env` (fake values, marked as not secrets, as the existing CI Postgres password is); run `docker compose config -q`; run `caddy validate --adapter caddyfile` in the pinned Caddy image, with a hash from `caddy hash-password --plaintext ci-throwaway`.

**Tests** (`tests/test_infra_compose.py`):

- In `docker-compose.yml`, only `caddy` has `ports`, and exactly `80:80` and `443:443`; `db` has no `ports`.
- `caddy_data` is a named volume.
- Every long-running service restarts `unless-stopped`.
- Caddyfile text: inside `route`, `basic_auth` comes before `reverse_proxy`; `request_header -X-Forwarded-User` is present; there is no `log` directive; the site address is `tenders.02one.work` and the upstream is `app:8501`.

**Done when.** The tests pass and the CI checks are written.

---

### V3. Backup, daily-run and restore scripts (B10, part 3)

**Files.**

- `infra/backup.sh`:
  - `set -euo pipefail`, `umask 077`.
  - `BACKUP_DIR` defaults to `/srv/tender-copilot/shared/backups`; `BACKUP_KEEP` defaults to 14.
  - Run `docker compose exec -T db pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"` (the user and database names are read inside the container from its environment, never passed on the command line), piped through `gzip`, into `<date>.sql.gz.tmp`.
  - Check `gzip -t` and that the dump ends with `-- PostgreSQL database dump complete`. Then `mv` to `<YYYY-MM-DD>.sql.gz`.
  - Only after a good backup, delete the oldest files matching `^[0-9]{4}-[0-9]{2}-[0-9]{2}\.sql\.gz$` beyond `BACKUP_KEEP`.
  - Print the size and the count kept.
- `infra/run_daily.sh`:
  - `flock -n /run/lock/tender-copilot.lock`; when busy, exit 4 (as P14 does for its lock).
  - Run `docker compose --profile job run --rm worker` and record its exit code.
  - Always run `backup.sh` afterwards.
  - Exit with the job's code if it failed, else the backup's.
  - All output goes through `systemd-cat -t tender-copilot` (counts only; the job prints no tender text, P14).
- `infra/restore_check.sh`: restore the newest dump into a scratch database `tender_restore_check` in the `db` container. Compare row counts of `tenders`, `documents`, `document_pages`, `chunks`, `assessments`, `memos`, `approvals`, `llm_calls` and `contacts` with the live database. Print `table live restored` counts only. Drop the scratch database. Exit 1 on a mismatch.
- `infra/cron.d/tender-copilot`: `SHELL=/bin/bash`; the backup line active (`0 6 * * * deploy /srv/tender-copilot/current/infra/backup.sh 2>&1 | systemd-cat -t tender-copilot-backup`); the `run_daily.sh` line present but commented out with "enable in V9 (DV9)".
- CI: `shellcheck infra/*.sh` (preinstalled on the Ubuntu runner).

**Tests** (`tests/test_infra_scripts.py`; stub `docker`, `gzip` and `systemd-cat` on `PATH` in `tmp_path`):

- backup: writes `<today>.sql.gz` with mode 600 and keeps 14 of 16 dated files. Leaves an unrelated file alone. A failing `pg_dump` leaves no new file and no `.tmp`, deletes nothing and exits 1. A dump without the completion line fails.
- run_daily: a failing job still runs the backup and returns the job's code. A held lock exits 4 without running anything.
- restore_check: mismatched stub counts exit 1.
- No script contains `set -x`, `source .env` or `. .env`.

**Done when.** The tests pass and `bash -n` is clean for every script.

---

### V4. Provision, deploy and env-check scripts

**Files.**

- `infra/provision.sh` (run once as root on the VM, idempotent, two phases):
  - `base`:
    - Check that `ubuntu` is in the `docker` group (add it if not). The dedicated `deploy` user is deferred (APD24).
    - Set the timezone to `Europe/Amsterdam`.
    - Create a 4 GB `/swapfile` with `vm.swappiness=10`.
    - `apt-get install -y docker.io docker-compose-v2`; check `docker compose version` is 2.24 or newer, else exit with a message.
    - Create `/srv/tender-copilot/{releases,shared/{backups,snapshot,embeddings,eval_results,data/documents,data/raw/notices}}`, owner `ubuntu`, mode 700.
    - Check that `unattended-upgrades` is enabled.
    - Write `/etc/ssh/sshd_config.d/10-tender-copilot.conf` (`PasswordAuthentication no`, `KbdInteractiveAuthentication no`; the `AllowUsers` line comes with the deferred `deploy` user); `sshd -t` before `systemctl reload ssh`.
  - `lock-root` (deferred, APD24: runs only after a `deploy` user exists and its login is verified): set `PermitRootLogin no` and `AllowUsers deploy`; `sshd -t`; reload.
- `infra/deploy.sh` (on the Mac):
  1. Use the SSH alias `tender-ovh` (host, user `ubuntu` and key live in Arthur's SSH config, not in the repo). Take the hostname from the required argument `--domain` (for example `--domain tenders.02one.work`); without it the script stops with a usage message. The script never reads or sources the local `.env`.
  2. Refuse when tracked files are changed (`git status --porcelain --untracked-files=no`).
  3. `git archive HEAD`, piped to `ssh tender-ovh`, unpacked into `releases/<sha>`. Link `releases/<sha>/.env` to `../../shared/.env`.
  4. On the VM: `docker compose build --build-arg GIT_COMMIT=<sha>`, then `up -d`, then point `current` at the new release.
  5. Wait for `api` (and later `app`) to be healthy. From the Mac, `curl -s -o /dev/null -w '%{http_code}' https://DOMAIN/` must give 401.
  6. Keep the last 3 releases.
  7. `--rollback` switches `current` back only when `db/migrations/` lists are equal, else stops.
  8. Print the SHA, the HTTP code and the service states only.
- `infra/env.prod.example`: names and one-line comments, no values: `POSTGRES_USER`, `POSTGRES_DB`, `POSTGRES_PASSWORD`, `DATABASE_URL`, `APP_ANTHROPIC_API_KEY`, `BASIC_AUTH_USER`, `BASIC_AUTH_HASH` (in single quotes, see section 4), `DAILY_STAGE2_CAP_USD`, `DAILY_STAGE2_MAX_TENDERS`, `STAGE1_MODEL`, `STAGE2_MODEL`, `DOCUMENTS_DIR`, `NOTICE_DIR`, `MODEL_CACHE_DIR`. The optional names `TENDERNED_*`, `MISTRAL_API_KEY` and `HUBSPOT_TOKEN` (entry 17) are commented.
- `jobs/check_env.py` (`python -m jobs.check_env`, run inside the `api` container, so it sees the values after compose loaded them):
  - Report `missing: NAME` for each required name absent.
  - Check `POSTGRES_PASSWORD` is not `tender` and is at least 20 characters.
  - Check `BASIC_AUTH_HASH` starts with `$2` and is 60 characters (this catches `$` mangling by compose interpolation).
  - Check the `DATABASE_URL` host is `db`.
  - With `--file PATH`, check the mode is 600.
  - Print names and `ok`/`fail` only; exit 1 on any failure.

**Tests.**

- `tests/test_check_env.py`: canary values in the environment never appear in stdout or stderr; each rule fails as named; mode 644 fails.
- `tests/test_infra_scripts.py` for `deploy.sh`, with stub `git`, `ssh` and `curl` and a fake `.env` holding canary values for `APP_ANTHROPIC_API_KEY` and others:
  - the script never reads `.env` (a canary `.env` in the working directory is untouched and its values appear nowhere); a missing `--domain` stops it with a usage message;
  - no canary appears in the output or in the stub `ssh`'s recorded arguments;
  - a changed tracked file stops the script;
  - a missing name stops it with that name;
  - rollback stops when the migration lists differ.
- `provision.sh`: `bash -n`; text checks that `sshd -t` comes before every `reload` and that `PermitRootLogin no` is only in the `lock-root` phase.

**Done when.** The tests pass and `make lint` is clean. This is the last step without the VM.

---

### V5. Provision the VM and first deploy (VM; needs entry 12; run by Arthur as entry 18a)

**Arthur's prerequisites** (account and credential work, never done by the loop):

1. OVH account with 2FA. The VPS as in DV1 (162.19.229.149).
2. Cloud Firewall as in DV6.
3. DNS A record for `tenders.02one.work` pointing at the VM (done: 162.19.229.149; no AAAA record).
4. `ssh tender-ovh` works (alias in Arthur's SSH config: user `ubuntu`, key by path).
5. `ubuntu` can run `docker` (member of the `docker` group), checked in V5 step 1.
6. After `provision.sh base`: the VM `.env` written from `infra/env.prod.example`. The bcrypt hash comes from `docker run --rm caddy@<digest> caddy hash-password` on the VM. Optionally the separate API key (DV3).

**Actions.**

1. `scp infra/provision.sh` and run `base` as root.
2. Check that `ssh tender-ovh true` works. `lock-root` is not run (deferred, APD24).
3. `infra/deploy.sh`.
4. Run `docker compose run --rm api python -m jobs.check_env --file /srv/.env` (the shared `.env` is mounted read-only for this check only).

**Acceptance** (recorded in BUILD_LOG):

- Logins: `ssh tender-ovh` works as `ubuntu` with the key. Root login and the `deploy` user are hardening items after the first deploy (APD24).
- Ports, checked from the Mac: TCP 5432, 8000 and 8501 are closed (`nc -z -w 3`). `http://DOMAIN/` redirects to HTTPS. `https://DOMAIN/` returns 401 without credentials. The certificate is valid and issued by a public ACME CA.
- Services: `db`, `api` and `caddy` are healthy, and `schema_migrations` has the expected number of rows.
- Configuration: `check_env` reports ok. `docker image inspect` env names pass the V0 pattern check.
- Records: the host key fingerprint, image digests, Docker and Compose versions, VM type, RAM and disk.
- Arthur logs in once in a browser (the loop never holds the password).

**Done when.** Every acceptance line passes. A failure stops the step with the failing line.

---

### V6. BGE-M3 index and hybrid compared with lexical (VM; SD7, S9)

**Actions.**

1. `rsync -a data/snapshot/ tender-ovh:/srv/tender-copilot/shared/snapshot/`, then `chmod -R a-w` on the VM copy (DV10). The Mac copy is only read.
2. In the worker, check the copy with `open_snapshot` (manifest hashes): version `v2-kb-2026-12-01` or the current one, matching the Mac.
3. `docker compose --profile job run --rm worker python -m rag.embed --download bge-m3` into the `models` volume. Check that the revision equals the pin in `rag/embed.py`.
4. **Hybrid run:** `docker compose --profile eval run --rm worker python -m evals.run --suites retrieval --embedding-model bge-m3 --max-cost-usd 0` (retrieval makes no model call; if the runner refuses 0, use the smallest accepted value, and the run must log zero `llm_calls`). Start with an empty `shared/embeddings` (cold). Sample `docker stats --no-stream` every 5 s and record the peak memory and the wall time. Then run once more warm (cache hits, no `embed_passages` calls).
5. **Lexical run:** the same command in the `api` service (app image, no embed extra), so the mode is `lexical` with `embedding_unavailable` in `params`. Same commit, snapshot and labels.
6. `scp shared/eval_results/<date>_<sha>.json` to the Mac's `evals/results/` and commit it.

**Record** (DECISIONS.md row and BUILD_LOG):

- hit@5 and MRR@10 for `hybrid`, `vector_only` and `lexical`, with Wilson 95 % intervals, n = 30, and the nl/en split.
- Snapshot version, `labels_sha256` and the embedding model revision.
- Cold indexing time per tender and peak worker memory (if above 6 GB, resize per DV1).
- The mode the worker's search uses from V9: hybrid if its hit@5 is at least lexical's, else lexical. When the intervals overlap, say "not distinguishable at n = 30" (S9 rule 4: a result, not a failure).
- `overall.retrieval_mode` as in SD7. Composites are compared only within one mode.

**Done when.** The results file is committed with three modes on one commit, the record is written, and zero model calls were made.

---

### V7. Backups live and a restore drill (VM)

**Actions.**

1. Install `infra/cron.d/tender-copilot` into `/etc/cron.d/` (root-owned, mode 644; only the backup line is active).
2. Run `backup.sh` once by hand.
3. Run `restore_check.sh`.
4. Arthur enables the provider's automated backups in the OVH control panel (DV4).

**Acceptance.**

- A dated `.sql.gz` with mode 600 exists.
- `restore_check.sh` exits 0 and its counts are recorded.
- The next morning's journald (`journalctl -t tender-copilot-backup`) shows one run.
- BUILD_LOG states the backup retention (14 days, plus 7 days of server backups) for the README's GDPR section.

**Done when.** The checks pass.

---

### V8. Streamlit behind Caddy (needs entry 16)

**Changes.**

- `docker-compose.yml` service `app`:
  - `target: app`, `127.0.0.1:8501:8501`;
  - command `streamlit run <entry file from ui.md> --server.port 8501 --server.address 0.0.0.0 --server.headless true`;
  - env `STREAMLIT_BROWSER_GATHER_USAGE_STATS=false` (no telemetry to a new host) and `STREAMLIT_SERVER_ENABLE_XSRF_PROTECTION=true`;
  - a healthcheck on `/_stcore/health`; `mem_limit` 1g in the override.
- Caddy `UPSTREAM=app:8501`. `api` stays internal.

**Tests.** The V1/V2 compose tests extended: `app` is bound to `127.0.0.1` and telemetry is off. The `decided_by` header handling is tested in entry 16's code.

**Acceptance.** Redeploy with `deploy.sh`. Without credentials the response is 401. Arthur opens the inbox and one memo in the browser (the websocket works through Caddy). The contacts view is reachable only for an approved memo (entry 16 rule).

**Done when.** The checks pass.

---

### V9. Daily job by cron (needs entry 13 and DV9)

**Changes.**

- When documents.md D5 is built, add `libreoffice-writer-nogui` to the worker target (apt, `--no-install-recommends`, pinned by the base image digest).
- Worker search mode as recorded in V6. Model cache in the `models` volume (S8: a missing model exits 2 with the download command).
- Arthur sets `DAILY_STAGE2_CAP_USD` and `DAILY_STAGE2_MAX_TENDERS` in the VM `.env` to the values approved in the queue.
- Uncomment the `run_daily.sh` line at `0 6 * * *` and comment out the separate backup line (the backup now runs after the job).

**Acceptance.**

- One manual `run_daily.sh` run, then the first scheduled run.
- journald shows the P14 report: counts, exit code and `cost_today`. There is no tender text and no contact data in the log (grep for `@` and for the snapshot's canary names).
- The day's `llm_calls` cost is at or below the cap.
- The cost is added to the queue spend line.

**Done when.** Two scheduled runs have completed within the cap.

## 4. Risks and edge cases

| Source | Risk or edge case | Handled in |
|---|---|---|
| Rule 4 | Docker-published ports bypass ufw; the current compose publishes 5432 and 8000 on every interface | V1 binds to `127.0.0.1`; only Caddy publishes; V5 port check from outside; provider firewall if available |
| Rule 1 | `.env` or `data/` sent in the build context, or a key in `ARG`/`ENV` | V0 `.dockerignore` tests; CI env-name check; `test ! -e /srv/.env` |
| Rule 1 | A script prints a secret (`set -x`, `source .env`, an error message) | V3/V4 canary tests; names-only errors; the SSH key is never in the repo or `.env` (the `tender-ovh` alias holds its path) |
| Compose | Without a fixed project name, each release folder gets new empty volumes | V1 `name: tender-copilot` and its test |
| Compose | `$` in the bcrypt hash is interpolated by compose and breaks login | Single quotes in `.env` (`env.prod.example`); `check_env` length/prefix check; Arthur's login in V5 |
| 2.9 | Caddy loses its certificates on every recreate and hits Let's Encrypt rate limits | `caddy_data` named volume (V2 test) |
| DNS | The certificate fails while DNS is still propagating | V5 prerequisite 3 before deploy; Caddy retries on its own |
| DV1 | OOM while embedding kills Postgres | `mem_limit` per service; 4 GB swap; batch 16 (S6); V6 measures peak; resize rule |
| Disk | Images, model (2.3 GB), dumps and documents fill 80 GB | 3 releases kept; `docker image prune` in `deploy.sh`; 14 dumps; log caps; disk recorded in V5 |
| S0 | The model is downloaded silently at job start | `allow_download=False`; explicit V6 download; revision checked |
| SD3, DV8 | Chat in the app is lexical while matching in the worker is hybrid | Recorded as DV8; changing it needs Arthur to change SD3 |
| Migrations | `api` and `worker` migrate at the same time | B2 advisory lock; V1 entrypoint test |
| Migrations | Rolling code back past a forward-only migration | `--rollback` refused when the migration lists differ; fix forward |
| 2.2 | Two daily runs overlap (cron and a manual run) | `flock` in `run_daily.sh` plus the B6 advisory lock |
| 2.2 | DST: 06:00 drifts by an hour | VM timezone `Europe/Amsterdam` (V4) |
| Q12, DV9 | Cron spends model credit every day beyond the queue budget | Job cron off until Arthur sets caps and a total; `cost_today` cap per day; separate key with a workspace limit (DV3) |
| 2.8, Q14 | Contacts kept in dumps after `purge_contacts` | 14-day dump retention plus 7-day server backups, stated in the README |
| 2.8 | Visitor IPs in Caddy access logs | No access log (V2 test) |
| 2.8 | Tender text or contacts in job logs | P14 prints counts only; V9 log grep |
| DV10 | Snapshot copy with `contacts.json` on the VM | Mode 700, read-only mount, deleted after entry 19 |
| DV7 | Forged `X-Forwarded-User` | Caddy removes it before setting it; the app is not reachable except through Caddy |
| Streamlit | Usage telemetry sent to a third party by default | `STREAMLIT_BROWSER_GATHER_USAGE_STATS=false` (V8 test) |
| DD1 | PyMuPDF (AGPL-3.0) in a network service | Users are Arthur and reviewers only; the README states the licence and that a client deployment would swap to a permissive library (DD1) |
| DV2 | The VM image differs from CI's build | Same `uv.lock`, digests and commit label; CI builds both targets |
| DV6 | Lockout while hardening SSH | `sshd -t` before reload; `lock-root` only after a verified `deploy` login; provider web console as fallback |
| SSH | First-connection trust (TOFU) | `accept-new`; fingerprint recorded in V5 |
| CI | Docker is not on the Mac, so image and compose checks run only in CI (when Arthur pushes) or on the VM | Local text and YAML tests (V0–V4); `docker compose config` and `caddy validate` in CI; real builds in V5 |
| Retrieval eval | Results named "nogit" in a container | V0 `APP_GIT_COMMIT` fallback; deploy only from a clean tree |
| SD7 | Hybrid and lexical compared on different code or data | Both runs on one commit, snapshot and labels sha (V6) |
| Ubuntu archive | Compose older than 2.24 (`env_file.required`) | `provision.sh` checks it and stops; Docker's apt repo needs approval |

## 5. What is still open after this plan

- DV1–DV10 (decided by the decider as recommended, APD12; Arthur may change any of them).
- Arthur's account and credential work for V5: OVH account, VPS, firewall if offered, DNS (done: `tenders.02one.work` resolves to 162.19.229.149), the VM `.env`, the basic-auth hash, the optional separate API key, and enabling the provider's backups.
- Hardening after the first deploy (APD24): the `deploy` user, `lock-root`, and the sshd changes that go with them.
- Q12: the daily job's caps and a total for the cron period (DV9, V9).
- SD4: the multilingual-e5-large comparison (not in entry 18).
- Whether the worker's search switches to hybrid depends on V6. If entry 13 wired S6–S8 lexical-only, a follow-up adds the embedder to `jobs/daily.py` `main` (S8).
- HubSpot token on the VM (entry 17), added by Arthur to the VM `.env`.
- Monitoring: no external uptime check or alert in v1. A failed job shows only in journald.
- Deleting the VM snapshot copy after entry 19's last rerun (DV10).
- README deployment and GDPR paragraphs (entry 19): the VM's location, backup retention, no access logs, basic auth, PyMuPDF licence.
