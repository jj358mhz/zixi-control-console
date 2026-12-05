# Changelog

All notable changes to **zixi-control-console** are documented here.
The format loosely follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### 💄 Changed
- **Sync logs channel and target groups it doesn't know.** `GET /channels`
  and `GET /targets` group objects by type; a type ZEN Master adds later is
  still skipped, but now with a warning in the container log instead of
  silently.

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
- **Deploy to the Utility Pi** on push to `main` and on version tags.
