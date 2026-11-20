"""Declared environment contracts of a design's top ports (design input).

A contract states what the design's environment guarantees on its inputs, with
the design-input text that says so. It is typed: a closed set of kinds, each
with fixed fields. Program-generated proof decks turn a valid contract into the
one assume it states and list it among the row's assumptions with its citation.
No file, no contract: nothing is assumed. A malformed contract, or one whose
signals are not top ports or whose citation is not a non-empty line of the
design input, is refused; the caller then measures nothing it would depend on.

Files: input/verification/environment_contracts.json (every delivery route) and
input/verification/<ic|ip>/environment_contracts.json (that route only: an IC chip
wrapper and an IP hard macro expose different top ports).
  {"contracts": [{"kind": "req_ack_no_ack_without_req",
                  "req": "<top output>[<bit>]", "ack": "<top input>[<bit>]",
                  "clock": "<top input>", "resets": ["<active-low top input>", ...],
                  "source": [{"file": "input/...", "line": N}, ...]}]}

Kind req_ack_no_ack_without_req: the acknowledge is sampled only while the
request is outstanding. At every rising edge of `clock` with every listed reset
released in the previous step, the sampled `ack` implies the sampled `req`. List
only the resets the cited text exempts (normally the ack domain's own reset, which
holds the receiving logic so the ack has no effect); a reset the text does not
exempt must not be listed, since it would weaken the stated contract.
Nothing about latency or data.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

FILE = "input/verification/environment_contracts.json"
KINDS = {"req_ack_no_ack_without_req": {"req", "ack", "clock", "resets", "source"}}
_SIGNAL = re.compile(r"([A-Za-z_]\w*)(?:\[(\d+)\])?")


class Refusal(ValueError):
    """The declared contracts cannot be used as stated."""


def files(route_target=None) -> list[str]:
    """The contract files a route reads, shared first."""
    return [FILE] + ([f"input/verification/{route_target}/environment_contracts.json"]
                     if route_target in {"ic", "ip"} else [])


def load(project: Path, ports: dict, route_target=None) -> list[dict]:
    """Valid contracts ([] when none are declared). ports: {name: {"direction", "bits"}}."""
    items = []
    for name in files(route_target):
        path = Path(project) / name
        if not path.is_file():
            continue
        try:
            document = json.loads(path.read_text())
        except ValueError as exc:
            raise Refusal(f"{name} is not JSON: {exc}") from exc
        contracts = document.get("contracts") if isinstance(document, dict) else None
        if not isinstance(contracts, list):
            raise Refusal(f"{name} has no contracts list")
        items += contracts
    return [_check(Path(project), ports, index, item) for index, item in enumerate(items)]


def _signal(ports, text, direction=None):
    match = _SIGNAL.fullmatch(str(text or ""))
    if not match or match[1] not in ports:
        raise Refusal(f"{text!r} is not a top port")
    port = ports[match[1]]
    width = len(port.get("bits") or [])
    bit = int(match[2]) if match[2] is not None else None
    if (bit is None and width != 1) or (bit is not None and bit >= width):
        raise Refusal(f"{text!r} is not one bit of top port {match[1]} ({width} bits)")
    if direction and port.get("direction") != direction:
        raise Refusal(f"{text!r} is not a top {direction}")
    return match[1] if bit is None else f"{match[1]}[{bit}]"


def _check(project, ports, index, item):
    if not isinstance(item, dict) or item.get("kind") not in KINDS:
        raise Refusal(f"contract {index}: kind must be one of {sorted(KINDS)}")
    fields = KINDS[item["kind"]]
    if set(item) - {"kind"} != fields:
        raise Refusal(f"contract {index}: fields must be exactly {sorted(fields)}")
    sources = item["source"]
    if not isinstance(sources, list) or not sources:
        raise Refusal(f"contract {index}: no source citation")
    cited = []
    for source in sources:
        name = str(source.get("file", "")) if isinstance(source, dict) else ""
        line = source.get("line") if isinstance(source, dict) else None
        path = (project / name).resolve()
        if not name.startswith("input/") or (project / "input").resolve() not in path.parents \
                or not path.is_file() or type(line) is not int or line < 1:
            raise Refusal(f"contract {index}: citation {source!r} is not a line of the design input")
        lines = path.read_text(errors="replace").splitlines()
        if line > len(lines) or not lines[line - 1].strip():
            raise Refusal(f"contract {index}: citation {name}:{line} is not a non-empty line")
        cited.append({"file": name, "line": line, "text": lines[line - 1].strip()})
    resets = item["resets"]
    if not isinstance(resets, list) or not resets:
        raise Refusal(f"contract {index}: resets must list the active-low resets that disable it")
    return {"kind": item["kind"], "id": f"env_{index + 1}",
            "req": _signal(ports, item["req"], "output"), "ack": _signal(ports, item["ack"], "input"),
            "clock": _signal(ports, item["clock"], "input"),
            "resets": [_signal(ports, r, "input") for r in resets], "source": cited}


def assume_lines(contract: dict) -> list[str]:
    """The SystemVerilog the harness adds for one contract ($global_clock harness)."""
    name, clock = "m_" + contract["id"], contract["clock"]
    released = " && ".join(f"$past({r})" for r in contract["resets"])
    citation = "; ".join(f"{s['file']}:{s['line']}" for s in contract["source"])
    return [f"    // environment contract {contract['kind']} ({citation})",
            f"    always @($global_clock) if (cdc_past_valid && {clock} && !$past({clock}) && {released})",
            f"        {name}: assume (!$past({contract['ack']}) || $past({contract['req']}));"]


def describe(contract: dict) -> str:
    citation = "; ".join(f"{s['file']}:{s['line']} \"{s['text']}\"" for s in contract["source"])
    return (f"m_{contract['id']} {contract['kind']}: {contract['ack']} only while {contract['req']} "
            f"at {contract['clock']} rising edges, resets {', '.join(contract['resets'])} released ({citation})")
