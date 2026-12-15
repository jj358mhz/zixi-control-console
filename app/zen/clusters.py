"""Clusters and broadcasters as the console shows them: read-only.

Built from ZEN Master's lists (clusters, broadcasters, sources, channels,
targets) on request, cached briefly per account. Only whitelisted fields are
kept: cluster and broadcaster rows also carry passwords and keys
(`api_password`, `auth_param`, `activation_key`, billing passwords), which
never reach a page.

Per cluster it shows each broadcaster's load, the listening ports in use
(sources per broadcaster, Listener targets across the cluster, since they
run wherever their channel does), and the feeds: each pass-through channel
with its source and the targets on it.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from app.zen.workbook import IP_MODES, cluster_type, source_family

CACHE_SECONDS = 60
_CACHE: dict[int, tuple[ClusterPage, float]] = {}

STATUSES = ("good", "warning", "bad", "pending", "disabled")
HIDDEN = "not listed for this API key"


def _rows(reply: Any) -> list[dict[str, Any]]:
    if isinstance(reply, dict):
        reply = next((v for v in reply.values() if isinstance(v, list)), [])
    return [r for r in reply if isinstance(r, dict)] if isinstance(reply, list) else []


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _status(value: Any) -> str:
    s = str(value or "").lower()
    if s == "error":
        return "bad"
    return s if s in STATUSES else "unknown"


def _truthy(value: Any) -> bool:
    return value in (True, 1, "1", "true")


@dataclass
class Ref:
    """A ZEN object on the page, linked to the console's copy when it has one."""

    kind: str
    zen_id: int | None
    name: str
    object_id: int | None = None
    status: str = "unknown"


@dataclass
class PortUse:
    port: int
    what: str  # "SRT listener", "UDP", "RTP", "SRT target"
    ref: Ref
    group: str | None = None  # multicast group
    clash: bool = False


@dataclass
class Broadcaster:
    id: int
    name: str
    status: str
    state: str | None
    backup: bool
    maintenance: bool
    enabled: bool
    public_ip: str | None
    private_ip: str | None
    cpu: float | None
    ram: float | None
    inputs: int | None
    outputs: int | None
    ports: list[PortUse] = field(default_factory=list)
    disk: float | None = None
    in_bps: float | None = None
    out_bps: float | None = None
    up_seconds: float | None = None
    version: str | None = None
    agentz: bool | None = None
    location: str | None = None  # "Ashburn, Virginia, United States · amazon.com Inc."
    hostname: str | None = None
    link: str | None = None  # the broadcaster in ZEN Master


@dataclass
class Feed:
    channel: Ref
    sources: list[Ref]
    targets: list[Ref]


@dataclass
class Cluster:
    id: int
    name: str
    status: str
    where: str  # "AWS · us-east-1", "Manual"
    input_limit: int | None
    output_limit: int | None
    broadcasters: list[Broadcaster] = field(default_factory=list)
    target_ports: list[PortUse] = field(default_factory=list)
    feeds: list[Feed] = field(default_factory=list)
    loose_sources: list[Ref] = field(default_factory=list)  # on no channel
    hidden: bool = False  # known only from objects on it: the API key can't see the cluster

    @property
    def manual(self) -> bool:
        return self.where == "Manual"

    @property
    def bx_ports(self) -> int:
        return sum(len(b.ports) for b in self.broadcasters)

    @property
    def clashes(self) -> int:
        ports = self.target_ports + [p for b in self.broadcasters for p in b.ports]
        return sum(1 for p in ports if p.clash)


@dataclass
class ClusterPage:
    clusters: list[Cluster]
    fetched_at: float
    unclustered_bx: list[Broadcaster] = field(default_factory=list)

    @property
    def hidden(self) -> bool:
        """Some clusters or broadcasters are in use but ZEN didn't list them for this key."""
        return any(
            c.hidden or any(b.state == HIDDEN for b in c.broadcasters) for c in self.clusters
        )


def _where(c: dict[str, Any]) -> str:
    kind = cluster_type(c)
    return f"{kind} · {c['region']}" if kind != "Manual" and c.get("region") else kind


