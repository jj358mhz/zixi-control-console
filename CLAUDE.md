# CLAUDE.md

Notes for Claude Code (and anyone else) working on this repo. The README covers
what the console does. This file covers how to work on it without tripping over
things that aren't obvious from the code.

## This repo is public

No customer names, hostnames, cluster or broadcaster names, IPs, account
labels or API keys in code, tests, commits, PRs, issues or release notes. Use
made-up names in tests and examples (`us-east`, `bx-1`, `SRC-1`, `203.0.113.x`).

## Commands

```bash
uv sync                          # install
uv run pytest -q                 # tests (fast, about 30 s; no network)
uv run ruff format .             # format the WHOLE repo, migrations included
uv run ruff check .              # lint
```

CI (`.github/workflows/ci.yml`) runs `ruff check .`, `ruff format --check .`
and `pytest` on the whole repo. Formatting only `app` and `tests` misses new
migrations and fails CI.

**Migrations** (Alembic, SQLite in production, run by `entrypoint.sh` on every
deploy): new ones go in `migrations/versions/`, chained by `down_revision`.
Check one on a scratch database before shipping:

```bash
DATABASE_URL=sqlite:////tmp/mig.db SECRET_KEY=x \
FERNET_KEY=$(uv run python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())") \
  sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'
```

## Releasing

Only merge, tag or release when the owner says so. "**m/r/t**" means merge, tag,
release. Otherwise stop at an open PR.

1. On a branch: bump `version` in `pyproject.toml`, run `uv lock`, and add a
   `## [X.Y.Z] - YYYY-MM-DD` section under `[Unreleased]` in `CHANGELOG.md`.
2. Open the PR (body ends with the Claude Code attribution line) and wait for
   CI.
3. On m/r/t: squash-merge, `git tag -a vX.Y.Z`, push the tag, then
   `gh release create vX.Y.Z --latest` with the CHANGELOG section plus a
   `**Full Changelog**: …/compare/vPREV...vX.Y.Z` link.
4. Two "Deploy to Utility Pi" runs follow, one for main and one for the tag.
   Each builds the image to GHCR, then has Portainer redeploy the stack.
   Confirm their logs end `Deploy complete: <sha> as vX.Y.Z`.

Deploys go through Portainer only (the Git-backed `zixi-control-console`
stack, re-pulling `ghcr.io/jj358mhz/zixi-control-console:latest`). Never run
`docker compose up --build` on the Pi.

A docs-only PR can skip the version bump and ride along in the next release's notes, unless the owner asks for its own m/r/t, which then gets a version.

## Layout

- `app/zen/`: everything that talks to or models ZEN Master
  - `client.py`: HTTP client; `ZenAPIError` carries the status and body
  - `sync.py`: periodic sync into `zen_objects`
  - `catalog.py`: kinds, subtypes, labels, object paths
  - `forms.py` + `form_schemas.json`: create and edit forms generated from the
    API spec (`scripts/build_form_schemas.py`), plus secret masking (`masked_data`,
    `masked_text`)
  - `workbook.py`: the commissioning workbook's columns, template and export
  - `importer.py`: reads a workbook and plans it against ZEN
  - `apply.py`: runs a plan, in the background
  - `cluster_config.py`: a cluster's setup view, and the manual-cluster form
  - `clusters.py`, `mux.py`, `status.py`, `stats.py`, `events.py`, `scte35.py`:
    read-only views
- `app/objects`, `app/manage`, `app/router`, `app/infra`, `app/admin`,
  `app/main`, `app/auth`: Flask blueprints
- `tests/fake_zen.py`: an in-memory ZEN Master. Every test that touches the API
  goes through it, so extend it when you use a new endpoint.

## Conventions

- **Every write to ZEN Master** honours dry-run and writes an `AuditEvent`, with
  request and reply passed through the masking helpers. Never log or render a
  password, passphrase, key or token. JWT-shaped strings are masked too.
- **Read live replies, not just the spec.** `GET` list rows often lack fields
  that `GET /{kind}/{id}` returns, and some fields live in different places from
  where the spec says (see below). When adding a field, check a real reply
  first: an admin's Raw view on objects and broadcasters shows one, masked.
- **Workbook columns are matched by header name**, not position. New columns
  are optional unless they must be, so older workbooks keep working. A blank
  cell never clears anything.
- **Apply** re-plans against ZEN first and refuses if the plan's fingerprint
  changed. It never deletes, and update bodies are filtered to the fields each
  `PUT` endpoint accepts.
- Gunicorn runs several sync workers with a 30 s timeout. Long jobs run in a
  background thread, with progress kept in the database (see `apply.start`).

## ZEN Master API, as found on a live account

- **Role permissions** for the console's API key:
  - Listing clusters and broadcasters needs Read on Broadcaster Cluster and
    Broadcaster.
  - Creating a source needs **Write** on both (otherwise HTTP 500
    `Unauthorized`).
  - Objects are visible only if they carry the role's tag.
- **A broadcaster's `remote_access_key_id`** is an SSH tunnel key
  (`GET /access_keys`; in ZEN Master, Configuration → SSH Security & Keys),
  not a Remote Access profile (`GET /remote_access`, which points at one of
  those keys itself).
- **Broadcaster replies carry `api_password` in plain text** (list and single
  reads), so they must always be masked. ZEN assigns each broadcaster a
  hostname of its own.
- **SRT targets:** `encryption` accepts only `aes128`, `aes192` or `aes256`.
  An unencrypted target omits the field, since `"none"` is rejected.
- **`GET /targets` rows** have no `status`; it's only in `GET /targets/{type}/{id}`.
- **`GET /broadcasters` rows:**
  - The public IP is in `status.ip`, not `streaming_ip`.
  - Counts are in `status.inputs_count` / `outputs_count`, and the `outputs`
    list is empty.
  - Disk, bitrates (kbps), uptime and version (`status.about.version`) are
    undocumented.
  - `status.version` is a token, which is why the raw view masks it.
- **Deleted objects** stay in list replies for a few seconds. Sync ignores
  objects deleted from the console in the last 5 minutes.
- **A role has exactly one tag** (`resource_tag_id`), and sees only objects
  carrying it. A workbook's new tags get negative placeholder ids at plan
  (`Plan.new_tags`); `apply._body` swaps in the real ids.
- **Tags need an administrator key.** A role-limited key's `GET /tags` lists
  only its role's tag, and `POST /tags` is refused (HTTP 500 `Unauthorized`)
  even with Write on Tags in the role (found live). So each account can hold
  an optional **admin key** (Administrator, not Read only), used only by
  workbook export, plan and apply (`client_for(account, admin=True)`,
  `sync.workbook_key`).
- **The events log needs an administrator key.** A role-limited key gets `[]`
  from `GET /events`, filtered or not, and no role permission changes that
  (Zixi confirmed). Each account can hold a second **events key** (Read only +
  Administrator), used only by `client_for(account, events=True)`.
- **`GET /events` pages newest first** on a live account (the docs imply
  oldest first). `ZenClient.events` handles both, reading backwards from the
  window's end, so a request limit drops the oldest events.
- **Filter by numeric ids.** `?broadcaster=` wants the broadcaster's numeric id,
  not its name or the short code in ZEN Master's page URLs. Event ids are strings.
- **Incidents aren't in the API** (confirmed by Zixi).
- **`activeStates` entries carry `created_at`** (when the alert started), kept
  as `since` on each alert.
