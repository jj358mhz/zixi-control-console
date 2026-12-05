# Changelog

All notable changes to **zixi-control-console** are documented here.
The format loosely follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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


[Unreleased]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.2...HEAD
[0.0.2]: https://github.com/jj358mhz/zixi-control-console/compare/v0.0.1...v0.0.2
[0.0.1]: https://github.com/jj358mhz/zixi-control-console/releases/tag/v0.0.1
