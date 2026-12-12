"""What's inside a source's transport stream: its programs and their PIDs.

Read from a source's live status (GET /sources/{id} → status.tr101.programs),
which the broadcaster fills in while TR 101 290 analysis runs on the source.
Grouped by program, so an MPTS from an IRD shows which program number and
PIDs carry which service: what a PID mapping profile or a demux source needs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.zen.status import Track, _dict, _list, _num, _track, fmt_bps, live_numbers


@dataclass
class Program:
    number: int | None
    name: str | None
    provider: str | None
    pmt_pid: int | None
    pcr_pid: int | None
    tracks: list[Track] = field(default_factory=list)
    bps: float = 0.0
    scrambled: bool = False

    @property
    def bitrate(self) -> str:
        return fmt_bps(self.bps) if self.bps else "—"


@dataclass
class Inspection:
    online: bool | None = None
    bitrate: str | None = None
    analysed: bool = False  # TR 101 290 data present at all
    programs: list[Program] = field(default_factory=list)

    @property
    def kind(self) -> str:
        if not self.programs:
            return "—"
        return f"MPTS · {len(self.programs)} programs" if len(self.programs) > 1 else "SPTS"


def _pid(value: Any) -> int | None:
    return value if isinstance(value, int) and value >= 0 else None


def inspect(row: dict[str, Any]) -> Inspection:
    """Programs in a source row from GET /sources/{id}, in program-number order."""
    out = Inspection()
    online, bps, _ = live_numbers(row)
    out.online = online
    out.bitrate = fmt_bps(bps) if bps is not None else None
    tr = _dict(_dict(row.get("status")).get("tr101"))
    out.analysed = bool(tr)
    for prog in _list(tr.get("programs")):
        if not isinstance(prog, dict):
            continue
        general = _dict(prog.get("general"))
        p = Program(
            number=_pid(general.get("number")),
            name=str(general["name"]) if general.get("name") else None,
            provider=str(general["provider"]) if general.get("provider") else None,
            pmt_pid=_pid(general.get("pmt_pid")),
            pcr_pid=_pid(general.get("pcr_pid")),
        )
        for e in _list(prog.get("epids")):
            if not isinstance(e, dict):
                continue
            track = _track(e)
            if e.get("scrambled"):
                track.problems.insert(0, "scrambled")
                p.scrambled = True
            p.tracks.append(track)
            p.bps += _num(e.get("average_bitrate")) or 0
        p.tracks.sort(key=lambda t: (t.pid is None, t.pid or 0))
        out.programs.append(p)
    out.programs.sort(key=lambda p: (p.number is None, p.number or 0))
    return out
