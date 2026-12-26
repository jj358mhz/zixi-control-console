# 📡 zixi-control-console

[![Release](https://img.shields.io/github/v/release/jj358mhz/zixi-control-console?label=release&color=2f8cff)](https://github.com/jj358mhz/zixi-control-console/releases/latest)
[![CI](https://github.com/jj358mhz/zixi-control-console/actions/workflows/ci.yml/badge.svg)](https://github.com/jj358mhz/zixi-control-console/actions/workflows/ci.yml)

Multi-user web console for Zixi **ZEN Master** sources, channels and targets.
Built on the same stack and design language as
[csl-slicer-console](https://github.com/jj358mhz/csl-slicer-console): Flask,
HTMX, SQLite, no build step.

## 🌟 Highlights

- 🔐 **Auth & multi-tenancy**: email + argon2 passwords, Flask-Login sessions,
  CSRF protection, optional Authentik single sign-on. Admins see every ZEN
  account. Regular users see only the accounts assigned to them.
- 🏢 **ZEN accounts**: admins register one or more ZEN Master accounts by API
  key, which is stored **Fernet-encrypted** at rest. Each account has **Test**,
  **Sync**, **Pause / Resume** and **Delete** (deleting changes nothing in ZEN
  Master).
- 🧭 **Overview**: per-account status bars for sources, channels, targets and
  broadcasters, plus a **Needs attention** list of everything bad or warning,
  with ZEN Master's reason for each (e.g. "Offline", "CPU"). Refreshes every
  30 s. **Recent events** lists the newest errors and warnings of the last
  24 hours from ZEN Master's events log.
- 🗒️ **Events**: ZEN Master's events log for every account, newest first, over
  6 hours, 24 hours or 7 days. Filter by type (error, warning, success, info,
  user action) with a count for each, or search messages and object names.
  Each event links to its source, channel, target, broadcaster or cluster.
  Both need the account's read-only **events key**.
- 📥 **Sources / 🔀 Channels / 📤 Targets**: one page per kind, grouped by
  account, worst status first. Each row shows:
    - a status pill and a Muted badge, with when a timed mute ends
    - its links: a source's channels, a channel's sources and targets by status,
      a target's channel
    - its active alerts
    - a thumbnail preview, on source rows
    - on sources and targets, a **Live** column: bitrate and time up, or
      Offline, from the last sync
  You can filter as you type, filter by status with chips, and collapse
  account sections.
- 🎛️ **Actions**: **Enable / Disable** (asks for confirmation), **Mute /
  Unmute**, **⏱ timed mute** (15 minutes, 1 hour, 4 hours, 24 hours, or until
  a date and time you pick, up to 30 days; ZEN Master unmutes it then),
  **↻ Refresh** from ZEN, and **ZEN ↗** to open the object in ZEN
  Master. Results show inline with no page reload.
- ✅ **Batch operations**: checkboxes with shift-click ranges and section
  select-all. A floating action bar runs any action on the selection, four
  requests at a time.
- 🔗 **Assign to channel**: move RIST, RTMP, SRT, UDP/RTP, Zixi Pull and Zixi
  Push targets to a pass-through channel in one `PUT
  /targets/assignToChannel` call.
- 🔎 **Detail pages**: an object with its related objects (a channel's sources
  and targets, the channel a target is on) and its full alert text.
- 📈 **Statistics**: source and target detail pages chart bitrate over the
  last 1 hour, 6 hours, 24 hours or 7 days, with a hover readout and a table
  view. Sources add round-trip time, jitter, unrecovered packets and CC errors.
  Charts refresh every minute.
- ✏️ **Create, edit, copy and delete** sources, channels and targets. The
  forms are generated from the ZEN Master API spec: 45 create types and 19
  edit forms, with required fields first, constants filled in, and pickers
  for clusters, broadcasters, tags and sources loaded from ZEN Master.
  Every create and edit shows exactly what will be sent before Confirm, and
  an edit sends only the fields that changed. **Copy** makes a new object
  from an existing one (ZEN Master can't rename a source, so this is how you
  give one a new name). **Delete** is admin-only, asks for the name to be
  typed, and respects termination protection. All of it honours dry-run and
  goes in the audit log, with passwords masked in both the request and
  ZEN Master's reply.
- 🎚️ **Router**: an X-Y router panel, two ways round.
  - **By channel:** sources are the inputs and pass-through channels the
    destinations, each labelled by its fixed outputs. **Take** changes the
    channel's source.
  - **By target:** for one channel per feed. Feed channels are the inputs
    and targets (e.g. slicers) the outputs. **Take** moves the target to
    the feed's channel.
  - In both, a preset arms the row, takes on on-air rows ask first, status
    is the tally, and **Lock** stops takes (only whoever locked it or an
    admin can unlock). Takes are dry-run aware and audited, and the page
    refreshes every 30 s without dropping armed presets.
- 🖧 **Clusters**: each broadcaster cluster with its broadcasters (status,
  role, public and private IP, CPU, RAM, disk, in and out bitrate,
  inputs and outputs, version, uptime), the listening ports in use per
  broadcaster and across the cluster with clashes flagged, and its feeds
  (channel → source → targets). Read from ZEN Master and kept for 60 s.
  Each cluster's **Setup** (auth mode, DTLS, ports, tags, limits, and the
  cloud settings for AWS and other cloud clusters) and each broadcaster's
  (role, IPs, hostname, ports, SSH key and tunnel, version, DTLS
  certificate) opens on demand, with passwords and keys shown only as set
  or not set. Admins can create and
  edit **manual clusters** and add and edit their **broadcasters** (reviewed
  before sending, dry-run aware and audited) and get a masked **Raw** view of each cluster and broadcaster.
- 🧬 **MUX**: inspect what's inside a source's transport stream now: SPTS or
  MPTS, each program's number, name, PMT and PCR PIDs, and each PID's type,
  details, bitrate and problems (scrambled PIDs flagged). For working out
  PID mapping profiles. Needs TR 101 290 analysis on the source.
- 📡 **SCTE-35**: source detail pages send a **Cue-out** (with an optional
  break duration and auto-return) or **Cue-in** as an immediate
  splice_insert, or a message you paste as Base64 or hex. Every message is
  checked (table ID, length, CRC-32) and confirmed before it goes into the
  live stream, honours dry-run, and is audited. The page also lists the
  SCTE-35 messages ZEN Master logged on the source in the last 6 hours.
- 📗 **Commissioning workbook** (admins, ZEN Accounts → Workbook):
  - **The format:** an Excel template where each row is a full path (source
    → pass-through channel → SRT target), a source and its channel, or a
    source alone. Sources can be SRT (Listener or Caller), UDP or RTP, with
    multicast, input NIC, FEC and PID mapping columns, or a **Zixi pull**
    from another Zixi broadcaster (host, port 2088 unless given, and the
    stream's ID in Source stream ID), or a **Zixi push** from another
    cluster's broadcaster (Push from names the source it carries; DTLS
    encrypted; the sending broadcaster opens the connection). A **demux** row takes
    one program of an MPTS source (e.g. an IRD's) by program number, so
    each program becomes its own source and channel. The **Targets** sheet
    holds one row per output (a slicer's or multiviewer's input) with the
    channel it starts on, from Paths or already in ZEN, so many targets
    share a channel without repeating its source. An existing target's
    channel is left to the router. Cluster-wide
    defaults sit on their own sheet, with dropdowns, required columns marked
    and a note on every column. The Clusters and Broadcasters sheets create
    manual and AWS clusters, and broadcasters in manual clusters. ZEN
    launches an AWS cluster's broadcasters, so those are added in ZEN.
    A cluster's Alerting profile column sets its own events profile, which
    its broadcasters' events use.
    The Tags sheet creates access tags, before anything that uses them.
  - **Download** it empty, as a filled-in example, or as an export of an
    account (never with passphrases): one Paths row per channel, and its
    targets on the Targets sheet.
  - **Plan:** upload it to see create, update (old → new), unchanged or
    can't-do for every object, with port clashes and unknown names caught.
    Nothing is sent to ZEN.
  - **Apply:** dry-run or apply the plan, part by part: tick Tags,
    Clusters, Broadcasters, Paths and Targets, so a first pass can create the
    clusters before the paths are ready. Rows with errors are left out
    rather than stopping the rest. It re-checks ZEN first, then creates
    in dependency order in the background, 4 at a time. It never deletes or clears a field, and a
    failure skips only what depends on it. Re-running is safe, and every
    request is audited with secrets masked. Afterwards you can download the
    workbook with the new ZEN IDs filled in. The ZEN key's role needs
    **Write on Broadcaster Cluster and Broadcaster** to create sources.
    Workbooks that use more than one access tag need the account's
    optional **admin key** (Administrator, not Read only): a role-limited
    key sees only its own tag and can't create tags. When an account has
    one, workbook export, plan and apply use it; nothing else does.
- 🧪 **Dry-run mode**: a toggle that skips the API call but still writes an
  audit event.
- 📜 **Two audit trails**: *Actions* records every enable, disable, mute and
  assign with the actor, HTTP status and response. *Admin Activity* records
  user, account and sync events. **My History** shows each user their own
  actions.
- 🔄 **Live without hammering ZEN**: open pages poll every 30 s, but an account
  syncs at most once per `ZEN_SYNC_INTERVAL`, shared by every viewer. When
  objects are added or removed in ZEN Master, the page offers a reload instead
  of rearranging under your cursor.

## 🚀 Live Deployment

Deployed on the homelab Utility Pi and fronted by Caddy, behind the Authentik
gate (`slicer-tools` group), at **[zixi.telcomjj.com](https://zixi.telcomjj.com)**
*(LAN only)*.

## 🏗️ Architecture

| Layer            | Tech                                                |
|------------------|-----------------------------------------------------|
| Web framework    | Flask 3 + Jinja2                                    |
| ORM & migrations | SQLAlchemy 2 + Alembic                              |
| Auth             | Flask-Login + Flask-WTF (CSRF) + argon2             |
| Database         | SQLite (single-file, volume-mounted)                |
| Frontend         | Server-rendered HTML + HTMX 2 (no build step)       |
| Crypto           | `cryptography` (Fernet at rest)                     |
| ZEN Master API   | `requests`, `x-api-key` header, v2 REST             |
| WSGI server      | gunicorn                                            |
| Runtime          | Python 3.12 in a slim Debian container              |
| Package manager  | [uv](https://docs.astral.sh/uv/)                    |
| Reverse proxy    | Caddy (homelab-utility stack) with Cloudflare TLS   |
| Auth gate        | Authentik forward auth (homelab-utility stack)      |

### How it talks to ZEN Master

`app/zen/client.py` wraps the parts of the
[ZEN Master API](https://api.zen.zixi.com/v2) the console uses:

| Call                                           | Used for                        |
|------------------------------------------------|---------------------------------|
| `GET /sources`, `/channels`, `/targets` (paged) | Sync                           |
| `GET /sources/{id}`, `/channels/{type}/{id}`, `/targets/{type}/{id}` | Refresh; also each enabled target at sync, for its live status |
| `PUT` the same paths with `is_enabled` / `muted` / `muted_until` | Enable, Disable, Mute, timed Mute, Unmute |
| `PUT /targets/assignToChannel`                 | Assign to channel               |
| `GET /sources/{id}/preview.jpg`                | Thumbnails (cached 10 s)        |
| `GET /sources/{id}/stats`, `GET /targets/{type}/{id}/stats` | Statistics charts (cached 30 s) |
| `PUT /channels/passthrough/{id}` with `sources` | Router take                    |
| `POST /sources/{id}/scte35`                    | Insert a SCTE-35 message        |
| `GET /scte35?source_id=`                       | SCTE-35 log, last 6 hours       |

`GET /channels` and `GET /targets` return lists grouped by key (`delivery`,
`publishing_target`, ...) that differ from the per-type paths (`passthrough`,
`http`, ...). `app/zen/catalog.py` maps between them.

## 🗂️ Data model

| Table           | Purpose                                                       |
|-----------------|---------------------------------------------------------------|
| `users`         | Login accounts (admin flag, active flag)                      |
| `zen_accounts`  | ZEN Master accounts: API base, encrypted API key, sync state  |
| `user_accounts` | Many-to-many: which users work with which accounts            |
| `zen_objects`   | Sources, channels and targets as last synced: status, alerts, links |
| `route_locks`   | Router destinations (or by-target outputs) locked against takes |
| `workbook_uploads` | Uploaded workbooks kept encrypted between Plan and Apply (24 h) |
| `apply_runs`, `apply_items` | Each workbook apply or dry run, and what happened to each object |
| `audit_events`  | Action history (per-user history + admin log)                 |
| `admin_events`  | User / account CRUD and sync events                           |

## 🧑‍💻 Developing on this repo

Prerequisites: Docker Desktop, [uv](https://docs.astral.sh/uv/), Python 3.12.

```bash
uv sync
cp .env.example .env
uv run python -c "import secrets; print(secrets.token_urlsafe(32))"   # SECRET_KEY
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"  # FERNET_KEY

# Dev overlay: runs migrations, hot-reloads code, Flask in debug
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
curl http://localhost:5052/health
```

Tests and lint run on the host:

```bash
uv run pytest -v
uv run ruff check . && uv run ruff format --check .
```

The tests run against `tests/fake_zen.py`, an in-memory ZEN Master served
through a fake `requests.Session`, so they need no network or API key.

The create and edit forms come from `app/zen/form_schemas.json`, generated
from ZEN Master's OpenAPI spec. When Zixi publishes a new spec version,
regenerate it and commit the result:

```bash
uv run python scripts/build_form_schemas.py path/to/ZenAPI.json
```

## 🏠 Running your own instance

```bash
cp .env.example .env    # fill in SECRET_KEY, FERNET_KEY, BOOTSTRAP_ADMIN_*
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build
curl http://localhost:5052/health
```

Sign in with the bootstrap admin, open **ZEN Accounts → Add Account** and paste
an API key from ZEN Master (**Settings → API Keys**). The key's role and tags
decide what the console can see and change. Every compose command for this
instance needs both `-f` flags.

## 🚢 Production deployment

Runs on the Utility Pi as the Git-backed Portainer stack
`zixi-control-console`, on the shared `auth-net` network with Caddy (no host
port). Portainer is the only thing that deploys it. The secrets are the
stack's environment variables in Portainer.

**`.github/workflows/deploy.yml`** runs on every push to `main`, on every `v*`
tag, and on demand (`gh workflow run deploy.yml`):

1. **Build:** on GitHub's arm64 runner, with `APP_VERSION=$(git describe
   --tags)` baked into the image, pushed to
   `ghcr.io/jj358mhz/zixi-control-console` as `:latest`, `:sha-<short>`, and
   `:<version>` on tags.
2. **Deploy:** the runner joins the tailnet as an ephemeral `tag:ci` node
   (Tailscale) and SSHes into the Pi on port 22; nothing on the home network
   accepts inbound connections, and the tailnet policy allows only port 22
   (homelab-network#21). On the Pi it calls the stack's Portainer webhook on
   `localhost:9443`. Portainer pulls the repo and the image (`pull_policy:
   always`) and recreates the container. The step waits until the container
   reports this build's commit and version and is healthy, then prunes old
   images.

Portainer stack settings: Git repository `main`, `docker-compose.yml`, the
webhook on, **re-pull image** and **force redeployment** on (a tag push has
the same commit as the merge before it), and polling off (a poll could redeploy
before the new image is pushed). Don't use `docker compose up --build` on the
Pi: a stack started outside Portainer, or built from a stale copy, is what
this setup replaces.

Repo secrets:
- `TS_OAUTH_CLIENT_ID`, `TS_OAUTH_SECRET`: the Tailscale OAuth client
  (Auth Keys write, `tag:ci`), from 1Password "Tailscale OAuth - GitHub deploys".
- `DEPLOY_HOST`: the Pi's tailnet address. `DEPLOY_USER`, `DEPLOY_SSH_KEY`: the
  deploy key, whose public half is
  `deploy_ssh_keys/ci_keys/github-actions_zixi-control-console.pub` in
  ansible-homelab (installed on the Pi only, and limited to tailnet sources).
- `PORTAINER_WEBHOOK_ID`: the ID at the end of the stack's webhook URL
  (Portainer → Stacks → zixi-control-console → Webhook).

### First-time setup on the Pi

In Portainer, add a stack from the Git repository
(`https://github.com/jj358mhz/zixi-control-console`, `main`,
`docker-compose.yml`), with the webhook, re-pull image and force
redeployment on. As its
environment variables, set `SECRET_KEY`, `FERNET_KEY`, `BOOTSTRAP_ADMIN_EMAIL` and
`BOOTSTRAP_ADMIN_PASSWORD`, plus `AUTHENTIK_GATE_SECRET` (the same value as
Caddy's). **Back up `FERNET_KEY`**: without it, every stored ZEN API key has to
be entered again.

### Branding Authentik to match

The console's mark lives in `app/static/brand/` (regenerate with
`uv run --with pillow python scripts/make_brand.py`). Upload these in
Authentik's admin interface so its sign-in matches the console:

| Where in Authentik | Field | File |
|---|---|---|
| Applications → Applications → the console → Edit | Icon | `icon-512.png` |
| Flows → the console's authentication flow → Edit | Background | `background.svg` |
| System → Brands → Edit (affects every app on that brand) | Logo / Favicon | `wordmark.svg` / `mark.svg` |

## 🏷️ Releasing

Same flow as csl-slicer-console:

1. Work on a branch and open a PR. In the PR, bump `version` in
   `pyproject.toml` (and `uv lock`), and move `[Unreleased]` in `CHANGELOG.md`
   to the new version.
2. Merge to `main`. CI has passed, and the deploy runs.
3. Tag the merge and publish the release. The tag push builds and deploys
   again, so the running version reads as a clean `vX.Y.Z`:

```bash
git checkout main && git pull
git tag -a v0.2.0 -m "v0.2.0"
git push origin v0.2.0
gh release create v0.2.0 --title "v0.2.0 — <one-line summary>" --notes-file <notes.md>
```

Release notes use the CHANGELOG section's headings (🚀 Added, 💄 Changed, 🐛 Fixed,
📚 Docs) and end with a **Full Changelog** compare link.

## ⚙️ Environment

| Variable                   | Default                        | Purpose |
|----------------------------|--------------------------------|---------|
| `SECRET_KEY`               | (required)                     | Flask sessions |
| `FERNET_KEY`               | (required)                     | Encrypts API keys at rest |
| `DATABASE_URL`             | `sqlite:////app/data/zixi-control-console.db` | |
| `BOOTSTRAP_ADMIN_EMAIL`    | `admin@example.com`            | First admin, created while `users` is empty |
| `BOOTSTRAP_ADMIN_PASSWORD` | (unset)                        | |
| `ZEN_API_BASE`             | `https://api.zen.zixi.com/v2`  | Default for new accounts |
| `ZEN_SYNC_INTERVAL`        | `30`                           | Min seconds between page-triggered syncs of one account |
| `ZEN_TIMEOUT`              | `15`                           | Seconds per ZEN Master call |
| `AUTHENTIK_GATE_SECRET`    | (unset)                        | Enables Authentik single sign-on |
| `WEB_PORT`                 | `5052`                         | Host port for the dev and local overlays |

## 🛣️ Next up

- Live events
