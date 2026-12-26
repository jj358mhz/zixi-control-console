# Changelog

All notable changes to **zixi-control-console** are documented here.
The format loosely follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### 🐛 Fixed
- Portainer no longer builds the image on the Pi. The production compose file
  had kept `build:` for the local overlay, so Portainer compiled from source
  before pulling the published image. `build:` now lives only in the local
  and dev overlays.
- A release tag now redeploys. The deploy waits for this build's version, not
  just its commit, and the Portainer stack forces redeployment. The v0.0.68
  tag deploy had reported success while the container kept the main build.

## [0.0.68] - 2026-12-25

### 🧹 Changed
- Portainer now deploys the console. GitHub Actions builds the arm64 image
  (version baked in) and pushes it to `ghcr.io/jj358mhz/zixi-control-console`,
  then calls the Portainer stack's webhook from the Pi. The stack runs the
  published image (`pull_policy: always`) instead of building from a clone.
  Before, the workflow ran `docker compose up --build` from `~/git` on the Pi,
  so Portainer's own copy of the stack fell 70 commits behind. The local and
  dev overlays still build from source.

## [0.0.67] - 2026-12-22

### 🧹 Changed
- Tests and two help-text examples use made-up cluster, broadcaster and
  target names (`EDGE`, `NEW-1`, `new-bx-1`, `OUT001`), per the repo's naming
  rule. No change to behaviour: the console never depends on name prefixes.

## [0.0.66] - 2026-12-22

### 🧹 Changed
- Tests use a neutral made-up tag and file name (`team-a`) throughout, as the
  repo's naming rule asks. No change to the app.

## [0.0.65] - 2026-12-22

### 🐛 Fixed
- **Zixi push sources now send the source's name as `input_id`**, which is
  what `POST /sources/broadcasterPush` wants (confirmed by Zixi), not its
  stream ID. So a push row no longer waits for its Push from source to be in
  ZEN: the sending broadcaster comes from that source's row on this sheet
  (its Source broadcaster, or its cluster's default), and apply creates the
  source first, then the push, in one run. A row still waits if that source's
  cluster or broadcaster is created by this workbook. A Push from source whose
  rows all have errors makes the push row an error, as for demux.

## [0.0.64] - 2026-12-22

### ✨ Added
- **Zixi push sources in the workbook.** A new Source SRT mode, "Zixi push /
  PUSH", creates a source that another cluster's broadcaster pushes in
  (`POST /sources/broadcasterPush`). The new **Push from** column names the
  source it carries; the plan takes the sending broadcaster and the stream ID
  from that source in ZEN, and sets encryption to `auto` (DTLS). The sending
  broadcaster opens the connection, so a site pushing out needs no inbound
  rules. Push from must be on another cluster and already in ZEN: while this
  workbook still creates it the row waits, so plan again after that apply. If
  its row has errors, the push row says so. Port, host, passphrase,
  multicast, NIC, FEC and stream ID stay blank. Plan compares existing push
  sources, and export writes them back with Push from filled in.

### ✨ Changed
- **API forms follow ZEN Master's 2026.10.20 spec** (was 2026.04.07): new
  fields such as `external_id` and `billing_tag` on sources and
  `verify_srt_stream_id` on SRT targets, and the TAMS target.
  `scripts/build_form_schemas.py` now reads the YAML spec too
  (`uv run --with pyyaml`).

## [0.0.63] - 2026-12-22

### ✨ Changed
- **Workbook SRT mode labels say PUSH or PULL.** Each Source and Target SRT
  mode pairs the SRT role on Zixi's side with ZEN's push or pull: "Listener /
  PUSH", "Caller / PULL", "UDP / PUSH", "RTP / PUSH", "Zixi pull / PULL" for
  sources, "Listener / PULL" and "Caller / PUSH" for targets. The column notes
  say who calls whom, and the Guide sheet explains how push/pull relates to
  SRT's Caller and Listener. Workbooks with the old labels ("Listener (sender
  calls in)" and so on) still read and plan exactly as before; export writes
  the new ones.

## [0.0.62] - 2026-12-18

### 🐛 Fixed
- **Demux rows whose MPTS row has errors** were planned as ready. Apply leaves
  the MPTS out, so ZEN refused each program for want of its MPTS, and its
  channel and targets were skipped. Now such a row is an error on the plan,
  "its MPTS source “X” has errors on Paths row N", and so is every row
  sharing its source. Targets starting on its channel say so too. An MPTS
  source already in ZEN is still enough.

## [0.0.61] - 2026-12-18

### ✨ Added
- **Alerting profile on the Clusters sheet.** The cluster's own events
  profile ("Events Configuration Profile" in ZEN Master). Broadcasters have
  no profile of their own, so their events (status, licence, CPU, bandwidth)
  follow their cluster's. Until now the workbook set a profile only on
  sources, channels and targets, through the Defaults sheet.
  - Sent when the console creates a cluster, and compared and updated on an
    existing manual cluster. Blank: ZEN's default for a new cluster,
    unchanged for an existing one.
  - A name that isn't in ZEN is an error on the row.
  - Live replies give the profile as a nested `alertingProfile` object, not
    the spec's `alerting_profile_id`; both are read. A reply with neither is
    never counted as a change.
  - Export fills the column.

## [0.0.60] - 2026-12-16

### ✨ Added
- **Targets sheet.** One row per output, such as a slicer's or multiviewer's
  input: Target name, Cluster, **Starting channel**, mode, host, port,
  passphrase, stream ID, latency, encryption, access tags, PID mapping and
  SCTE-35 PID. Blank cells take the cluster's Defaults, as on Paths.
  - Many targets start on one channel without repeating its source's cells
    on every row.
  - The starting channel can be on the Paths sheet or already in ZEN, and
    must be on the target's cluster. A new channel is created first.
  - It's only where a **new** target starts. An existing target stays on
    whatever channel the router has put it on; its other settings are still
    compared and updated.
  - Target names must be unique across Paths and Targets. Listener ports are
    checked across both, per cluster.
  - **Targets** is its own part on the Apply form, after Paths. A target
    whose new starting channel isn't in the apply is skipped, with the reason.
  - The downloaded workbook with ZEN IDs fills each Targets row's ZEN target
    ID.
  - Older workbooks without the sheet still read, and target cells on Paths
    rows still work.

### 🔁 Changed
- **Export** writes one Paths row per channel (source and channel) and puts
  every SRT target on the Targets sheet, starting on its current channel.
  Before, each target was its own Paths row repeating the source.

## [0.0.59] - 2026-12-16

### ✨ Added
- **Zixi pull sources in the workbook.** A new Source SRT mode, "Zixi pull
  (Zixi pulls)", creates a source that pulls a stream from another Zixi
  broadcaster (`POST /sources/broadcasterPull`), such as a provider's.
  - Source remote host is the broadcaster to pull from (ZEN takes up to three,
    comma-separated); Source port defaults to 2088; Source passphrase is the
    stream's password; latency comes from the row or the cluster's Defaults.
  - A new optional **Source stream ID** column names the stream on that
    broadcaster. The plan needs it on a Zixi pull row and refuses it on any
    other row.
  - Plan compares an existing Zixi pull source (host, port, stream ID,
    latency…) and export writes it back, so re-applying finds it unchanged.
  - Older workbooks still read. Their Lists sheet lacks the new mode, so type
    it in, or download a fresh template.

