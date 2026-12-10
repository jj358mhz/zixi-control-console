"""A source's live status (GET /sources/{id} → "status"), shaped for the page.

ZEN Master's status block is large and loosely specified; everything here is
read defensively and left out when missing. Units, from a real reply:
`status.bitrate` is kbps while `status.tr101.bitrate` and `maxbitrate` are
bps; `up_time` is seconds.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# TR 101 290 check names → words. Unlisted names get their underscores spaced.
_CHECK_LABELS = {
    "TS_sync_loss": "TS sync loss",
    "Sync_byte_error": "Sync byte error",
    "PAT_error": "PAT error",
    "PMT_error": "PMT error",
    "CAT_error": "CAT error",
    "PID_error": "PID error",
    "Continuity_count_error": "Continuity count error",
    "Transport_error": "Transport error",
    "CRC_error": "CRC error",
    "PCR_error": "PCR error",
    "PCR_accuracy_error": "PCR accuracy error",
    "PTS_error": "PTS error",
    "Frozen_video": "Frozen video",
    "Blank_picture": "Blank picture",
    "Silent_audio": "Silent audio",
    "Audio_clipping": "Audio clipping",
}
# Error types: priority 1 and 2 of TR 101 290, and content analysis.
_CHECK_TYPES = {"p1": "Priority 1", "p2": "Priority 2", "ca": "Content"}

_CODECS = {
    "MPEG2_VIDEO": "MPEG-2 video",
    "MPEG1_VIDEO": "MPEG-1 video",
    "H264_VIDEO": "H.264 video",
    "AVC_VIDEO": "H.264 video",
    "H265_VIDEO": "HEVC video",
    "HEVC_VIDEO": "HEVC video",
    "MPEG1_AUDIO": "MPEG audio",
    "MPEG2_AUDIO": "MPEG audio",
    "AAC_AUDIO": "AAC audio",
    "AC3_AUDIO": "AC-3 audio",
    "EAC3_AUDIO": "E-AC-3 audio",
}


def fmt_bps(value: float | None) -> str:
    if value is None:
        return "—"
    v, i = float(value), 0
    units = ("b/s", "kb/s", "Mb/s", "Gb/s")
    while abs(v) >= 1000 and i < len(units) - 1:
        v /= 1000
        i += 1
    if v >= 100 or i == 0:
        return f"{v:.0f} {units[i]}"
    return f"{v:.1f} {units[i]}" if v >= 10 else f"{v:.2f} {units[i]}"


def fmt_duration(seconds: float | None) -> str:
    """Rough span: '45 s', '12 min', '8 h 11 min', '3 d 4 h'."""
    if seconds is None or seconds < 0:
        return "—"
    s = int(seconds)
    if s < 60:
        return f"{s} s"
    m, h, d = s // 60, s // 3600, s // 86400
    if s < 3600:
        return f"{m} min"
    if s < 86400:
        return f"{h} h {m % 60} min"
    return f"{d} d {h % 24} h"


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


@dataclass
class Check:
    name: str
    kind: str  # "Priority 1", "Priority 2", "Content"
    count: int
    pid: int | None


@dataclass
class Track:
    pid: int | None
    codec: str
    detail: str
    bitrate: str
    problems: list[str] = field(default_factory=list)


@dataclass
class SourceStatus:
    online: bool | None = None
    health: str | None = None  # ZEN Master's generalStatus: good, warning, error, ...
    up_for: str | None = None
    changed: str | None = None
    bitrate: str | None = None
    max_bitrate: str | None = None
    vbr: bool | None = None
    broadcaster: str | None = None
    broadcaster_address: str | None = None
    input: str | None = None
    software: str | None = None
    encryption: str | None = None
    packets: list[tuple[str, str]] = field(default_factory=list)
    tr101: bool = False  # analysis present at all
    p1_ok: bool | None = None
    p2_ok: bool | None = None
    tr101_note: str | None = None
    checks_run: int = 0
    failing: list[Check] = field(default_factory=list)
    program: str | None = None
    tracks: list[Track] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return self.online is None and not self.tr101 and self.bitrate is None


def _broadcaster(st: dict[str, Any]) -> tuple[str | None, str | None]:
    b = _dict(st.get("active_broadcaster"))
    if not b:
        return None, None
    name = b.get("name") or (f"#{b['id']}" if b.get("id") else None)
    parts = []
    if b.get("streaming_ip"):
        port = f":{b['streaming_port']}" if b.get("streaming_port") else ""
        parts.append(f"{b['streaming_ip']}{port}")
    if b.get("private_ip"):
        parts.append(f"private {b['private_ip']}")
    return name, " · ".join(parts) or None


def _encryption(st: dict[str, Any]) -> str | None:
    enc, dtls = st.get("encrypted"), st.get("dtls")
    if enc is None and dtls is None:
        return None
    words = []
    if enc:
        desc = st.get("encryption_description")
        words.append(f"Encrypted ({desc})" if desc else "Encrypted")
    else:
        words.append("Not encrypted")
    if dtls:
        words.append("DTLS")
    return " · ".join(words)


def _packets(st: dict[str, Any]) -> list[tuple[str, str]]:
    out = []
    for key, label in (
        ("net_recv_packets", "Packets received"),
        ("fec_recv_packets", "Recovered by FEC"),
        ("arq_recv_packets", "Recovered by ARQ"),
        ("arq_recv_dropped", "Packets dropped"),
    ):
        v = _num(st.get(key))
        if v is not None:
            out.append((label, f"{int(v):,}"))
    return out


def _video(e: dict[str, Any]) -> str:
    bits = []
    w, h = _num(e.get("width")), _num(e.get("height"))
    if w and h:
        bits.append(f"{int(w)}×{int(h)}")
    fps = _num(e.get("FPS"))
    if fps:
        scan = "i" if e.get("interlaced") else "p"
        bits.append(f"{fps:g}{scan}")
    if e.get("chroma"):
        depth = _num(e.get("bit_depth_luma"))
        bits.append(f"{e['chroma']}" + (f" {int(depth)}-bit" if depth else ""))
    if e.get("gop_structure"):
        gop = str(e["gop_structure"])
        bits.append(f"GOP {gop[:12]}{'…' if len(gop) > 12 else ''}")
    return " · ".join(bits)


def _audio(e: dict[str, Any]) -> str:
    bits = []
    ch = _num(e.get("actual_channels") or e.get("reported_channels"))
    if ch:
        bits.append(f"{int(ch)} ch")
    rate = _num(e.get("actual_sample_rate") or e.get("sample_rate"))
    if rate:
        bits.append(f"{rate / 1000:g} kHz")
    if e.get("lang") and e["lang"] != "und":
        bits.append(str(e["lang"]))
    levels = [lv for lv in _list(e.get("levels")) if _num(lv) is not None]
    if levels:
        bits.append("levels " + " / ".join(f"{lv:g}" for lv in levels) + " dB")
    return " · ".join(bits)


def _track(e: dict[str, Any]) -> Track:
    kind = str(e.get("type") or "")
    codec = _CODECS.get(kind, kind.replace("_", " ").title() or "Unknown")
    if "VIDEO" in kind:
        detail = _video(e)
    elif "AUDIO" in kind:
        detail = _audio(e)
    else:
        detail = ""
    problems = []
    for key, label in (
        ("CC_errors", "CC errors"),
        ("lost_frames", "lost frames"),
        ("freeze_count", "freezes"),
        ("blank_count", "blank pictures"),
        ("silent_count", "silences"),
        ("clipping_count", "clipping"),
    ):
        v = _num(e.get(key))
        if v:
            problems.append(f"{int(v):,} {label}")
    pid = e.get("pid")
    return Track(
        pid=pid if isinstance(pid, int) else None,
        codec=codec,
        detail=detail,
        bitrate=fmt_bps(_num(e.get("average_bitrate"))),
        problems=problems,
    )


def live_numbers(
    row: dict[str, Any], kind: str = "source"
) -> tuple[bool | None, float | None, float | None]:
    """(online, bitrate in bps, seconds up) from a source or target row's status.

    A target's status has no online flag, only `up_time` (0 while it isn't
    connected) and `stats.net_bitrate` in bps, so it counts as online while
    `up_time` is above zero.
    """
    st = _dict(row.get("status"))
    up = _num(st.get("up_time"))
    if kind == "target":
        bps = _num(_dict(st.get("stats")).get("net_bitrate"))
        online = None if up is None else up > 0
        return online, bps, up
    online = st.get("online") if isinstance(st.get("online"), bool) else None
    bps = _num(_dict(st.get("tr101")).get("bitrate"))
    if bps is None and _num(st.get("bitrate")) is not None:
        bps = _num(st.get("bitrate")) * 1000  # kbps
    return online, bps, up


def summarize(row: dict[str, Any]) -> SourceStatus:
    """The page's view of a source row from GET /sources/{id}."""
    st = _dict(row.get("status"))
    tr = _dict(st.get("tr101"))
    out = SourceStatus()

    out.online, bps, up = live_numbers(row)
    health = row.get("generalStatus")
    out.health = str(health) if health else None
    out.up_for = fmt_duration(up) if up is not None and out.online else None
    out.changed = str(st["change_time"]) if st.get("change_time") else None

    out.bitrate = fmt_bps(bps) if bps is not None else None
    maxb = _num(st.get("maxbitrate"))
    out.max_bitrate = fmt_bps(maxb) if maxb else None
    vbr = st.get("vbr_stream", _dict(tr.get("status")).get("vbr_stream"))
    out.vbr = vbr if isinstance(vbr, bool) else None

    out.broadcaster, out.broadcaster_address = _broadcaster(st)
    if st.get("source_ip"):
        out.input = str(st["source_ip"])
    software = [str(st[k]) for k in ("app", "device") if st.get(k)]
    if st.get("build"):
        software.append(f"build {st['build']}")
    out.software = " · ".join(software) or None
    out.encryption = _encryption(st)
    out.packets = _packets(st)

    if tr:
        out.tr101 = True
        ts = _dict(tr.get("status"))
        out.p1_ok = ts.get("p1_ok") if isinstance(ts.get("p1_ok"), bool) else None
        out.p2_ok = ts.get("p2_ok") if isinstance(ts.get("p2_ok"), bool) else None
        note = ts.get("tr101_error_string")
        out.tr101_note = str(note) if note and str(note) != "None" else None
        errors = [e for e in _list(tr.get("errors")) if isinstance(e, dict)]
        out.checks_run = len(errors)
        for e in errors:
            count = _num(e.get("count")) or 0
            if count > 0:
                name = str(e.get("name") or "?")
                pid = e.get("pid")
                out.failing.append(
                    Check(
                        name=_CHECK_LABELS.get(name, name.replace("_", " ")),
                        kind=_CHECK_TYPES.get(str(e.get("type")), str(e.get("type") or "")),
                        count=int(count),
                        pid=pid if isinstance(pid, int) and pid >= 0 else None,
                    )
                )
        out.failing.sort(key=lambda c: (c.kind, -c.count))
        for prog in _list(tr.get("programs")):
            if not isinstance(prog, dict):
                continue
            general = _dict(prog.get("general"))
            if out.program is None and general.get("name"):
                provider = f" ({general['provider']})" if general.get("provider") else ""
                out.program = f"{general['name']}{provider}"
            for e in _list(prog.get("epids")):
                if isinstance(e, dict):
                    out.tracks.append(_track(e))
    return out