def _count(st: dict[str, Any], key: str) -> int | None:
    """inputs_count / outputs_count, else the length of the list beside it.

    The live list reply gives the counts; its `outputs` list can be empty while
    the broadcaster has outputs.
    """
    n = _num(st.get(f"{key}_count"))
    if n is not None:
        return int(n)
    rows = st.get(key)
    return len(rows) if isinstance(rows, list) else None


def _version(st: dict[str, Any]) -> str | None:
    """status.about.version, as ZEN Master's page shows it: 1.18.13.46943 → 18.13.46943."""
    about = st.get("about") if isinstance(st.get("about"), dict) else {}
    v = str(about.get("version") or "")
    if not v:
        return None
    parts = v.split(".")
    return ".".join(parts[1:]) if len(parts) == 4 and parts[0] == "1" else v


def _location(b: dict[str, Any]) -> str | None:
    loc = b.get("location") if isinstance(b.get("location"), dict) else {}
    ip = loc.get("ip") if isinstance(loc.get("ip"), dict) else {}
    bits = [str(ip[k]) for k in ("display_name", "isp") if ip.get(k)]
    return " · ".join(bits) or None


def _broadcaster(b: dict[str, Any]) -> Broadcaster:
    """A broadcaster row from GET /broadcasters.

    Field names come from a live reply, not the API spec: the spec documents
    `streaming_ip` and status lists, but the reply carries the public IP in
    `status.ip`, counts in `status.inputs_count` / `outputs_count`, and disk,
    bitrates (kbps), uptime and version beside them.
    """
    st = b.get("status") if isinstance(b.get("status"), dict) else {}
    in_kbps, out_kbps = _num(st.get("input_kbps")), _num(st.get("output_kbps"))
    agentz = b.get("agentz_installed")
    return Broadcaster(
        id=b["id"],
        name=str(b.get("name") or f"#{b['id']}"),
        status=_status(b.get("generalStatus")),
        state=str(b["state"]) if b.get("state") else None,
        backup=_truthy(b.get("is_backup")),
        maintenance=_truthy(b.get("maintenance")),
        enabled=b.get("is_enabled") is None or _truthy(b.get("is_enabled")),
        public_ip=st.get("ip") or st.get("source_ip") or b.get("streaming_ip") or None,
        private_ip=b.get("private_ip") or st.get("private_ip") or None,
        cpu=_num(st.get("cpu")),
        ram=_num(st.get("ram")),
        inputs=_count(st, "inputs"),
        outputs=_count(st, "outputs"),
        disk=_num(st.get("disk_space")),
        in_bps=in_kbps * 1000 if in_kbps is not None else None,
        out_bps=out_kbps * 1000 if out_kbps is not None else None,
        up_seconds=_num(st.get("up_time_seconds")),
        version=_version(st),
        agentz=None if agentz is None else _truthy(agentz),
        location=_location(b),
        hostname=b.get("hostname") or None,
        link=b.get("object_link") or None,
    )