## [0.0.58] - 2026-12-16

### ✨ Added
- **Admin key for workbooks.** Each ZEN account can hold an optional third
  key, an administrator key with write access, used only to export, plan and
  apply workbooks. Sync, the router and every other page keep the main key.
  - Why: on a live ZEN Master, a role-limited key lists only its role's own
    tag, and creating a tag is refused ("Unauthorized") even with Write on
    Tags in the role. So a workbook using any other tag planned that tag as
    new, failed to create it, and skipped every row using it.
  - Set, test, show (masked, with its expiry) and remove it under ZEN
    Accounts, like the events key.
  - The plan page says which key it read ZEN with. When the Tags part has
    creates and the account has no admin key, it warns that ZEN will refuse
    them and links to the account's Edit page.

## [0.0.57] - 2026-12-16

### ✨ Added
- **Log SCTE-35 column on the Clusters sheet.** Yes sets the cluster's "Log
  SCTE-35 reports" (`configure_scte_reports`, broadcasters 13.1.40262 and
  newer) when the workbook creates a Manual or AWS cluster. On an existing
  Manual cluster a different value plans as an update. Blank leaves ZEN's
  default on a new cluster and changes nothing on an existing one. Export
  fills the column, and older workbooks without it read as before.

- **Apply part by part.** The plan page lists the workbook's parts (Tags,
  Clusters, Broadcasters, Paths), each with what it would create or update,
  and Apply runs only the ones ticked. Until now Apply was offered only when
  the whole plan had no errors.
  - A part can be applied while other parts, or some of its own rows, have
    errors: rows with errors are left out and counted on the page.
  - A part is greyed out when it has nothing to do, or when a problem
    stops it (a missing sheet or column, or a second Defaults row for a
    cluster). Problems with the whole workbook still stop every part.
  - Anything that needs a new cluster or tag from a part that isn't ticked
    is skipped with "its cluster … isn't in this apply".

### 🐛 Fixed
- **Plan counts** showed a cluster or broadcaster row with errors as a
  create. It now counts as can't-do.
- A broadcaster whose cluster row has errors said the cluster "isn't in
  ZEN or on the Clusters sheet". It now says the cluster has errors on the
  Clusters sheet.
- **Require elastic IP: Yes** on a new AWS cluster was sent to ZEN as
  `false`. Yes/No cells are read as true/false, and the planner compared
  them with the text "Yes".

## [0.0.56] - 2026-12-16