def build(
    clusters: list[dict[str, Any]],
    broadcasters: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    channel_groups: dict[str, list[dict[str, Any]]],
    target_groups: dict[str, list[dict[str, Any]]],
    objects: dict[tuple[str, int], Any] | None = None,
) -> ClusterPage:
    """The page from ZEN's lists. `objects` maps (kind, zen id) to the console's copy."""
    objects = objects or {}

    def ref(kind: str, row: dict[str, Any]) -> Ref:
        zid = row.get("id")
        obj = objects.get((kind, zid))
        return Ref(
            kind,
            zid,
            str(row.get("name") or f"#{zid}"),
            obj.id if obj is not None else None,
            obj.status if obj is not None else _status(row.get("generalStatus")),
        )

    by_cluster: dict[int, Cluster] = {}
    for c in sorted(clusters, key=lambda c: str(c.get("name") or "").lower()):
        if c.get("id") is None:
            continue
        by_cluster[c["id"]] = Cluster(
            id=c["id"],
            name=str(c.get("name") or f"#{c['id']}"),
            status=_status(c.get("generalStatus")),
            where=_where(c),
            input_limit=c.get("bx_input_bw_limit") or None,
            output_limit=c.get("bx_output_bw_limit") or None,
        )
    bx_by_id: dict[int, Broadcaster] = {}
    unclustered = []
    for b in sorted(broadcasters, key=lambda b: str(b.get("name") or "").lower()):
        if b.get("id") is None:
            continue
        view = _broadcaster(b)
        bx_by_id[view.id] = view
        cluster = by_cluster.get(b.get("broadcaster_cluster_id"))
        (cluster.broadcasters if cluster else unclustered).append(view)

    # Clusters and broadcasters that objects use but ZEN didn't list: the API
    # key's role can't see them. Shown by id, so ports and feeds still add up.
    def placeholder_cluster(cid: Any) -> Cluster | None:
        if not isinstance(cid, int) or cid <= 0:
            return None
        if cid not in by_cluster:
            by_cluster[cid] = Cluster(cid, f"#{cid}", "unknown", HIDDEN, None, None, hidden=True)
        return by_cluster[cid]

    for row in [*sources, *channel_groups.get("delivery", [])]:
        placeholder_cluster(row.get("broadcaster_cluster_id"))
    for s in sources:
        bid = s.get("target_broadcaster_id")
        cluster = by_cluster.get(s.get("broadcaster_cluster_id"))
        if isinstance(bid, int) and bid > 0 and bid not in bx_by_id and cluster is not None:
            view = Broadcaster(
                bid,
                f"#{bid}",
                "unknown",
                HIDDEN,
                False,
                False,
                True,
                None,
                None,
                None,
                None,
                None,
                None,
            )
            bx_by_id[bid] = view
            cluster.broadcasters.append(view)

    # Listening sources hold a port on their named broadcaster.
    src_by_id = {s["id"]: s for s in sources if s.get("id") is not None}
    for s in sources:
        family = source_family(s)
        listens = family in IP_MODES or (family == "srt" and s.get("srt_mode") == "push")
        bx = bx_by_id.get(s.get("target_broadcaster_id"))
        port = s.get("listening_port")
        if not listens or bx is None or not isinstance(port, int) or port <= 0:
            continue
        what = "SRT listener" if family == "srt" else family.upper()
        group = (s.get("multicast_address") or None) if family in IP_MODES else None
        bx.ports.append(PortUse(port, what, ref("source", s), group))
    for bx in bx_by_id.values():
        seen: dict[tuple[int, str | None], PortUse] = {}
        for p in sorted(bx.ports, key=lambda p: (p.port, p.group or "")):
            key = (p.port, p.group)
            if key in seen:
                p.clash = seen[key].clash = True
            seen[key] = p
        bx.ports.sort(key=lambda p: (p.port, p.group or ""))

    # Feeds: each pass-through channel with its sources and the targets on it.
    channels = channel_groups.get("delivery", [])
    targets_on: dict[int, list[Ref]] = {}
    listener_targets: dict[int, list[tuple[dict[str, Any], Ref]]] = {}
    for key, rows in target_groups.items():
        for t in rows:
            ch_id = t.get("passthrough_channel_id")
            if ch_id is None:
                continue
            r = ref("target", t)
            targets_on.setdefault(ch_id, []).append(r)
            if key == "srt" and _truthy(t.get("pull_mode")) and isinstance(t.get("port"), int):
                listener_targets.setdefault(ch_id, []).append((t, r))
    fed: set[int] = set()
    for ch in sorted(channels, key=lambda c: str(c.get("name") or "").lower()):
        cluster = by_cluster.get(ch.get("broadcaster_cluster_id"))
        if cluster is None or ch.get("id") is None:
            continue
        srcs = []
        for item in ch.get("sources") or []:
            sid = item.get("source_id") if isinstance(item, dict) else None
            if sid in src_by_id:
                srcs.append(ref("source", src_by_id[sid]))
                fed.add(sid)
        cluster.feeds.append(
            Feed(
                ref("channel", ch),
                srcs,
                sorted(targets_on.get(ch["id"], []), key=lambda r: r.name.lower()),
            )
        )
        for t, r in listener_targets.get(ch["id"], []):
            cluster.target_ports.append(PortUse(t["port"], "SRT target", r))
    for cluster in by_cluster.values():
        seen_port: dict[int, PortUse] = {}
        for p in sorted(cluster.target_ports, key=lambda p: p.port):
            if p.port in seen_port:
                p.clash = seen_port[p.port].clash = True
            seen_port[p.port] = p
        cluster.target_ports.sort(key=lambda p: p.port)
    for s in sorted(sources, key=lambda s: str(s.get("name") or "").lower()):
        cluster = by_cluster.get(s.get("broadcaster_cluster_id"))
        if cluster is not None and s.get("id") not in fed:
            cluster.loose_sources.append(ref("source", s))
    return ClusterPage(list(by_cluster.values()), time.time(), unclustered)