### ✨ Added
- **Demux sources in the workbook** (#56). Two new Paths columns, **Demux
  from** and **Demux program**, turn a row into a source that takes one
  program of an MPTS source (`POST /sources/demux`), such as one service of
  an IRD's multicast feed. Each program can then have its own channel and
  router input.
  - The MPTS source goes on its own source-only row (or already exists in
    ZEN), on any row of the sheet.
  - Plan checks that the MPTS source exists and isn't a demux itself, that
    the program number is 1–65535, and that the demux row leaves the input
    cells (SRT mode, port, host, multicast, NIC, FEC, PID mapping) blank.
    A new demux source notes its program and MPTS source on the plan.
  - Apply creates every other source first, then the demux sources with
    their MPTS source's id. Existing demux sources plan as updates or
    unchanged, and export writes them back as demux rows.
  - The Guide sheet explains demux rows. Older workbooks without the
    columns still read as before.

## [0.0.55] - 2026-12-16

### ✨ Added
- **Events tab** (#63). ZEN Master's events log for every account you can
  see, newest first, over 6 hours, 24 hours or 7 days.
  - Filter by type (error, warning, success, info, user action), each with
    its count, or search messages, details, error codes and object names.
  - Each event names its object and links to it: the console's page for a
    source, channel or target, and the Clusters page for a broadcaster or
    cluster. Objects the console doesn't hold show their type and ZEN id.
  - Shows the newest 500. Accounts with no events key, or whose read failed,
    are named above the table.
- **Recent events on the Overview** (#63): the newest 10 errors and
  warnings of the last 24 hours, under Needs attention, with a link to the
  Events tab. It loads after the page and refreshes every 2 minutes, apart
  from the 30-second status poll.
- An account's whole events window is read at most once a minute per
  worker, shared by the Overview and the Events tab.

## [0.0.54] - 2026-12-15

### 💄 Changed
- **ZEN Accounts table.** Each key (API, Events) gets its own line with its
  masked key, expiry date and days left. The events key now warns when it is
  close to expiry, like the API key. The API base sits under the account
  label and object counts stack, so the table fits without wrapping and the
  actions stay on screen.

## [0.0.53] - 2026-12-15

### ✨ Added
- **Events key** (#63). Each ZEN account can have a second API key, used
  only to read the events log. ZEN Master shows events only to
  administrator keys, so this one is created with **Read only** and
  **Administrator** ticked. It can read the whole account and change
  nothing, while the main key stays limited by its role.
  - Set or remove it under ZEN Accounts → Edit, with its expiry date. It is
    stored encrypted and shown masked, and changes are recorded in Admin
    Activity.
  - **Test** on ZEN Accounts also checks the events key.
  - Every Events panel (sources, channels, targets, broadcasters) uses it
    when it's set. An empty panel on an account without one says to add it.

### 🐛 Fixed
- **Events paging matches live ZEN Master,** which sends events newest
  first, not oldest first as its docs suggest. A full page is kept and the
  next request ends at its oldest event, so no request is wasted. An
  oldest-first reply is still handled.

## [0.0.52] - 2026-12-15

### ✨ Added
- **Broadcaster events.** Each broadcaster on the Clusters page has an
  **Events** link next to Setup. It opens that broadcaster's events from
  ZEN Master's log (`GET /events?broadcaster=<id>`), such as CPU and memory
  alerts. It has the same 6h / 24h / 7d ranges and newest-first reading as
  the source, channel and target panels. Like those, it shows nothing until
  the account's API key can read events.

## [0.0.51] - 2026-12-15

### 🐛 Fixed
- **Events panels read the newest events first.** ZEN Master pages its
  events log oldest first, so on a busy object the console's request limit
  filled up with the oldest events in the window and missed the newest,
  while saying older ones were left out. The console now walks the window
  backwards in time slices, sized from how dense the events are, so when it
  stops early, what's missing really is the oldest. Filtered reads may now
  take up to 5 requests (was 3).

### 📝 Docs
- README: Next up drops GCP, Azure and Linode clusters (#54, closed: only
  AWS is used) and adds the Overview events log (#63).

## [0.0.50] - 2026-12-15

### ✨ Changed
- **Overview layout** (#63): status cards on the left and Needs attention
  on the right, like ZEN Master's dashboard, stacked on narrow screens.
  - **A count for every colour** in each status bar, good and unknown
    included, on a line under the bar.
  - **Muted counts** per row, broadcasters included.
  - **How long each alert has been active** (e.g. `CPU 2h`), from the
    alert's start time in ZEN Master.
  - The Account column in Needs attention shows only when more than one
    account is visible.

### 🔍 Found
- **The events log needs a different key.** With a 24-hour or 7-day
  window, filtered or not, the console's current key gets no events
  from `GET /events`, while ZEN Master's own page shows over 100.
  A Recent Events panel waits on a key whose role can read events.

## [0.0.49] - 2026-12-15

### ✨ Added
- **Workbook: create access tags** (#55). A new, optional **Tags** sheet
  lists access tags by name, with a Priority column. A tag that isn't in
  ZEN Master plans as a create; a changed Priority plans as an update.
  - Tags are applied first. Clusters, Defaults and Paths rows can use a new
    tag in the same workbook: the plan holds a placeholder, and apply swaps
    in the tag's real id once it exists.
  - If ZEN refuses a tag, everything that uses it is skipped and the rest
    carries on. The plan page says up front that creating tags needs
    **Write on Tags** in the key's role.
  - A row whose only tags are new gets a warning: a ZEN role has one tag,
    so no role, the console's included, would see that object.
  - Exports fill the Tags sheet. Workbooks without one still plan.

### 🐛 Fixed
- **Overview:** the Broadcasters label no longer runs into its count.
- The workbook Guide no longer calls the Clusters sheet "for reference".

## [0.0.48] - 2026-12-15

### ✨ Added
- **Workbook: create AWS clusters** (#54). The Clusters sheet gains AWS
  columns:
  - AWS account (by name), VPC, subnets, security groups, key pair,
    instance type, root disk, AMI, elastic IPs and require-elastic-IP
  - broadcaster version, broadcaster API user and password, and the
    activation key
  A new AWS row is planned and applied as `POST /clusters/aws`, with every
  missing field and an unknown AWS account caught at plan. The password and
  activation key are never exported and are masked in the audit log.
  Creating an AWS cluster launches nothing: ZEN Master starts EC2 instances
  only when broadcasters are added. Existing AWS clusters are only checked,
  as before. Exports fill the AWS columns, without secrets.

### 🔒 Safety
- **The workbook never adds broadcasters to a cloud cluster.** A
  Broadcasters row aimed at an AWS (or other cloud) cluster, existing or
  new, is refused at plan: ZEN Master would launch a billed cloud instance
  for it. Add those in ZEN Master.

### Changed
- The Clusters sheet's notes for access tags, DNS prefix, auth mode, DTLS
  and HTTP port now apply to every new cluster, not only manual ones. GCP,
  Azure and Linode clusters are still created in ZEN Master.

## [0.0.47] - 2026-12-14

### ✨ Added
- **Broadcasters on the Overview** (#63).
  - Each account's card has a Broadcasters row with a status bar and
    bad / warning / pending / disabled counts, as for sources, channels and
    targets. It links to the Clusters page.
  - Broadcasters that are bad or warning are in **Needs attention** with
    ZEN Master's reason (e.g. "CPU") and their cluster. Muted ones sort
    last, as for other objects.
  - The broadcaster list is read from ZEN Master and kept for 60 s, shared
    with the Clusters page. A failed read is kept too, so the polling
    Overview doesn't wait on ZEN Master each time. If the list can't be
    read, the row says so and the rest of the Overview is unaffected.

## [0.0.46] - 2026-12-14

### ✨ Added
- **Add and edit broadcasters in manual clusters** (admins; #58, part 2).
  - **Add broadcaster** on each manual cluster, and **Edit** on each of its
    broadcasters.
  - The form covers name, role (primary or backup), public and private IP,
    API user and password, SSH key (picked by name), enabled and maintenance.
  - It checks for duplicate names and invalid IPs. The review page shows
    exactly what's sent, with the role and SSH key by name.
  - Edits send only the changed fields. The API password is kept unless you
    type a new one.
  - Dry-run aware and audited, with the password masked.
  - Broadcasters in cloud clusters stay in ZEN Master, and a broadcaster
    can't move to another cluster.

### 🐛 Fixed
- **Broadcaster Setup:** a NIC named by its own IP shows the IP once.
- **Clusters page:** a broadcaster's links wrap between links, not inside
  "ZEN ↗".

## [0.0.45] - 2026-12-14

### ✨ Added
- **Broadcaster setup on the Clusters page** (#58, part 1). Each
  broadcaster has a **Setup** link that opens its settings under its row,
  read from ZEN Master (`GET /broadcasters/{id}`) when opened:
  - general: cluster, role, state, enabled, maintenance, event profile
  - network: public and private IP, the hostname ZEN assigned, location,
    NICs, Zixi and DTLS ports, bandwidth limits
  - access: API user, SSH key by name, SSH tunnel state and port
  - software: version, OS, platform, transcoding, AgentZ and its last
    report, the DTLS certificate and any problem with it
  - cloud settings, when the broadcaster has them
  The API password only shows as Set or Not set. The licence, host id and
  the cluster's secrets in the reply are never shown.

## [0.0.44] - 2026-12-14

### 🐛 Fixed
Found while verifying broadcaster create against a live ZEN Master (#53):
- **Workbook plan tiles** count Clusters and Broadcasters rows too. A
  workbook with only those rows showed "0 create" above a plan that
  created them. A tile now shows how many cluster and broadcaster rows
  there are, next to the paths.
- **Raw views** no longer mask ids that point at a key, such as a
  broadcaster's `remote_access_key_id`. The keys themselves stay masked.
- **Workbook page** no longer says only the Defaults and Paths sheets are
  planned.

### 📚 Docs
- Broadcaster create is now verified live. ZEN Master returns a
  broadcaster's `api_password` as sent, and re-planning an applied
  workbook shows the broadcaster as unchanged.

## [0.0.43] - 2026-12-14

### 🐛 Fixed
- **Workbook broadcasters: the remote access key is an SSH key.** The
  Broadcasters sheet's "Remote access key" column was looked up among ZEN
  Master's Remote Access profiles. A broadcaster's `remote_access_key_id` is
  an SSH tunnel key (Configuration → SSH Security & Keys, `GET
  /access_keys`), so the name is now looked up there, in plans and in
  exports. The column's help and the error name the right page. The API
  key's role needs read access to those keys.
- **Edit review pages** show "—" for a field with no current value, not
  `null`.

## [0.0.42] - 2026-12-14

### ✨ Added
- **Cluster setup on the Clusters page.** Each cluster has a **Setup**
  section, read from ZEN Master (`GET /clusters/{id}`) when opened:
  - general settings: type, region, DNS prefix, access tags, alternate
    cluster, event profile, termination protection
  - access and security: auth mode, DTLS, unmanaged inputs and outputs,
    external auth
  - ports, bandwidth and transcode limits, load balancing, SCTE-35 reports,
    AgentZ
  - billing codes, and for cloud clusters the instance, network and image
    settings
  Passwords, keys and the activation key only show as Set or Not set.
- **Create and edit manual clusters** (admins). **New cluster** on the
  Clusters page, and **Edit** on each manual cluster. The form covers what
  ZEN Master needs (name, DNS prefix, access tags, auth mode, DTLS, HTTP
  port) plus the common options. It checks names, DNS prefixes and the
  global password, then shows exactly what's sent before anything goes to
  ZEN Master. Edits send only the changed fields. Both honour dry run and
  are audited, with the global password masked. Cloud clusters stay in ZEN
  Master.
- **Raw view for clusters** (admins), secrets masked, like the broadcaster
  one.

### 🔒 Security
- A cloud cluster's `user_data` (its start-up script) is masked wherever
  replies are shown or logged.

## [0.0.41] - 2026-12-14

### 📚 Docs
- **CLAUDE.md** for working on the repo:
  - the public-repo rule
  - commands, including formatting the whole repo and checking migrations
  - the release flow
  - the layout and conventions
  - ZEN Master API behaviour found on live accounts
- **README Next up** links the follow-up issues #53 to #56. The workbook
  issue #32 is closed, now that commissioning from a workbook works end to
  end.

## [0.0.40] - 2026-12-11

### ✨ Added
- **Workbook: manual clusters and their broadcasters** (#32). The
  **Clusters** and **Broadcasters** sheets are now planned and applied,
  not just reference.
  - **New Clusters columns:** Access tags, DNS prefix, Auth mode, Global
    password, DTLS, HTTP streaming port.
  - **New manual clusters:**
    - DNS prefix comes from the name if blank, and is checked for
      uniqueness.
    - Auth mode defaults to ZEN Master, and the HTTP port to 7777.
    - **DTLS and at least one tag are required.**
  - **Existing clusters:** manual ones are updated when tags, auth mode,
    DTLS or port differ. Cloud ones (AWS, GCP, Azure, Linode) are only
    checked to exist, and missing ones are reported as created in ZEN
    Master.
  - **New Broadcasters columns:** Role (Primary/Backup), API user, API
    password, Remote access key (by name from ZEN's list).
    - A new broadcaster needs all three of the user, password and key.
    - Existing ones are updated when their IPs, role, user, password or
      key differ.
    - ZEN can't move a broadcaster between clusters, so that's an error.
- **Paths that wait.** A path on a cluster or broadcaster the same
  workbook creates shows as **Waits**, not an error. Apply creates the
  clusters and broadcasters first, then you plan again to add those
  paths.
- **Apply order:** clusters, then broadcasters (pointing at the new
  cluster's id), then sources, channels and targets.
- **Export** fills the new cluster and broadcaster columns. API and global
  passwords are never exported.

### 🔧 Changed
- A workbook without Clusters or Broadcasters sheets still plans.

## [0.0.39] - 2026-12-11

### 🐛 Fixed
- **Deleted objects reappeared after the next sync.** ZEN Master keeps
  listing an object for a few seconds after it's deleted, so a sync in
  that window put the console's copy back, sometimes as *Pending*.
  - Sync now skips objects deleted from the console within the last
    5 minutes.
  - After that, an object ZEN still lists wasn't really deleted, and it
    returns as before.

## [0.0.38] - 2026-12-11

### 🐛 Fixed
- **Workbook apply: unencrypted targets.** ZEN Master only accepts
  `aes128`, `aes192` or `aes256` for a target's encryption, and refused
  `"none"`. An unencrypted target now leaves the field out. Found by the
  first live apply on the dev Zixi.
  - The plan refuses to turn an existing target's encryption off, since
    ZEN's API can't. Do that in ZEN Master.
- **Workbook apply: failures show ZEN Master's own reason** on the run
  page, e.g. "Unauthorized (HTTP 500)" or "encryption: Invalid enum
  value", instead of only the HTTP status.

## [0.0.37] - 2026-12-11

### ✨ Added
- **Workbook apply** (#32). A plan with no errors now offers **Dry run**
  and **Apply to ZEN Master**. Apply needs a ticked "I've reviewed this
  plan" box.
  - **Re-checks first:** just before it starts, it reads ZEN Master and
    plans again. If anything changed since your plan, it stops and shows
    the new plan.
  - **Creates in dependency order:** sources, then channels pointing at
    their source's id, then targets pointing at their channel's id. It
    runs 4 at a time in the background, with a live progress page.
  - **Updates only what ZEN's update endpoints accept.** It never deletes
    and never clears a field.
  - **A failure skips only what depends on it**, and the rest carries on.
    Re-plan and apply again: what was created now shows as unchanged.
  - **Audited:** every create and update is in the audit log, with
    passphrases masked. Each run is in the admin log and listed under
    **Recent runs** on the Workbook page.
  - **Download:** after a run, get the workbook back with **ZEN source,
    channel and target IDs** filled in on each row.
- Uploaded workbooks are kept **encrypted** between Plan and Apply, and
  deleted after 24 hours.

## [0.0.36] - 2026-12-11

### 🐛 Fixed
- **Clusters page: Public IP and Outputs were wrong.** ZEN Master's live
  reply puts the public IP in `status.ip` and the counts in
  `status.inputs_count` / `outputs_count`, not where the API spec says.
  The `outputs` list comes back empty while the broadcaster has outputs.

### ✨ Added
- **Broadcaster table:** Disk (red at 90%+), In · Out bitrate, Version,
  Uptime, an AgentZ badge, a **ZEN ↗** link to the broadcaster, and its
  location and network on hover. Public and private IP share one column.
  All of it comes from the list call the page already makes.

### 🔒 Security
- Raw views and audit snippets mask anything shaped like a signed token
  (JWT). ZEN's broadcaster status carries one in `status.version`. The
  broadcaster Raw view also masks its licence and host id.

## [0.0.35] - 2026-12-11

### ✨ Added
- **Clusters page: Raw view per broadcaster** (admins). A **Raw** link
  under each broadcaster's name shows ZEN Master's replies as they come:
  its row from `GET /broadcasters`, and `GET /broadcasters/{id}`.
  - Use it to see which fields the live replies carry. ZEN's own page
    shows disk, bitrates, uptime, version and a public IP that the API spec
    doesn't document.
  - Secrets are masked.

### 🔒 Security
- Masking also covers `activation_key`, `auth_param` and `*credentials*`
  fields, which appear in cluster and broadcaster records. This applies
  in raw views and audit snippets.

## [0.0.34] - 2026-12-11

### 🔧 Changed
- **Workbook, Clusters sheet:** the **Type** choices are ZEN Master's own
  cluster kinds: **AWS, GCP, Azure, Linode** (ZEN launches the
  broadcasters in that cloud account) or **Manual** (you run them,
  on-prem or on your own cloud machines). This replaces AWS / On-prem and
  matches the console's Clusters page.
- **Export** now fills in each cluster's Type from ZEN, where it used to
  leave it blank.

## [0.0.33] - 2026-12-11

### 🔧 Changed
- **Clusters page:** a cluster that ZEN Master didn't launch in a cloud
  account is labelled **Manual** instead of "On-prem / manual". Manual
  clusters can run anywhere, including on EC2.

## [0.0.32] - 2026-12-11

### ✨ Added
- **Router → By target.** A second Router mode for one channel per feed,
  as Zixi recommends. Each feed (source) has its own pass-through channel,
  and targets such as slicers are the outputs.
  - Pick a feed for an output and **Take**: the target moves to that
    feed's channel (`PUT /targets/assignToChannel`). The feeds themselves
    don't change.
  - Works like the channel router: tally from the target's status, On air
    shows the feed channel and its source, and the preset arms the Take
    button. A take on an on-air output asks first. Dry-run mode, per-output
    locks, a 30 s refresh and an audit entry per take are included.
  - A filter box narrows the outputs, e.g. to `SLCE`.
  - ZEN's refusals, such as reassignment protection, are shown on the row.
- The Router page has **By channel / By target** tabs.

### 🐛 Fixed
- **Clusters page with a restricted API key.** When ZEN Master lists no
  clusters or broadcasters for the key, but the account's sources and
  channels use them, the page used to say "No clusters". It now shows them
  by id (e.g. `#4328`) with their ports and feeds, and explains that the
  key's role probably can't see clusters and broadcasters.

## [0.0.31] - 2026-12-11

### ✨ Added
- **Clusters page** (nav → Clusters). Read-only, read from ZEN Master and
  kept for 60 s, with a **Refresh** button. Per cluster:
  - **Broadcasters:** status, primary or backup, maintenance, public and
    private IP, CPU, RAM, input and output counts.
  - **Ports in use:**
    - Listening sources (SRT Listener, UDP, RTP) are listed per
      broadcaster, with any multicast group.
    - Listener targets are listed cluster-wide.
    - Clashes are flagged, as in the workbook plan.
  - **Feeds:** each pass-through channel with its source and the targets
    on it, plus sources that feed no channel.
  - Passwords and keys in ZEN's cluster and broadcaster records are never
    shown. The page uses a fixed list of fields.
- **MUX page** (nav → MUX). Pick a source and **Inspect** it to see what's
  inside its transport stream now:
  - SPTS or MPTS.
  - Each program's number, name, provider, PMT and PCR PIDs.
  - Each PID's type, details, bitrate and problems, with scrambled PIDs
    flagged.
  - Use it to find the program number and PIDs for a PID mapping profile.
  - It needs TR 101 290 analysis on the source in ZEN Master.
  - A source's detail page links to it.

## [0.0.30] - 2026-12-11

### ✨ Added
- **Workbook: one channel per feed.** A Paths row with **Target name**
  blank now plans the source **and its channel**, as Zixi recommends for
  routing: each feed (ABC, FOX, CBS, …) gets its own pass-through channel,
  and targets such as slicers are moved between those channels
  (Targets → Assign to channel). Rows with targets start them on a feed's
  channel. Feed rows that share a channel must agree on its source.
- **Export** writes a channel with no target as a source + channel row,
  instead of listing it as not exported.

### 🔧 Changed
- A row is now a source; a source and channel; or a source, channel and
  target. A target without a channel is an error. Leaving Channel name
  blank still means source only.

## [0.0.29] - 2026-12-11

### ✨ Added
- **Workbook: router inputs.** A Paths row with **Channel name** and
  **Target name** both blank is a **source only**: a feed (such as an IRD)
  that is switched onto channels later with the Router. It takes the
  cluster's Defaults like any other row. Export writes sources that feed
  no channel as source-only rows, instead of listing them as not exported.
- **Workbook: UDP and RTP sources.** **Source SRT mode** has two more
  choices, **UDP** and **RTP** (ZEN's `udpRtp` source), for IP feeds
  sent to a broadcaster. New optional Paths columns, before Notes, so
  columns A–V keep their letters:
  - **Source multicast group:** blank means unicast.
  - **Source input NIC:** the broadcaster interface to receive on.
  - **Source FEC:** RTP only.
  - **Source PID mapping profile:** works for any source, for example to
    take one program from an MPTS.
- **Plan checks for IP sources:**
  - UDP and RTP sources need a named broadcaster.
  - Multicast groups must be 224.0.0.0–239.255.255.255.
  - They can't have a passphrase, and FEC is RTP only.
  - Listening ports must be unique per broadcaster across SRT Listener,
    UDP and RTP sources, except that different multicast groups may share
    a port.
  - A source that exists in ZEN as another kind (SRT ↔ UDP) is reported,
    not changed.

### 🔧 Changed
- **Channel name, Target name and Target port** are no longer always
  required. Channel and target go together, and a row with a target needs
  its port.
- **Defaults' Source latency** is optional, so a cluster of only IP
  sources doesn't need one. An SRT row without a latency is an error.

## [0.0.28] - 2026-12-11

### 🐛 Fixed
- **Layout on phones and narrow windows.** The header's nav needed about
  1,200px on one row, so on an iPhone the whole page was laid out wider
  than the screen and slid off to the left.
  - **Header:** when the nav doesn't fit beside the brand, it moves to its
    own row and scrolls sideways. The current page's link is scrolled into
    view. On phones the email is hidden; Sign out stays.
  - **Page headers** (Sources, Targets, Router, ZEN Accounts and others)
    put the title on its own line under 900px, with the buttons wrapping
    below it.
  - **Tables** wider than the screen now scroll sideways under 900px.
    Before, their right-hand columns were cut off and couldn't be reached.
    Names and headings no longer break mid-word.
  - Phones get tighter page margins. Desktop layout is unchanged.

## [0.0.27] - 2026-12-11

### ✨ Added
- **Workbook: PID mapping profile and SCTE-35 PID for targets.**
  - **Target PID mapping profile:** a ZEN PID mapping profile, by name.
    Set it per cluster on **Defaults**, or override it per path on
    **Paths**. The plan resolves the name to its id and rejects names that
    aren't in ZEN.
  - **Target SCTE-35 PID:** the PID that carries SCTE-35 cues, per path,
    16–8190.
  - Both columns sit just before **Notes**, so columns A–T keep their
    letters. Headers are matched by name, so older workbooks still read.
  - **Export** writes both. **Plan** shows changes to them on existing
    targets, and blank cells leave them alone.
  - The console's target and source edit forms now offer PID mapping
    profiles as a dropdown.

## [0.0.26] - 2026-12-11

### 🐛 Fixed
- **Workbook plan: listener port checks follow broadcasters, not
  clusters.** A cluster with several broadcasters no longer gets false
  port clashes.
  - **Listener sources** listen on their named broadcaster, so a port
    only has to be unique on that broadcaster.
  - **Listener targets** listen wherever their channel runs, which can be
    any broadcaster in the cluster, so their ports stay unique across the
    cluster.
  - **A source and a target on the same port in one cluster** now get a
    **warning** instead of an error. They clash only if the channel runs
    on the source's broadcaster.
  - Caller sources and targets hold no listening port and are never
    checked.

## [0.0.25] - 2026-12-11

### ✨ Added
- **Per-path access tags.** The workbook's Paths sheet has an optional
  **Access tags** column (after *Target encryption*, so the columns before
  it keep their letters). Its comma-separated tag names **replace** the
  cluster's tags for that path's source, channel and target; blank keeps
  the cluster's.
  - **Plan:** reports unknown tag names on the row, shows a tag change as
    an update, and requires paths that share a source or channel to agree
    on tags.
  - **Export:** writes a path's tags to this column when they differ from
    its cluster's, instead of to Notes.

## [0.0.24] - 2026-12-10

### ✨ Added
- **Plan a workbook** (ZEN Accounts → Workbook → *Plan a workbook*). Upload
  a filled-in workbook, pick an account, and see what it would do, with
  **nothing sent to ZEN Master**:
  - Every path shows its source, channel and target as **Create**,
    **Update** (each changed setting, old → new), **Unchanged** or
    **Can't do**, with the reason. A summary counts paths and objects, and
    filters show one kind of result at a time.
  - Rows match ZEN objects by name. A blank cell keeps ZEN's value, and
    passphrases are never shown: a different one is reported only as
    "new value".
  - Checks include:
    - required cells, and values Excel mangled (e.g. `40005.0` is read as
      40005)
    - each cluster's Defaults row, and that the clusters, tags,
      broadcasters and alerting profiles exist in ZEN
    - SRT mode rules: a Caller needs a host, a Listener source needs a
      named broadcaster, encryption needs a passphrase
    - repeated Path IDs and target names
    - two listeners on one port in a cluster, in the sheet or already in ZEN
    - a name already used by another kind of object
    - a target whose reassignment protection would stop the move
  - Several paths may share one source and channel if their rows agree.
  - Objects in ZEN that the workbook doesn't mention are listed and left
    alone.
  - The workbook's own sheets can sit in a bigger workbook, in any column
    order and with or without the notes row. Formulas need saved values
    (open and save in Excel).
  - Each plan is recorded in the admin audit log. Uploads are capped at
    10 MB and 5,000 paths, and read with `defusedxml`.

## [0.0.23] - 2026-12-10

### ✨ Added
- **Commissioning workbook** (admins: ZEN Accounts → **Workbook**), the
  first step of [#32](https://github.com/jj358mhz/zixi-control-console/issues/32).
  An Excel workbook describing ZEN objects:
  - **Paths**: one row per signal path, an SRT source → pass-through
    channel → SRT target.
  - **Defaults**: one row per cluster for what its paths share (access
    tags, SRT modes, latency, max bitrate, broadcaster, encryption,
    protections). A blank cell in Paths takes the cluster's value.
  - **Clusters** and **Broadcasters**: where paths run, AWS or on-prem.
  - Dropdowns offer both SRT modes for sources (*Listener*, the sender
    calls in, or *Caller*, Zixi pulls) and targets (*Listener*, the
    receiver pulls, or *Caller*, Zixi pushes). Required columns are
    marked, every column has a note, and text columns stay text.
- Download it as an empty **template**, as an **example** with made-up
  names, or as an **export** of an account read from ZEN Master now. The
  export fills in ZEN ids, keeps only what differs from each cluster's
  defaults on the path rows, never includes passphrases, and lists
  objects that aren't SRT paths yet on a *Not exported* sheet. Exports
  are recorded in the admin audit log.

## [0.0.22] - 2026-12-10

### 🐛 Fixed
- **The Targets list's Live column showed only dashes.** Unlike sources,
  ZEN Master's `GET /targets` list leaves out each target's status, which
  only `GET /targets/{type}/{id}` returns. Each sync now reads it with one
  call per enabled target, four at a time and at most 100 per account. A
  target whose call fails shows a dash and the sync carries on. Disabled
  targets aren't read and show a dash.

## [0.0.21] - 2026-12-10

### ✨ Added
- **Live column on the Targets list**, like the one on Sources: each target
  shows the bitrate it is sending and how long it has been connected
  ("10.1 Mb/s · up 1 d 11 h"), or **Offline** in red while ZEN Master
  reports it hasn't been up. It is read from the status block in ZEN
  Master's target rows at each sync, so it costs no extra API calls and
  refreshes with the 30-second poll. It also shows in a channel's target
  list and on the target's own page.

### 📝 Docs
- The CHANGELOG's compare links now run up to this release.

## [0.0.20] - 2026-12-10

### ✨ Added
- **API key expiry reminder.** ZEN Master's API doesn't report when a key
  expires, so each ZEN account now takes an **API key expires on** date
  (ZEN Accounts → Edit). Then:
  - The accounts list shows it with the days left.
  - From 30 days before, admins see a banner on every page naming the
    account, the date, and how to replace the key; it turns red once the
    key has expired.
  - Changing the date is recorded in the admin audit log.

## [0.0.19] - 2026-12-09

### ✨ Added
- **Live column on the Sources list.** Each source shows its stream
  bitrate and how long it has been up ("30.5 Mb/s · up 8 h 11 min"), or
  **Offline** in red. It comes from the status block in ZEN Master's
  sources list, read at each sync, so it costs no extra API calls and
  refreshes with the list's 30-second poll. Sources ZEN Master reports no
  status for show a dash.

### 🐛 Fixed
- **On narrow screens the Alerts column is hidden by its class,** not by
  its position, which the new column would have shifted.

## [0.0.18] - 2026-12-09

### ✨ Added
- **Content quality by track** in source statistics. ZEN Master sends a
  series per track (PID) that the console used to drop; each track now
  gets its own block under the source's charts:
  - **Charts:** bitrate, picture quality (average ePSNR, video only), and
    any content check that fired in the range: frozen video, blank
    picture, silent audio, audio clipping, missing or corrupt frames.
  - **Checks that stayed at zero** are listed in one line ("None in this
    range: …") instead of drawn as flat charts.
  - Video checks only show on video tracks and audio checks on audio
    tracks; a track of another type gets them all.

### 💄 Changed
- **A lone chart in a row keeps its half width** instead of stretching
  across the page.

## [0.0.17] - 2026-12-09

### ✨ Added
- **Live status on source pages.** A new panel, read from ZEN Master when
  the page opens and every minute after, shows:
  - **Stream:** online or offline and for how long, the last change,
    bitrate against its maximum, VBR or CBR, the active broadcaster with
    its public and private address, the input, the sending software,
    encryption, and packet counts (received, recovered by FEC and ARQ,
    dropped).
  - **TR 101 290:** whether priority 1 and 2 checks pass, and any check
    with a non-zero count, by type and PID.
  - **Tracks:** each video and audio track in the program, with its codec,
    resolution and frame rate or channels and sample rate, bitrate, and
    problems such as CC errors, lost frames, freezes or silence.
- **More source statistics.** Charts for packets recovered and
  reconnections, next to the existing ones, and the share of the chosen
  range the source was up ("Up 99.58% · 15 s down") from ZEN Master's
  uptime and downtime.

### 🐛 Fixed
- **Count charts with small values** labelled their axis "0, 1, 1"; ticks
  on counts are now whole numbers.

## [0.0.16] - 2026-12-09

### 🔒 Security
- **Old audit entries are masked too.** Entries written before v0.0.14 could
  hold an object's password and its `zixi://` play token, because enable,
  disable, mute, assign, refresh and router takes stored ZEN Master's reply
  as-is. A database migration masks them in place on deploy, the same way
  new entries are masked, then runs `VACUUM` so the old values don't linger
  in the SQLite file. It can't be undone. Backups taken before this release
  still hold the old values.
- **Replies cut short are masked properly.** The audit log keeps the first
  2,000 characters of a reply. A cut-off reply isn't valid JSON, so masking
  only hid play tokens in it; secret-looking `"key": "value"` pairs in such
  text are now masked as well.

## [0.0.15] - 2026-12-08

### ✨ Added
- **One brand mark everywhere.** The blue-to-teal tile with a white Z is now
  the same file in the header, the browser tab and Authentik's sign-in.
  The header used a typed "Z" that didn't match the favicon. New files in
  `app/static/brand/`: `mark.svg`, `wordmark.svg` (light text, for dark
  pages), `wordmark-dark.svg` (dark text), `icon-512.png`, `favicon-32.png`
  and `background.svg`, plus `app/static/apple-touch-icon.png` for phone
  home screens. `scripts/make_brand.py` regenerates them all.

## [0.0.14] - 2026-12-06

### ✨ Added
- **Play in VLC on source pages** (#22). Under the preview there's a
  **▶ Play in VLC** button and a **Copy link** button. Each click reads the
  source live from ZEN Master and uses its signed play link (`view_url`),
  the same link ZEN Master's own play button opens, so the token is always
  fresh. Tick **Private IP** to use the broadcaster's private address
  (`view_url_private`) from inside its network or over VPN. VLC needs
  Zixi's VLC plugin to open `zixi://` links. Each click is audited as
  "play link", with the token masked.

### 🔒 Security
- **Play-link tokens are masked** (`zixi://__s:••••••@…`) in the Raw JSON
  view and in the audit log.
- **Audit entries for everyday actions are now masked too.** Enable,
  disable, mute, assign, refresh and router takes stored ZEN Master's reply
  as-is, which can include the object's password and play token. Every
  audit entry now goes through the same masking as Create and Edit.
  Entries written before this release are unchanged.

## [0.0.13] - 2026-12-06

### 💄 Changed
- **The Events panel says when the API key is probably the problem.** For
  SRT targets the console asks ZEN Master for every event in the account,
  which ZEN Master shows to admin API keys only. When that comes back
  completely empty, the panel now says so plainly, in place of "read 0
  account events", and links to the object in ZEN Master, whose own
  Events page shows them. An empty result for other objects adds a short
  hint that the key may not be allowed to read events.

## [0.0.12] - 2026-12-06

### 💄 Changed
- **Copy says when passwords were left behind.** Copy still never carries
  passwords, passphrases or other secrets into the new object. When the
  original has any set, the form now says so at the top and names them,
  and each of those fields says "Set on the original, but passwords aren't
  copied. Enter it again." Before, a copied SRT target could come out with
  no passphrase and fail to connect to a slicer that expects one.

## [0.0.11] - 2026-12-06

### ✨ Added
- **Raw JSON on detail pages.** A "Raw JSON from ZEN Master" section, closed
  by default, shows the object exactly as ZEN Master returns it right now,
  keys sorted, with a Copy button. Open it on two objects to compare every
  field, including ones the Edit form doesn't offer. Opening it also
  refreshes the console's copy of the object.

### 🔒 Security
- Raw JSON masks secret-looking keys at any depth (password, passphrase,
  secret, token, private and RSA keys, encryption key, API and access keys).
  The audit log's masking now covers `rsa_private` and `encryption_key` too.

## [0.0.10] - 2026-12-06

### ✨ Added
- **Events panel on detail pages.** Sources, channels and targets now show
  ZEN Master's events log (`GET /events`) for the last 6 hours, 24 hours or
  7 days, newest first. Each row has the type (error, warning, success,
  info, user action), the event, and ZEN Master's details. Use it to see
  why a target lost its channel or who changed an object.
  - ZEN Master can filter events by source, pass-through channel, adaptive
    channel, and Zixi Pull, Zixi Push, RTMP, UDP/RTP and HTTP targets.
  - It has no filter for **SRT targets**, so for those the console reads the
    account's events in the window (up to 10,000) and keeps the target's own.
    The panel says when it does this, and when it stopped before the end
    of the window.

## [0.0.9] - 2026-12-06

### 🐛 Fixed
- **Assign to channel no longer claims success when ZEN Master refused.**
  `PUT /targets/assignToChannel` answers HTTP 200 with a result per target,
  and some can fail. The console used to read only the 200, show the target
  as moved, and then the next sync moved it back. It now reads each target's
  result and re-reads the targets from ZEN Master. It reports
  "Assigned N of M" with ZEN Master's reason for each refused target, and
  leaves refused targets where they are. Refused targets are audited as
  errors, with the reason.

## [0.0.8] - 2026-12-06

### 💄 Changed
- **Router headers name the ZEN objects.** Each column keeps its router label
  and adds the Zixi term underneath: Destination → Outputs (*channel →
  targets*), Tally (*channel status*), On air (*source*) and Preset (*next
  source*). The cells' tooltips say the same.

## [0.0.7] - 2026-12-06

### 🚀 Added
- **Create** sources, channels and targets: **New** on each list page picks
  one of 45 types. The forms are generated from the ZEN Master API spec
  (2026.04.07), so required fields, enums, ranges, fixed values (such as
  `protocol` = `srt`) and help text match what the API expects. Clusters,
  broadcasters, tags, event profiles, transcoding profiles and sources are
  chosen from lists loaded from ZEN Master; if a list can't load, the field
  takes an ID instead.
  ([#5](https://github.com/jj358mhz/zixi-control-console/issues/5))
- **Edit** any source, channel or target. The form is prefilled from ZEN
  Master, blank or unchanged fields aren't sent, and a review page shows each
  change as before → after.
- **Copy** an object into a new one, prefilled from the original with
  `-copy` added to the name. ZEN Master doesn't allow renaming a source, so
  this is how to give one a new name.
- **Delete** (admins only) asks for the object's name to be typed, refuses
  when ZEN Master's termination protection is on, and marks it gone in the
  console.
- Every create, edit and delete has a review step, honours dry-run, and is
  audited with the request body. Passwords and other secrets are masked in
  both the request and ZEN Master's reply.
- `scripts/build_form_schemas.py` regenerates `app/zen/form_schemas.json`
  when Zixi publishes a new spec.

## [0.0.6] - 2026-12-06

### 🚀 Added
- **Router page**, laid out like an SDI X-Y router panel. Sources are the
  inputs; pass-through channels are the destinations, each labelled by its
  fixed outputs (the SRT target feeding a CSL slicer). Pick a source to arm a
  preset, then **Take**: the console sets the channel's primary source with
  `PUT /channels/passthrough/{id}` and never touches its targets. It then
  checks ZEN Master's reply and says so if the channel didn't switch.
  ([#13](https://github.com/jj358mhz/zixi-control-console/issues/13))
- A take on an on-air destination asks first, naming the outputs that will
  switch. The channel status shows as tally.
- **Destination locks**, kept in the console: a locked destination can't
  take, and only whoever locked it or an admin can unlock it. Locks and
  unlocks show in the audit log as console actions.
- Takes honour dry-run and are audited as `route <channel> ← <source>`. The
  page refreshes every 30 seconds without dropping an armed preset.
- Channel sync now records which source is primary, from the channel's
  `sources` list.

### 💄 Changed
- Channels with several sources (a primary plus backups) show on the router
  but can't be routed there, since a take would drop the backups.
- The header and pages are wider (1240 px) so the navigation fits on one line
  with the new Router link.
- A database migration adds the `route_locks` table; it runs on start.

## [0.0.5] - 2026-12-05

### 🚀 Added
- **SCTE-35 insertion** on source detail pages, through
  `POST /sources/{id}/scte35`. Send a **Cue-out** (with an optional break
  duration and auto-return) or a **Cue-in**, built as an immediate
  whole-program splice_insert, or **Paste** a message made elsewhere as
  Base64 or hex. Every message is checked before sending (table ID 0xFC,
  section length, CRC-32), asks for confirmation, honours dry-run, and is
  recorded in the audit log with the Base64 that was sent.
  ([#6](https://github.com/jj358mhz/zixi-control-console/issues/6))
- **SCTE-35 log**: the messages ZEN Master logged on the source in the last
  6 hours (`GET /scte35`), refreshed every minute and right after a send.
- A warning on sources whose *Support SCTE-35 injection* setting is off,
  since ZEN Master refuses messages for them.

### 🐛 Fixed
- Static CSS and JS URLs now carry `?v=<version>`, so browsers pick up new
  styles and scripts right after a deploy without a hard refresh.

### 💄 Changed
- A database migration adds `zen_objects.scte35_insertion`; it runs on start.

## [0.0.4] - 2026-12-05

### 🚀 Added
- **Statistics charts** on source and target detail pages, from ZEN Master's
  `/stats` endpoints. Every chart shows bitrate. Source pages also show
  round-trip time, jitter, packets not recovered and TR 101 290 CC errors;
  target pages also show send errors or failed uploads when the target
  reports them. Pick the last 1 hour, 6 hours, 24 hours or 7 days. Hover for
  the exact value and time, or open **Show as table**. Charts refresh every
  minute, and replies are cached for 30 seconds.
  ([#3](https://github.com/jj358mhz/zixi-control-console/issues/3))
- Long ranges are averaged down to 400 points per chart. Zixi Pull and Push
  target bitrate, which the spec gives in kbps, is converted so every chart
  reads in bits per second.

## [0.0.3] - 2026-12-05

### 🚀 Added
- **Timed mute.** A ⏱ menu next to **Mute** mutes a source, channel or target
  for 15 minutes, 1 hour, 4 hours or 24 hours, or until a date and time you
  pick (up to 30 days). The console sends ZEN Master's `muted_until`, and ZEN
  Master unmutes the object when the time comes. The batch bar has the same
  choice next to its Mute button.
  ([#4](https://github.com/jj358mhz/zixi-control-console/issues/4))
- The **Muted** badge shows when a timed mute ends, in your own time zone,
  with a countdown ("until 11:25 AM · in 59m"). The detail page shows it too.

### 💄 Changed
- Timed mutes show in the audit log as `mute until <time>Z`.
- A database migration adds `zen_objects.muted_until`; it runs on start.

## [0.0.2] - 2026-12-05

### 🐛 Fixed
- **Channels and targets show up.** The real ZEN Master returns every group
  empty from `GET /channels` and `GET /targets` when `page` or `pageSize` is
  sent, although the spec lists both, so the console saw no channels or
  targets at all. Those two lists are now fetched in one call without paging.
  `GET /sources` pages as before. The test double now behaves the same way.
  ([#8](https://github.com/jj358mhz/zixi-control-console/issues/8))

## [0.0.1] - 2026-12-05

### 🚀 Added
- **ZEN Master accounts** by API key, stored Fernet-encrypted, with Test, Sync,
  Pause / Resume and Delete.
- **Overview** with per-account status bars for sources, channels and targets,
  and a *Needs attention* list of everything bad or warning.
- **Sources, Channels and Targets** pages: status, links between objects,
  active alerts, source thumbnails, filter, status chips and collapsible
  account sections. They refresh every 30 s, with each account syncing at most
  once per `ZEN_SYNC_INTERVAL`.
- **Enable / Disable / Mute / Unmute / Refresh** per row or in batches, with
  confirmation for enable and disable, and **dry-run mode**.
- **Assign to channel**: moves RIST, RTMP, SRT, UDP/RTP, Zixi Pull and Zixi
  Push targets to a pass-through channel.
- **Detail page** for each object, with its related objects.
- **Audit logs**: Actions and Admin Activity, plus *My History*.
- **Users** with per-account access, and optional Authentik single sign-on.
- **Sync warnings** in the container log for channel or target groups it
  doesn't recognise, instead of dropping them silently.
- **Deploy to the Utility Pi** on push to `main` and on version tags.


[Unreleased]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.26...HEAD
[0.0.26]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.25...v0.0.26
[0.0.25]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.24...v0.0.25
[0.0.24]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.23...v0.0.24
[0.0.23]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.22...v0.0.23
[0.0.22]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.21...v0.0.22
[0.0.21]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.20...v0.0.21
[0.0.20]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.19...v0.0.20
[0.0.19]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.18...v0.0.19
[0.0.18]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.17...v0.0.18
[0.0.17]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.16...v0.0.17
[0.0.16]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.15...v0.0.16
[0.0.15]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.14...v0.0.15
[0.0.14]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.13...v0.0.14
[0.0.13]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.12...v0.0.13
[0.0.12]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.11...v0.0.12
[0.0.11]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.10...v0.0.11
[0.0.10]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.9...v0.0.10
[0.0.9]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.8...v0.0.9
[0.0.8]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.7...v0.0.8
[0.0.7]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.6...v0.0.7
[0.0.6]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.5...v0.0.6
[0.0.5]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.4...v0.0.5
[0.0.4]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.3...v0.0.4
[0.0.3]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.2...v0.0.3
[0.0.2]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.1...v0.0.2
[0.0.1]: https://github.com/jj358mhz/zixi-control-console/releases/tag/v0.0.1