def for_account(client: Any, account_id: int, objects: dict, *, refresh: bool = False):
    """The account's page, from the cache when it's under CACHE_SECONDS old.

    Raises ZenAPIError when ZEN Master can't be read.
    """
    cached = _CACHE.get(account_id)
    if cached and not refresh and time.time() - cached[1] < CACHE_SECONDS:
        return cached[0]
    from app.zen.forms import LOOKUP_PATHS

    bx_rows = _rows(client.get(LOOKUP_PATHS["broadcasters"]))
    _BX_CACHE[account_id] = (bx_rows, time.time())
    page = build(
        _rows(client.get(LOOKUP_PATHS["clusters"])),
        bx_rows,
        client.list_sources(),
        client.list_channels(),
        client.list_targets(),
        objects,
    )
    _CACHE[account_id] = (page, page.fetched_at)
    return page


# ---- broadcasters for the Overview ---------------------------------------------------

# account id → (rows, or the error reading them; when). A failed read is kept
# too, so a polling Overview doesn't wait on ZEN Master every time it's down.
_BX_CACHE: dict[int, tuple[list[dict[str, Any]] | Exception, float]] = {}


def broadcaster_rows(client: Any, account_id: int) -> list[dict[str, Any]]:
    """GET /broadcasters, cached for CACHE_SECONDS (shared with the Clusters page).

    Raises ZenAPIError when ZEN Master can't be read.
    """
    from app.zen.client import ZenAPIError
    from app.zen.forms import LOOKUP_PATHS

    cached = _BX_CACHE.get(account_id)
    if not cached or time.time() - cached[1] >= CACHE_SECONDS:
        try:
            cached = (_rows(client.get(LOOKUP_PATHS["broadcasters"])), time.time())
        except ZenAPIError as e:
            cached = (e, time.time())
        _BX_CACHE[account_id] = cached
    if isinstance(cached[0], Exception):
        raise cached[0]
    return cached[0]


@dataclass
class BxProblem:
    """A broadcaster that's bad or warning, shaped like a ZenObject for the Overview list."""

    account: Any
    name: str
    status: str
    muted: bool
    alerts: list[dict[str, str]]
    cluster: str
    url: str
    kind: str = "broadcaster"
    kind_label: str = "Broadcaster"

    @property
    def subtype_label(self) -> str:
        return self.cluster


def broadcaster_summary(
    rows: list[dict[str, Any]], clusters: dict[int, str] | None = None
) -> tuple[dict[str, int], list[dict[str, Any]]]:
    """Status counts, and the rows that are bad or warning, each with status and alerts."""
    from app.zen.catalog import STATUSES, normalize_status
    from app.zen.sync import _alerts

    counts = dict.fromkeys(STATUSES, 0)
    trouble = []
    for b in rows:
        enabled = b.get("is_enabled") is None or _truthy(b.get("is_enabled"))
        status = normalize_status(b.get("generalStatus"), enabled)
        counts[status] += 1
        if status in ("bad", "warning"):
            trouble.append(
                {
                    "row": b,
                    "status": status,
                    "muted": _truthy(b.get("active_mute") or b.get("muted")),
                    "alerts": _alerts(b),
                    "cluster": (clusters or {}).get(b.get("broadcaster_cluster_id"), ""),
                }
            )
    return counts, trouble
