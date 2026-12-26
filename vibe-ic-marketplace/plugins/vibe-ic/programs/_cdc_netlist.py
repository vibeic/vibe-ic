#!/usr/bin/env python3
"""_cdc_netlist.py — the step-3 CDC/RDC rules over a Yosys JSON netlist.

Review row 3 (70-step migration, lane mig-rtlver): no CDC/RDC engine exists in
the image (Verilator 5.053 rejects `--cdc`; no LibreLane step, no OpenROAD
command), so the rules stay ours. What moves is their INPUT. The regex front
ends in `cdc_async_input_check`, `clock_domain_reg_crossing_check` and
`reset_dependency_check` re-derive from RTL text what a netlist states: which
flop is clocked by which net, which net resets it (async or sync), what feeds
its D pin, and which names are top-level ports. A spelling decided a verdict
there (#2063: an internal `b_raw` wire read as an async input port); here
port-ness, clock and reset are structural facts.

FRONT END. The netlist is exactly what LibreLane's `Yosys.JsonHeader` writes
(librelane/scripts/pyosys/json_header.py in vibeic-eda 0.3.77):

    hierarchy -check -top <T> -nokeep_prints -nokeep_asserts
    rename -top <T>; proc; flatten; opt_clean -purge; json -o <out>

`build()` runs those passes (local yosys, else the image
`librelane_contract.resolve_image` answers), retains their raw JSON, then runs
native constant normalization in a fresh invocation of the same engine. The
explicit second step folds binary constant expressions without optimizing flop
types or clock inversions. Both invocations and artifacts bind the CDC input;
this extension is not a claim about LibreLane's own JsonHeader pass list.
`load()` accepts either the normalized output or a LibreLane
`Yosys.JsonHeader` `json_h` file. After `proc` without `opt_dff`, a sync
reset is the outermost `$mux` in front of D with a constant arm, an enable is
a `$mux` whose other arm is the flop's own Q, and an async reset is the `ARST`
pin of `$adff` or the constant-valued `ALOAD` of `$aldff`.

SystemVerilog source uses the native Slang reader in one compilation unit,
with the existing package/import ordering before elaboration. Plain Verilog
keeps the legacy reader. Both preserve the CDC producer's default SYNTHESIS
define, and the actual frontend/read order remain part of the native binding.

The step switch (`librelane_contract.selected_mode(project, "3")`):
  direct    — regex front ends only (explicit opt-out)
  librelane — the netlist rules decide; a missing netlist refuses (no fallback)
  dual      — both run; findings are the union and every disagreement between
              the two front ends is reported by name.

chip-AGNOSTIC: nothing here names a design, PDK, cell or vendor. The only
names consulted are yosys's own internal cell types.
"""
from __future__ import annotations

import vibeic_temp as _vtmp

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

#: Where the runner writes the netlist and where the gates read it.
NETLIST_REL = "reports/phase2/cdc/netlist.json"
NETLIST_LOG_REL = "reports/phase2/cdc/netlist.yosys.log"
NETLIST_RAW_REL = "reports/phase2/cdc/netlist.raw.json"
NETLIST_NORMALIZE_LOG_REL = "reports/phase2/cdc/netlist.normalize.yosys.log"

#: `librelane/scripts/pyosys/json_header.py` after reading the sources.
JSON_HEADER_PASSES = (
    "hierarchy -check -top {top} -nokeep_prints -nokeep_asserts",
    "rename -top {top}",
    "proc",
    "flatten",
    "opt_clean -purge",
)

# A fresh native read is intentional: the active Slang design does not fold
# every constant expression in-place. Preserve unknowns and native clock edges;
# in particular do not use opt_dff, -full or -undriven here.
#: opt_expr drops a pair of inverters in series (a buffer) only one bit wide.
CONSTANT_NORMALIZATION_PASSES = ("simplemap t:$not; opt_expr -keepdc -noclkinv", "opt_clean -purge")

FLOP_TYPES = {"$dff", "$adff", "$dffe", "$adffe", "$sdff", "$sdffe",
              "$sdffce", "$dffsr", "$dffsre", "$aldff", "$aldffe"}
_INTERNAL_ADFF_RE = re.compile(r"^\$_DFF_([NP])([NP])([01])_$")
_INTERNAL_DFF_RE = re.compile(r"^\$_DFF_([NP])_$")
_INTERNAL_DFFSR_RE = re.compile(r"^\$_DFFSR_[NP]{3}_$")
#: Single-input cells a clock or reset may pass through and stay the same net.
_TRANSPARENT = {"$buf", "$pos", "$not", "$_BUF_", "$_NOT_"}
_MEMORY = {"$mem", "$mem_v2", "$memrd", "$memrd_v2"}
_OUTPUT_PORTS = {"Y", "Q", "RD_DATA", "DATA"}


class Refusal(RuntimeError):
    def __init__(self, code: str, detail: str):
        self.code = code
        super().__init__(f"{code}: {detail}")


def _is_flop_type(cell_type: str) -> bool:
    return (cell_type in FLOP_TYPES
            or _INTERNAL_ADFF_RE.fullmatch(cell_type) is not None
            or _INTERNAL_DFF_RE.fullmatch(cell_type) is not None
            or _INTERNAL_DFFSR_RE.fullmatch(cell_type) is not None)


def gate_mode(project: Path) -> str:
    """The step-3 front-end mode from the project's step switch."""
    import librelane_contract
    return librelane_contract.selected_mode(Path(project), "3")


# ─────────────────────────────── front end ────────────────────────────────

def _uses_slang(files: List[Path], sv: bool = True) -> bool:
    return sv and any(Path(f).suffix == ".sv" for f in files)


def _read_order(files: List[Path], sv: bool = True) -> List[Path]:
    if _uses_slang(files, sv):
        from rtl_transitive_cone import topological_package_first
        return topological_package_first(list(files))
    return list(files)


def yosys_script(files: List[Path], top: Optional[str], out: Path,
                 sv: bool = True, *, parameters=None) -> str:
    from flow_config import parameter_args
    parameters = parameters or {}
    if _uses_slang(files, sv):
        files = _read_order(files, sv)
        if any(any(c.isspace() or c in ';"\\' for c in str(f)) for f in files):
            raise Refusal("CDC_NETLIST_UNSUPPORTED_PATH",
                          "read_slang cannot represent the selected source path token")
        reads = ["read_slang --single-unit " + (f"--top {top} " if top else "")
                 + " ".join([*parameter_args(parameters, "slang"), *map(str, files)])]
    else:
        reads = [f"read_verilog {'-sv ' if sv else ''}-defer {f}" for f in files]
    passes = list(JSON_HEADER_PASSES)
    if top:
        passes = [p.format(top=top) for p in passes]
    else:
        passes = ["hierarchy -check -auto-top -nokeep_prints -nokeep_asserts"
                  ] + passes[2:]
    if parameters and not _uses_slang(files, sv):
        if top is None:
            passes[0] = "hierarchy -check -nokeep_prints -nokeep_asserts"
            reads.append("hierarchy -auto-top")
            reads.append("chparam " + " ".join(
                f"-set {name} {value}" for name, value in parameters.items()) + " A:top")
        else:
            passes[0] += " " + " ".join(parameter_args(parameters, "yosys"))
    return "; ".join(reads + passes + [f"json -o {out}"])


def normalization_script(raw: Path, out: Path) -> str:
    """Native JSON constant folding, in a separate invocation of the producer."""
    return "; ".join([f"read_json {raw}", *CONSTANT_NORMALIZATION_PASSES,
                      f"json -o {out}"])


def _load_latched_clock_gates(nl: "Netlist") -> None:
    """A low-phase latch holds an AND gate's enable throughout clock high."""
    ports = nl.port_bits
    for cell in nl.cells.values():
        conn = cell.get("connections", {})
        if (cell["type"] not in {"$and", "$logic_and", "$_AND_"} or set(conn) != {"A", "B", "Y"}
                or any(len(bits) != 1 for bits in conn.values())):
            continue
        output = conn["Y"][0]
        for clock, enable in ((conn["A"][0], conn["B"][0]), (conn["B"][0], conn["A"][0])):
            if (any(nl.is_const(bit) or bit in nl.ambiguous_drivers for bit in (clock, enable, output))
                    or output in ports or enable in ports):
                continue
            driver = nl.drivers.get(enable)
            latch = nl.cells[driver[0]] if driver and driver[1] == "Q" else {}
            pins = latch.get("connections", {})
            low_phase = (latch.get("type") == "$_DLATCH_N_"
                         or (latch.get("type") == "$dlatch"
                             and _int(latch.get("parameters", {}).get("EN_POLARITY", 1)) == 0))
            latch_clock = pins.get("E" if latch.get("type") == "$_DLATCH_N_" else "EN")
            if low_phase and latch_clock == [clock] and pins.get("Q") == [enable]:
                nl.clock_parents[output] = clock


def _load_clock_gates(project: Path, nl: "Netlist") -> dict:
    """Use the native JsonHeader library configuration for clock-only ancestry."""
    import fnmatch
    config = project / "phase3/librelane/step2/header_resolved.json"
    nl.clock_parents.clear()
    if not config.is_file():
        return {}
    cfg = json.loads(config.read_text())
    libraries = cfg.get("LIB", {})
    paths = [p for pattern, group in libraries.items()
             if fnmatch.fnmatchcase(cfg.get("DEFAULT_CORNER", ""), pattern) for p in group]
    for path in paths:
        if not Path(path).is_file():
            continue
        from libparse import LibertyParser
        with Path(path).open(encoding="utf8") as stream:
            library = LibertyParser(stream).ast
        for master in library.children:
            if master.id != "cell":
                continue
            pins, pending = [], list(reversed(master.children))
            while pending:
                node = pending.pop()
                if node.id == "pin":
                    pins.append(node)
                elif node.id in ("bus", "bundle"):
                    pending.extend(reversed(node.children))
            clock = [str(pin.args[0]).strip('"') for pin in pins
                     if any(attr.id == "clock_gate_clock_pin" and attr.value.strip('"') == "true"
                            for attr in pin.children)]
            outputs = []
            for pin in pins:
                if not any(attr.id == "clock_gate_out_pin" and attr.value.strip('"') == "true"
                           for attr in pin.children):
                    continue
                arcs = {tuple(next((attr.value.strip('"') for attr in arc.children if attr.id == key), None)
                              for key in ("related_pin", "timing_sense"))
                        for arc in pin.children if arc.id == "timing"}
                if len(clock) == 1 and arcs == {(clock[0], "positive_unate")}:
                    outputs.append(str(pin.args[0]).strip('"'))
            if len(clock) != 1:
                continue
            for cell in nl.cells.values():
                if cell["type"] == str(master.args[0]).strip('"'):
                    conn = cell["connections"]
                    if len(conn.get(clock[0], [])) == 1:
                        for output in outputs:
                            if len(conn.get(output, [])) == 1:
                                nl.clock_parents[conn[output][0]] = conn[clock[0]][0]
    return cfg


def _load_combinational_clock_gates(project: Path, nl: "Netlist", config: dict) -> None:
    """Clock gating preserves the source domain, independently of gate hazards."""
    from l_doc_consumer_contract import load_l_doc, l_doc_fields

    timing = l_doc_fields(load_l_doc(project, "L8")[1])
    clocks = config.get("CLOCK_PORT") or []
    clocks = [clocks] if isinstance(clocks, str) else list(clocks)
    for row in timing.get("clock_domains") or []:
        if isinstance(row, dict) and isinstance(row.get("source_pin"), str):
            clocks.append(row["source_pin"])
    nl.clock_boundaries = {bit for group in timing.get("clock_groups") or []
        if isinstance(group, dict) and group.get("relationship") == "asynchronous"
        for name in group.get("clocks") or [] for bit in nl.named_bits.get(name, [])}
    clock_bits = {flop.clk for flop in nl.flops}
    clock_bits.update(bit for name in clocks for bit in nl.named_bits.get(name, []))
    _load_latched_clock_gates(nl)
    seeds = {nl.root(bit, clock=True) for bit in clock_bits}
    resolved, active, parents = {}, set(), {}

    def origin(bit):
        if nl.is_const(bit) or bit in nl.ambiguous_drivers:
            return set()
        if bit in nl.clock_boundaries or bit in active:
            return {bit}
        if bit in resolved:
            return resolved[bit]
        active.add(bit)
        driver = nl.drivers.get(bit)
        cell = nl.cells[driver[0]] if driver else {}
        pins, kind = cell.get("connections", {}), cell.get("type")
        result = {bit} if bit in seeds else set()
        if bit in nl.clock_parents:
            result = origin(nl.clock_parents[bit])
        elif kind in _TRANSPARENT:
            result = origin(pins["A"][0])
        elif (kind in {"$and", "$or", "$logic_and", "$logic_or", "$_AND_", "$_OR_", "$mux", "$_MUX_"}
              and all(len(pins.get(pin, [])) == 1 for pin in ("A", "B", "Y"))):
            candidates = [(pins[pin][0], origin(pins[pin][0])) for pin in ("A", "B")]
            sources = set().union(*(sources for _input, sources in candidates))
            if len(sources) == 1 and bit not in sources:
                parents[bit] = next(input_bit for input_bit, sources in candidates if sources)
                result = sources
            elif sources:
                # A gate combining unrelated clocks is its own clock source.
                result = {bit}
        active.remove(bit)
        resolved[bit] = result
        return result

    for bit in clock_bits:
        origin(bit)
    nl.clock_parents.update(parents)


def build(project: Path, rtl_files: List[Path], top: Optional[str],
          image: Optional[str] = None, docker: str = "docker") -> Path:
    """Run native JsonHeader and constant normalization, retaining both logs."""
    project = Path(project).resolve()
    out = project / NETLIST_REL
    log = project / NETLIST_LOG_REL
    raw = project / NETLIST_RAW_REL
    normalize_log = project / NETLIST_NORMALIZE_LOG_REL
    out.unlink(missing_ok=True)
    raw.unlink(missing_ok=True)
    normalize_log.unlink(missing_ok=True)
    if not rtl_files:
        raise Refusal("CDC_NETLIST_NO_RTL", "no RTL source files")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".json.tmp")
    tmp.unlink(missing_ok=True)
    raw_tmp = raw.with_suffix(".json.tmp")
    raw_tmp.unlink(missing_ok=True)
    files = _read_order([Path(f).resolve() for f in rtl_files])
    from flow_config import design_parameters, native_parameters
    runtime_file = project / "work/flow/native_overrides.json"
    parameters = (design_parameters(project, top=top) if top is not None else
                  native_parameters(json.loads(runtime_file.read_text()) if runtime_file.is_file() else {}))
    script = yosys_script(files, top, raw_tmp, parameters=parameters)
    local_yosys = shutil.which("yosys")
    if local_yosys:
        import synth_frontend as _sf
        probe = subprocess.run([local_yosys, "-p", "read_slang -help"],
                               capture_output=True, text=True)
        if _sf.read_slang_is_builtin(probe.stdout + probe.stderr):
            argv = ["yosys", "-q", "-p", script]
        else:
            local_yosys = None
    if not local_yosys:
        # Only the docker path needs an image: the caller's, else the one the
        # contract resolves (switch `image` > VIBEIC_LIBRELANE_IMAGE > this
        # host's released image). A refusal names the resolver's cause.
        if not image:
            import librelane_contract as _ll
            try:
                image = _ll.resolve_image(project)
            except _ll.Refusal as exc:
                raise Refusal("CDC_NETLIST_TOOL_UNAVAILABLE",
                              f"no yosys on PATH and no image: {exc}") from None
        import _docker_memory as _dmem
        mounts = {project} | {f.parent for f in files
                              if not f.parent.is_relative_to(project)}
        vols: List[str] = []
        for m in sorted(mounts):
            vols += ["-v", f"{m}:{m}"]
        argv = [docker, "run", *_vtmp.docker_mounts(), *_dmem.docker_memory_flags(), "--rm", "--network", "none",
                "-u", f"{os.getuid()}:{os.getgid()}", *vols,
                "--entrypoint", "yosys", image, "-q", "-p", script]
    done = subprocess.run(argv, capture_output=True, text=True)
    log.write_text("$ " + " ".join(argv) + "\n" + done.stdout + done.stderr)
    if done.returncode or not raw_tmp.is_file():
        raise Refusal("CDC_NETLIST_BUILD_FAILED",
                      f"yosys rc={done.returncode}; {NETLIST_LOG_REL}")
    raw_tmp.replace(raw)
    # Reuse the entire engine/container/memory/mount/user prefix. A fresh process
    # is necessary for this native normalization, not a different backend.
    normalize_argv = argv[:-3] + ["-q", "-p", normalization_script(raw, tmp)]
    normalized = subprocess.run(normalize_argv, capture_output=True, text=True)
    normalize_log.write_text("$ " + " ".join(normalize_argv) + "\n"
                             + normalized.stdout + normalized.stderr)
    if normalized.returncode or not tmp.is_file():
        raise Refusal("CDC_NETLIST_BUILD_FAILED",
                      f"normalization yosys rc={normalized.returncode}; "
                      f"{NETLIST_NORMALIZE_LOG_REL}")
    nl = load(tmp)
    if top and nl.top != top:
        raise Refusal("CDC_NETLIST_TOP_MISMATCH", "native JSON top differs from requested top")
    tmp.replace(out)
    return out


# ─────────────────────────────── the model ────────────────────────────────

def _int(value) -> int:
    if isinstance(value, int):
        return value
    text = str(value)
    return int(text, 2) if set(text) <= {"0", "1"} else int(text)


@dataclass
class Flop:
    name: str
    type: str
    clk: object
    clk_pol: int
    d: List[object]
    q: List[object]
    arst: Optional[object] = None
    srst: Optional[object] = None      # outermost reset-mux select
    label: str = ""
    arst_pin: Optional[str] = None   # native pin; arst stays the shared reset bit
    arst_pol: Optional[int] = None   # active level at the native pin
    arst_value: Optional[List[str]] = None  # native Q/AD bit order (LSB first)
    arst_source: str = ""            # native cell source location
    srst_origin: str = "native_pin"  # an outer D-mux is only a role candidate


@dataclass
class Netlist:
    top: str
    ports: Dict[str, Tuple[str, List[object]]]
    cells: Dict[str, dict]
    names: Dict[object, str]
    drivers: Dict[object, Tuple[str, str]] = field(default_factory=dict)
    flops: List[Flop] = field(default_factory=list)
    memories: int = 0
    ambiguous_drivers: Set[int] = field(default_factory=set)
    clock_parents: Dict[object, object] = field(default_factory=dict)
    clock_boundaries: Set[object] = field(default_factory=set)
    named_bits: Dict[str, List[object]] = field(default_factory=dict)

    @property
    def port_bits(self) -> Dict[object, str]:
        return {b: n for n, (d, bits) in self.ports.items()
                if d in ("input", "inout") for b in bits}

    def is_const(self, bit) -> bool:
        return isinstance(bit, str)

    def flop_of_q(self) -> Dict[object, Flop]:
        return {b: f for f in self.flops for b in f.q}

    def root(self, bit, limit: int = 32, *, clock: bool = False) -> object:
        """Follow a net back through single-input buffers/inverters."""
        for _ in range(limit):
            if clock and bit in self.clock_boundaries:
                return bit
            if clock and bit in self.clock_parents:
                bit = self.clock_parents[bit]
                continue
            drv = self.drivers.get(bit)
            if not drv:
                return bit
            cell = self.cells[drv[0]]
            if cell["type"] not in _TRANSPARENT:
                return bit
            bit = cell["connections"]["A"][0]
        return bit

    def bit_label(self, bit, port_labels: Optional[Dict[object, str]] = None) -> str:
        if self.is_const(bit):
            return f"const:{bit}"
        port = port_labels if port_labels is not None else {
            b: n for n, (_d, bits) in self.ports.items() for b in bits}
        if bit in port:
            return port[bit]
        return self.names.get(bit, f"net#{bit}")

    @property
    def clock_port_labels(self) -> Dict[object, str]:
        """Keep each vector port's native bit identity in clock domains.

        A bus name describes several independent clocks. Native bit numbers
        remain unambiguous across ascending/nonzero-based source ranges and
        aliases, without changing the ordinary signal/port census labels.
        """
        return {bit: (name if len(bits) == 1 else f"{name}:net#{bit}")
                for name, (_direction, bits) in self.ports.items()
                for bit in bits}

    def domain(self, flop: Flop,
               port_labels: Optional[Dict[object, str]] = None) -> str:
        return self.bit_label(self.root(flop.clk, clock=True), self.clock_port_labels
                              if port_labels is None else port_labels)

    def sample_edge(self, flop: Flop) -> int:
        """Clock edge at the root net, accounting for transparent inversions."""
        bit = flop.clk
        edge = flop.clk_pol
        for _ in range(32):
            if bit in self.clock_boundaries:
                break
            if bit in self.clock_parents:
                bit = self.clock_parents[bit]
                continue
            drv = self.drivers.get(bit)
            if not drv:
                break
            cell = self.cells[drv[0]]
            if cell["type"] not in _TRANSPARENT:
                break
            if cell["type"] in {"$not", "$_NOT_"}:
                edge ^= 1
            bit = cell["connections"]["A"][0]
        return edge

    def cone(self, bits: Iterable, skip: Optional[Set[object]] = None, *,
             q_of: Optional[Dict[object, Flop]] = None,
             ports: Optional[Dict[object, str]] = None
             ) -> Tuple[Set[object], Set[object]]:
        """Backward combinational cone. Returns (flop Q bits, port bits)."""
        q_of = self.flop_of_q() if q_of is None else q_of
        ports = self.port_bits if ports is None else ports
        seen: Set[object] = set()
        found_q: Set[object] = set()
        found_p: Set[object] = set()
        stack = [b for b in bits if not self.is_const(b)]
        while stack:
            bit = stack.pop()
            if bit in seen or (skip and bit in skip):
                continue
            seen.add(bit)
            if bit in q_of:
                found_q.add(bit)
                continue
            if bit in ports:
                found_p.add(bit)
                continue
            drv = self.drivers.get(bit)
            if not drv:
                continue
            cell = self.cells[drv[0]]
            if _is_flop_type(cell["type"]) or cell["type"] in _MEMORY:
                continue
            for pin, conn in cell["connections"].items():
                if cell.get("port_directions", {}).get(pin) == "output" or \
                        (not cell.get("port_directions") and pin in _OUTPUT_PORTS):
                    continue
                stack.extend(b for b in conn if not self.is_const(b))
        return found_q, found_p

    def direct_source(self, flop: Flop, index: int, *,
                      ports: Optional[Dict[object, str]] = None
                      ) -> Optional[object]:
        """The one bit D[index] samples with no logic between, else None.

        Passing a `$mux` is allowed when its other arm is a constant (reset or
        clear) or the flop's own Q (hold/enable): those arms add no data.
        """
        bit = flop.d[index]
        own = flop.q[index]
        ports = self.port_bits if ports is None else ports
        for _ in range(64):
            if self.is_const(bit):
                return None
            drv = self.drivers.get(bit)
            if not drv:
                return bit
            cell = self.cells[drv[0]]
            if _is_flop_type(cell["type"]) or bit in ports:
                return bit
            if cell["type"] in ("$buf", "$pos", "$_BUF_"):
                bit = cell["connections"]["A"][0]
                continue
            if cell["type"] in ("$mux", "$_MUX_"):
                conns = cell["connections"]
                pos = conns["Y"].index(bit)
                arms = (conns["A"][pos], conns["B"][pos])
                data = [a for a in arms if not self.is_const(a) and a != own]
                if len(data) != 1:
                    return None
                bit = data[0]
                continue
            return None
        return None


def _outer_reset_mux(nl: Netlist, d_bits: List[object]) -> Optional[object]:
    """The select of the $mux driving every D bit with a constant arm."""
    selects: Set[object] = set()
    for bit in d_bits:
        drv = nl.drivers.get(bit)
        if not drv:
            return None
        cell = nl.cells[drv[0]]
        if cell["type"] not in ("$mux", "$_MUX_"):
            return None
        conns = cell["connections"]
        pos = conns["Y"].index(bit)
        if not (nl.is_const(conns["A"][pos]) or nl.is_const(conns["B"][pos])):
            return None
        selects.add(conns["S"][0])
    return selects.pop() if len(selects) == 1 else None


def _aload_binary_value(nl: Netlist, bits: List[object],
                        ambiguous_drivers: Set[int]) -> Optional[List[str]]:
    """Prove literal AD or Slang's scalar logical-not of a binary literal.

    This is deliberately one native cell shape, with no traversal or general
    expression evaluation. Dynamic/unknown operands, cycles, other logic and
    multiply driven or externally driven nets cannot establish a reset value.
    The raw connectivity and reset pin remain untouched.
    """
    value = []
    for bit in bits:
        if bit in ("0", "1"):
            value.append(bit)
            continue
        driver = nl.drivers.get(bit)
        if (type(bit) is not int or not driver or bit in ambiguous_drivers
                or bit in nl.port_bits):
            return None
        cell = nl.cells[driver[0]]
        conn = cell.get("connections", {})
        if (cell["type"] != "$logic_not" or driver[1] != "Y"
                or set(conn) != {"A", "Y"} or conn["Y"] != [bit]
                or conn["A"] not in (["0"], ["1"])
                or cell.get("port_directions") != {"A": "input", "Y": "output"}):
            return None
        value.append("1" if conn["A"] == ["0"] else "0")
    return value


def load(path: Path, top: Optional[str] = None) -> Netlist:
    """Read a Yosys JSON netlist (JsonHeader shape) into the CDC model."""
    def unique_members(pairs):
        members = {}
        for key, value in pairs:
            if key in members:
                raise ValueError(f"duplicate member {key!r}")
            members[key] = value
        return members

    def reject_constant(token):
        raise ValueError(f"invalid JSON constant {token}")

    try:
        doc = json.loads(Path(path).read_text(), object_pairs_hook=unique_members,
                         parse_constant=reject_constant)
    except (OSError, ValueError) as exc:
        raise Refusal("CDC_NETLIST_UNREADABLE", f"{path}: {exc}") from exc
    mods = doc.get("modules") if isinstance(doc, dict) else None
    if not isinstance(mods, dict) or not mods:
        raise Refusal("CDC_NETLIST_UNREADABLE", f"{path}: no modules")
    if top is None:
        tops = [n for n, m in mods.items()
                if _int(m.get("attributes", {}).get("top", 0) or 0)]
        if len(tops) != 1:
            tops = [n for n, m in mods.items()
                    if not _int(m.get("attributes", {}).get("blackbox", 0) or 0)]
        if len(tops) != 1:
            raise Refusal("CDC_NETLIST_TOP_AMBIGUOUS", f"{path}: {sorted(tops)}")
        top = tops[0]
    if top not in mods:
        raise Refusal("CDC_NETLIST_TOP_MISSING", f"{path}: {top}")
    mod = mods[top]
    for field in ("ports", "cells", "netnames"):
        if not isinstance(mod, dict) or not isinstance(mod.get(field), dict):
            raise Refusal("CDC_NETLIST_UNREADABLE", f"{path}: missing or invalid {field} for {top}")
    ports = {n: (p.get("direction", ""), list(p.get("bits", [])))
             for n, p in mod.get("ports", {}).items()}
    names: Dict[object, str] = {}
    for n, net in sorted(mod.get("netnames", {}).items(),
                         key=lambda kv: (_int(kv[1].get("hide_name", 0)), kv[0])):
        for i, b in enumerate(net.get("bits", [])):
            if isinstance(b, int) and b not in names:
                width = len(net.get("bits", []))
                names[b] = n if width == 1 else f"{n}[{i}]"
    nl = Netlist(top=top, ports=ports, cells=mod.get("cells", {}), names=names)
    nl.named_bits = {name: list(net.get("bits", [])) for name, net in mod.get("netnames", {}).items()}
    for name, net in mod.get("netnames", {}).items():
        width = len(net.get("bits", []))
        if width > 1:
            for index, bit in enumerate(net["bits"]):
                index = net.get("offset", 0) + (width - 1 - index if net.get("upto") else index)
                nl.named_bits[f"{name}[{index}]"] = [bit]
    for name, (_direction, bits) in ports.items():
        nl.named_bits.setdefault(name, bits)
    port_labels = {b: n for n, (_d, bits) in ports.items() for b in bits}
    ambiguous_drivers: Set[int] = set()
    for cname, cell in nl.cells.items():
        dirs = cell.get("port_directions") or {}
        for pin, conn in cell.get("connections", {}).items():
            out = dirs.get(pin) == "output" if dirs else pin in _OUTPUT_PORTS
            if out:
                for b in conn:
                    if isinstance(b, int):
                        if b in nl.drivers:
                            ambiguous_drivers.add(b)
                        nl.drivers[b] = (cname, pin)
        if cell["type"] in _MEMORY:
            nl.memories += 1
    nl.ambiguous_drivers = ambiguous_drivers
    for cname, cell in nl.cells.items():
        if not _is_flop_type(cell["type"]):
            continue
        c = cell["connections"]
        params = cell.get("parameters", {})
        internal = _INTERNAL_ADFF_RE.fullmatch(cell["type"])
        internal_dff = _INTERNAL_DFF_RE.fullmatch(cell["type"])
        if internal_dff:
            if (set(c) != {"C", "D", "Q"}
                    or len(c["C"]) != 1 or not c["D"] or len(c["D"]) != len(c["Q"])):
                raise Refusal("CDC_NETLIST_UNSUPPORTED_DFF",
                              f"{cname} ({cell['type']}): expected scalar C and matching D/Q")
            flop = Flop(name=cname, type=cell["type"], clk=c["C"][0],
                        clk_pol=1 if internal_dff.group(1) == "P" else 0,
                        d=list(c["D"]), q=list(c["Q"]))
            flop.srst = _outer_reset_mux(nl, flop.d)
            if flop.srst is not None:
                flop.srst_origin = "d_mux_candidate"
            flop.label = nl.bit_label(flop.q[0], port_labels).split("[")[0]
            nl.flops.append(flop)
            continue
        if internal:
            if (set(c) != {"C", "D", "Q", "R"}
                    or any(len(c[pin]) != 1 for pin in c)):
                raise Refusal("CDC_NETLIST_UNSUPPORTED_ASYNC_CONTROL",
                              f"{cname} ({cell['type']}): expected scalar C/D/Q/R")
            flop = Flop(name=cname, type=cell["type"], clk=c["C"][0],
                        clk_pol=1 if internal.group(1) == "P" else 0,
                        d=list(c["D"]), q=list(c["Q"]), arst=c["R"][0],
                        arst_pin="R", arst_pol=1 if internal.group(2) == "P" else 0,
                        arst_value=[internal.group(3)],
                        arst_source=cell.get("attributes", {}).get("src", ""))
            flop.label = nl.bit_label(flop.q[0], port_labels).split("[")[0]
            nl.flops.append(flop)
            continue
        async_pins = set(c) & {"ARST", "ALOAD", "SET", "CLR"}
        # One arst bit cannot represent independent set/clear controls. Refuse
        # at the shared loader so every ordinary CDC/RDC consumer fails closed.
        if (cell["type"] in {"$dffsr", "$dffsre"} or async_pins & {"SET", "CLR"}
                or _INTERNAL_DFFSR_RE.fullmatch(cell["type"])):
            raise Refusal("CDC_NETLIST_UNSUPPORTED_ASYNC_CONTROL",
                          f"{cname} ({cell['type']}): multiple SET/CLR controls")
        arst_pin = "ARST" if "ARST" in c else None
        arst_pol = None
        arst_value = None
        if cell["type"] in {"$aldff", "$aldffe"}:
            # Slang preserves async loading even when AD is a constant reset
            # value. Only that single-control shape has the existing reset
            # semantics; dynamic AD must not disappear from data/reset analysis.
            try:
                arst_pol = _int(params["ALOAD_POLARITY"])
            except (KeyError, TypeError, ValueError):
                arst_pol = None
            arst_value = _aload_binary_value(nl, c.get("AD", []), ambiguous_drivers)
            if (async_pins != {"ALOAD"} or len(c["ALOAD"]) != 1
                    or c["ALOAD"][0] not in ("0", "1")
                    and not isinstance(c["ALOAD"][0], int)
                    or arst_pol not in (0, 1)
                    or len(c.get("CLK", [])) != 1
                    or not c.get("Q") or len(c.get("D", [])) != len(c["Q"])
                    or len(c.get("AD", [])) != len(c["Q"])
                    or arst_value is None):
                raise Refusal("CDC_NETLIST_UNSUPPORTED_ASYNC_CONTROL",
                              f"{cname} ({cell['type']}): expected one ALOAD, "
                              "binary polarity and constant binary AD matching Q")
            arst_pin = "ALOAD"
        elif "ALOAD" in c or "AD" in c:
            raise Refusal("CDC_NETLIST_UNSUPPORTED_ASYNC_CONTROL",
                          f"{cname} ({cell['type']}): unexpected ALOAD/AD pins")
        elif arst_pin:
            arst_pol = _int(params.get("ARST_POLARITY", 1))
            if "ARST_VALUE" in params:
                value = params["ARST_VALUE"]
                text = format(value, f"0{len(c.get('Q', []))}b") \
                    if isinstance(value, int) else str(value)
                arst_value = list(reversed(text))
        if "CLK" not in c:
            continue
        flop = Flop(name=cname, type=cell["type"], clk=c["CLK"][0],
                    clk_pol=_int(params.get("CLK_POLARITY", 1)),
                    d=list(c.get("D", [])), q=list(c.get("Q", [])),
                    arst=(c.get(arst_pin) or [None])[0],
                    arst_pin=arst_pin, arst_pol=arst_pol,
                    arst_value=arst_value,
                    arst_source=cell.get("attributes", {}).get("src", "")
                    if arst_pin else "")
        flop.srst = (c.get("SRST") or [None])[0]
        if flop.srst is None:
            flop.srst = _outer_reset_mux(nl, flop.d)
            if flop.srst is not None:
                flop.srst_origin = "d_mux_candidate"
        flop.label = nl.bit_label(flop.q[0], port_labels).split("[")[0] \
            if flop.q else cname
        nl.flops.append(flop)
    return nl


# ──────────────────────────────── the rules ───────────────────────────────

def _finding(rule: str, severity: str, message: str, **evidence) -> dict:
    return {"rule": rule, "severity": severity, "message": message,
            "file": NETLIST_REL, "line": 0, "evidence": evidence}


class _LookupSnapshot:
    """Indexes valid only for one analysis of the model's current state."""

    def __init__(self, nl: Netlist):
        self.nl = nl
        self.port_labels = {}
        clock_labels = {}
        for name, (_direction, bits) in nl.ports.items():
            for bit in bits:
                self.port_labels[bit] = name
                clock_labels[bit] = (name if len(bits) == 1 else
                                     f"{name}:net#{bit}")
        self.port_bits = {
            b: n for n, (direction, bits) in nl.ports.items()
            if direction in ("input", "inout") for b in bits}
        self.q_of = {b: f for f in nl.flops for b in f.q}
        self.domains = {
            id(f): nl.domain(f, clock_labels) for f in nl.flops}
        self.sample_edges = {id(f): nl.sample_edge(f) for f in nl.flops}
        self.labels = {
            id(f): (nl.bit_label(f.q[0], self.port_labels).split("[")[0]
                    if f.q else f.name)
            for f in nl.flops}
        self._direct_sources: Dict[Tuple[int, int], Optional[object]] = {}
        self._data_cones: Optional[List[Tuple[Flop, int, Set[object]]]] = None
        self._consumer_groups: Optional[
            Dict[int, List[Tuple[int, Flop, int, Optional[object]]]]] = None
        self._direct_consumers: Optional[
            Dict[object, List[Tuple[Flop, int]]]] = None
        self._load_guards: Dict[Tuple[int, int], List[Tuple[object, int]]] = {}
        self._synchronised_origins: Dict[object, Optional[object]] = {}
        self._qualifier_origins: Dict[Tuple[object, int, str], Set[object]] = {}
        self._cone_inputs: Dict[str, Tuple[object, ...]] = {}
        self._cone_reach: Dict[frozenset, Dict[str, int]] = {}
        self._terminals = list(self.q_of) + [b for b in self.port_bits if b not in self.q_of]
        self._q_count = len(self.q_of)
        self._terminal_masks = {bit: 1 << index
                                for index, bit in enumerate(self._terminals)}

    def domain(self, flop: Flop) -> str:
        return self.domains[id(flop)]

    def label(self, flop: Flop) -> str:
        return self.labels[id(flop)]

    def bit_label(self, bit) -> str:
        return self.nl.bit_label(bit, self.port_labels)

    def _cone_mask(self, bits: Iterable, skip: Optional[Set[object]] = None) -> int:
        """Share complete cell frontiers without expanding terminal sets per D bit.

        Keep the existing whole-cell conservative graph and iterative SCC
        closure. Only its frontier representation changes to integer masks;
        reset cuts remain separate and adjacency remains analysis-local.
        """
        cut = frozenset(skip or ())
        cache = self._cone_reach.setdefault(cut, {})

        def node(bit):
            if self.nl.is_const(bit) or bit in cut:
                return None, 0
            if bit in self._terminal_masks:
                return None, self._terminal_masks[bit]
            driver = self.nl.drivers.get(bit)
            if driver:
                name = driver[0]
                if self.nl.cells[name]["type"] not in FLOP_TYPES | _MEMORY:
                    return name, 0
            return None, 0

        mask, roots = 0, set()
        for bit in bits:
            name, terminal = node(bit)
            mask |= terminal
            if name is not None:
                roots.add(name)
        graph, frontiers = {}, {}
        pending = list(roots)
        while pending:
            name = pending.pop()
            if name in cache or name in graph:
                continue
            if name not in self._cone_inputs:
                cell = self.nl.cells[name]
                directions = cell.get("port_directions", {})
                self._cone_inputs[name] = tuple(dict.fromkeys(
                    bit for pin, conn in cell["connections"].items()
                    if not (directions.get(pin) == "output" or
                            (not directions and pin in _OUTPUT_PORTS))
                    for bit in conn if not self.nl.is_const(bit)))
            children, frontier = set(), 0
            for bit in self._cone_inputs[name]:
                child, terminal = node(bit)
                frontier |= terminal
                if child is not None:
                    children.add(child)
            graph[name] = children
            frontiers[name] = frontier
            pending.extend(children)

        # Iterative Kosaraju avoids recursion limits on deep native logic.
        # Edges point towards inputs; reversed component order resolves inputs
        # first. Already-cached descendants form complete frontier boundaries.
        seen, order = set(), []
        reverse = {name: [] for name in graph}
        for name, children in graph.items():
            for child in children:
                if child in graph:
                    reverse[child].append(name)
        for start in graph:
            stack = [(start, False)]
            while stack:
                name, done = stack.pop()
                if done:
                    order.append(name)
                elif name not in seen:
                    seen.add(name)
                    stack.append((name, True))
                    stack.extend((child, False) for child in graph[name]
                                 if child in graph and child not in seen)
        seen, components = set(), []
        for start in reversed(order):
            if start in seen:
                continue
            component, stack = [], [start]
            seen.add(start)
            while stack:
                name = stack.pop()
                component.append(name)
                for parent in reverse[name]:
                    if parent not in seen:
                        seen.add(parent)
                        stack.append(parent)
            components.append(component)
        for component in reversed(components):
            members = set(component)
            frontier = 0
            for name in component:
                frontier |= frontiers[name]
                for child in graph[name] - members:
                    frontier |= cache[child]
            for name in component:
                cache[name] = frontier
        for name in roots:
            mask |= cache[name]
        return mask

    def cone(self, bits: Iterable, skip: Optional[Set[object]] = None
             ) -> Tuple[Set[object], Set[object]]:
        """Preserve the public Q/port sets over the shared masked frontier."""
        mask = self._cone_mask(bits, skip)
        found_q, found_p = set(), set()
        while mask:
            lowest = mask & -mask
            index = lowest.bit_length() - 1
            (found_q if index < self._q_count else found_p).add(self._terminals[index])
            mask ^= lowest
        return found_q, found_p

    def direct_source(self, flop: Flop, index: int) -> Optional[object]:
        key = (id(flop), index)
        if key not in self._direct_sources:
            self._direct_sources[key] = self.nl.direct_source(
                flop, index, ports=self.port_bits)
        return self._direct_sources[key]

    def data_cones(self) -> List[Tuple[Flop, int, Set[object]]]:
        if self._data_cones is None:
            self._data_cones = []
            for flop in self.nl.flops:
                skip = {flop.srst} if flop.srst is not None else None
                for index, bit in enumerate(flop.d):
                    q_bits, port_bits = self.cone([bit], skip=skip)
                    self._data_cones.append(
                        (flop, index, q_bits | port_bits))
        return self._data_cones

    def consumers(self, source_bit, exclude_domain=None) -> List[Tuple[Flop, int, bool]]:
        # Store each destination once, grouped by its shared source mask.
        # Expanding the full source x destination relation eagerly can exhaust
        # memory even after cone traversal is fast. Ordinals retain the exact
        # former flop/D-bit order when groups are expanded on demand.
        if self._consumer_groups is None:
            self._consumer_groups = {}
            ordinal = 0
            for flop in self.nl.flops:
                skip = {flop.srst} if flop.srst is not None else None
                for index, bit in enumerate(flop.d):
                    mask = self._cone_mask([bit], skip)
                    self._consumer_groups.setdefault(mask, []).append(
                        (ordinal, flop, index, self.direct_source(flop, index)))
                    ordinal += 1
        source = self._terminal_masks.get(source_bit, 0)
        rows = [row for mask, group in self._consumer_groups.items()
                if mask & source for row in group
                if exclude_domain is None or self.domain(row[1]) != exclude_domain]
        rows.sort(key=lambda row: row[0])
        return [(flop, index, direct == source_bit)
                for _ordinal, flop, index, direct in rows]

    def sync_stage2(self, stage1: Flop, index: int, domain: str) -> bool:
        return bool(self.sync_stage2_flops(stage1, index, domain))

    def sync_stage2_flops(self, stage1: Flop, index: int, domain: str) -> List[Tuple[Flop, int]]:
        """The (flop, D index) lanes of `domain` that sample stage1.Q[index] directly."""
        if self._direct_consumers is None:
            self._direct_consumers = {}
            for flop in self.nl.flops:
                for d_index in range(len(flop.d)):
                    source = self.direct_source(flop, d_index)
                    if source is not None:
                        self._direct_consumers.setdefault(source, []).append(
                            (flop, d_index))
        bit = stage1.q[index]
        return [
            (flop, d_index) for flop, d_index in self._direct_consumers.get(bit, ())
            if self.domain(flop) == domain
            # A two-flop synchroniser needs two samples on the same edge.
            # Compare at the root clock net: an inverted clock also changes
            # the sampling edge, even if both flop cells say positive edge.
            and self.sample_edges[id(flop)] == self.sample_edges[id(stage1)]
            and not (flop is stage1
                     and (d_index == index or flop.q[d_index] == bit))]

    def load_guards(self, flop: Flop, index: int) -> List[Tuple[object, int]]:
        """Necessary load conditions from native EN pins or Q-feedback muxes."""
        key = id(flop), index
        if key in self._load_guards:
            return self._load_guards[key]
        cell = self.nl.cells.get(flop.name, {})
        enable = cell.get("connections", {}).get("EN", [])
        guards = [(enable[0], _int(cell.get("parameters", {}).get("EN_POLARITY", 1)))] \
            if len(enable) == 1 else []
        bit, own, visited = flop.d[index], flop.q[index], set()
        while bit in self.nl.drivers and bit not in visited:
            visited.add(bit)
            name, pin = self.nl.drivers[bit]
            cell = self.nl.cells[name]
            c = cell["connections"]
            if cell["type"] in {"$buf", "$pos", "$_BUF_"}:
                bit = c["A"][c[pin].index(bit)]
                continue
            if cell["type"] not in {"$mux", "$_MUX_"}:
                break
            pos = c["Y"].index(bit)
            arms = c["A"][pos], c["B"][pos]
            data = [arm for arm in arms if arm != own and not self.nl.is_const(arm)]
            if len(data) != 1:
                break
            if own in arms:
                guards.append((c["S"][0], int(arms[1] == data[0])))
            bit = data[0]
        self._load_guards[key] = guards
        return guards

    def synchronised_origin(self, bit):
        """The source Q behind at least two same-edge destination samples."""
        if bit in self._synchronised_origins:
            return self._synchronised_origins[bit]
        original, visited, stages = bit, set(), 0
        first = self.q_of.get(bit)
        domain = self.domain(first) if first else None
        edge = self.sample_edges[id(first)] if first else None
        while bit in self.q_of and bit not in visited:
            visited.add(bit)
            flop = self.q_of[bit]
            if self.domain(flop) != domain:
                break
            if self.sample_edges[id(flop)] != edge:
                bit = None
                break
            stages += 1
            bit = self.direct_source(flop, flop.q.index(bit))
        source = self.q_of.get(bit)
        origin = bit if (stages >= 2 and source is not None and len(source.q) == 1
                         and self.domain(source) != domain) else None
        self._synchronised_origins[original] = origin
        return origin

    def qualifier_origins(self, bit, active: int, domain: str) -> Set[object]:
        """Synchronised controls necessary for the scalar enable's active value."""
        root = bit, active, domain
        stack, pending = [(root, False)], set()
        while stack:
            key, ready = stack.pop()
            if key in self._qualifier_origins:
                continue
            current, level, recv = key
            flop = self.q_of.get(current)
            origin = self.synchronised_origin(current) if flop and self.domain(flop) == recv else None
            if origin is not None:
                self._qualifier_origins[key] = {origin}
                continue
            driver = self.nl.drivers.get(current)
            cell = self.nl.cells[driver[0]] if driver else {}
            c, kind = cell.get("connections", {}), cell.get("type")
            operands, union = [], False
            if kind in {"$not", "$logic_not", "$_NOT_"} and len(c.get("A", [])) == 1:
                operands = [(c["A"][0], 1 - level, recv)]
            elif kind in {"$and", "$logic_and", "$_AND_", "$or", "$logic_or", "$_OR_"} \
                    and len(c.get("A", [])) == len(c.get("B", [])) == 1:
                operands = [(c[pin][0], level, recv) for pin in ("A", "B")]
                union = level == int(kind in {"$and", "$logic_and", "$_AND_"})
            elif kind in {"$xor", "$_XOR_", "$xnor", "$_XNOR_", "$ne", "$eq"} \
                    and len(c.get("A", [])) == len(c.get("B", [])) == 1:
                operands = [(c[pin][0], value, recv) for pin in ("A", "B") for value in (0, 1)]
            if not operands or key in pending and not ready:
                self._qualifier_origins[key] = set()
                continue
            if not ready:
                pending.add(key)
                stack.append((key, True))
                stack.extend((item, False) for item in operands)
                continue
            values = [self._qualifier_origins.get(item, set()) for item in operands]
            self._qualifier_origins[key] = set.union(*values) if union else set.intersection(*values)
            pending.discard(key)
        return self._qualifier_origins[root]

    def qualified_capture(self, source: Flop, source_index: int, destination: Flop, index: int):
        recv = self.domain(destination)
        for guard, active in self.load_guards(destination, index):
            for origin in sorted(self.qualifier_origins(guard, active, recv)):
                control = self.q_of[origin]
                same_domain = self.domain(control) == self.domain(source)
                held_level = next((1 - level for bit, level in self.load_guards(source, source_index)
                                   if bit == control.clk and level != control.clk_pol), None)
                if not same_domain and held_level is None:
                    continue
                return {"qualifier_source_cell": control.name,
                        "qualifier_source_domain": self.domain(control),
                        "load_enable_bit": guard, "load_enable_active": active,
                        "stable_data_condition": (
                            f"{self.label(source)} must remain stable from completion launch through destination capture"),
                        **({"source_hold_bit": control.clk, "source_hold_level": held_level}
                           if held_level is not None else {})}
        return None


def _sync_stage2(nl: Netlist, stage1: Flop, index: int, domain: str,
                 lookup: Optional[_LookupSnapshot] = None) -> bool:
    """Is stage1.Q[index] sampled by a distinct bit lane of `domain`?"""
    return (lookup or _LookupSnapshot(nl)).sync_stage2(
        stage1, index, domain)


def _data_cones(nl: Netlist, lookup: Optional[_LookupSnapshot] = None
                ) -> List[Tuple[Flop, int, Set[object]]]:
    """Every flop D bit's cone, computed once per analysis.

    The sync-reset select is excluded: a reset reaching a flop is a reset
    question (the RDC rule), not a data crossing.
    """
    return (lookup or _LookupSnapshot(nl)).data_cones()


def _consumers(nl: Netlist, source_bit,
               lookup: Optional[_LookupSnapshot] = None, exclude_domain=None
               ) -> List[Tuple[Flop, int, bool]]:
    """(flop, D index, direct?) for every flop whose data cone reads the bit."""
    return (lookup or _LookupSnapshot(nl)).consumers(source_bit, exclude_domain)


def clock_domains(nl: Netlist, lookup: Optional[_LookupSnapshot] = None
                  ) -> List[str]:
    current = lookup or _LookupSnapshot(nl)
    return sorted({current.domain(f) for f in nl.flops})


def _chain_bits(lookup: _LookupSnapshot, flop: Flop, index: int, domain: str) -> Set[object]:
    """Q bits of a synchroniser chain: stage 1 and every same-edge direct copy after it."""
    bits, pending = set(), [(flop, index)]
    while pending:
        current, lane = pending.pop()
        bit = current.q[lane]
        if bit in bits:
            continue
        bits.add(bit)
        pending.extend(lookup.sync_stage2_flops(current, lane, domain))
    return bits


def _register(lookup: _LookupSnapshot, flop: Flop) -> str:
    """The register a flop bit belongs to: its Q net name without a trailing bit index."""
    return re.sub(r"\[\d+\]$", "", lookup.bit_label(flop.q[0])) if flop.q else flop.name


def reg_crossing_findings(nl: Netlist,
                          lookup: Optional[_LookupSnapshot] = None, *,
                          metadata: Optional[dict] = None, calibrate: bool = True,
                          register_names: bool = True) -> List[dict]:
    """Register crossings between clock domains (clock_domain_reg_crossing).

    Per source register and destination domain: an unsynchronised capture is
    CDC_REG_NO_SYNC with its reason (no second flop; logic before the first
    synchroniser flop; captured through logic). Further structural rules:
    CDC_DIVERGENT_SYNC (one source bit synchronised by more than one chain in
    the same domain) and CDC_RECONVERGENCE (one destination flop reads the
    synchronised outputs of more than one source register of another domain).
    A multi-bit register crossing through per-bit synchronisers is a proof
    obligation (CDC_MULTIBIT_PROOF_REQUIRED, severity PROOF): only the formal
    step's proof that at most one bit changes per source clock edge clears it.
    Both register-level rules need register identity. A gate-level netlist does
    not keep it (synthesis renames nets), so with ``register_names=False`` a
    reconvergence is reported OBSERVED and the RTL step judges it.
    """
    lookup = lookup or _LookupSnapshot(nl)
    domains = clock_domains(nl, lookup)
    if len(domains) < 2 and metadata is None:
        return []
    population = [] if metadata is not None else None
    source_bits_examined = 0
    findings: List[dict] = []
    per_pair: Dict[Tuple[str, str], List[Tuple[Flop, bool, bool, Set[str]]]] = {}
    synchronisers: List[dict] = []
    stage1_of: Dict[Tuple[object, str], Set[Tuple[str, int]]] = {}
    chains: Dict[Tuple[str, str, str], Set[object]] = {}
    for src in nl.flops:
        send = lookup.domain(src)
        synced_all: Dict[str, bool] = {}
        qualified_all: Dict[str, bool] = {}
        reasons: Dict[str, Set[str]] = {}
        for idx, bit in enumerate(src.q):
            source_bits_examined += 1
            for f, i, direct in _consumers(nl, bit, lookup, exclude_domain=send):
                recv = lookup.domain(f)
                if recv == send:
                    continue
                qualification = lookup.qualified_capture(src, idx, f, i)
                stage2 = lookup.sync_stage2_flops(f, i, recv)
                synced = direct and bool(stage2)
                ok = bool(qualification) or synced
                if not ok:
                    reasons.setdefault(recv, set()).add(
                        "no second synchroniser flop" if direct else
                        "combinational logic before the first synchroniser flop" if stage2 else
                        "captured through logic by a flop that is not a synchroniser")
                elif synced and not qualification:
                    stage1_of.setdefault((bit, recv), set()).add((f.name, i))
                    chains.setdefault((_register(lookup, src), send, recv), set()).update(
                        _chain_bits(lookup, f, i, recv))
                    synchronisers.append({
                        "source_cell": src.name, "source_q_index": idx, "source_label": lookup.label(src),
                        "source_width": len(src.q), "from_domain": send, "to_domain": recv,
                        "stage1_cell": f.name, "stage1_d_index": i,
                        "stage1_label": lookup.label(f),
                        "stage2_cells": sorted({g.name for g, _lane in stage2}),
                        "stage2_labels": sorted({lookup.label(g) for g, _lane in stage2})})
                if population is not None:
                    population.append({
                        "source_cell": src.name, "source_q_index": idx, "source_q_bit": bit,
                        "destination_cell": f.name, "destination_d_index": i,
                        "destination_d_bit": f.d[i], "from_domain": send, "to_domain": recv,
                        "direct": direct, "synchronised": ok,
                        **({"qualification": qualification} if qualification else {})})
                synced_all[recv] = synced_all.get(recv, True) and ok
                qualified_all[recv] = qualified_all.get(recv, True) and bool(qualification)
        for recv, ok in synced_all.items():
            per_pair.setdefault((send, recv), []).append(
                (src, ok, qualified_all[recv], reasons.get(recv, set())))
    groups: Dict[Tuple[str, str, str], List[Tuple[Flop, bool]]] = {}
    for (send, recv), rows in sorted(per_pair.items()):
        control = any(ok for _f, ok, _qualified, _reasons in rows)
        for src, ok, qualified, why in rows:
            width = len(src.q)
            label = lookup.label(src)
            ev = {"register": label, "width": width, "from_domain": send,
                  "to_domain": recv, "synchronised": ok,
                  "control_path_synchronised": control, "cell": src.name}
            if ok:
                if not qualified:
                    groups.setdefault((_register(lookup, src), send, recv), []).append((src, qualified))
                continue
            findings.append(_finding(
                "CDC_REG_NO_SYNC", "ERROR",
                (f"'{label}' (clock '{send}') is read by clock '{recv}' "
                 f"with no 2-flop synchroniser: " + "; ".join(sorted(why))),
                **ev, reasons=sorted(why)))
    obligations = []
    for (label, send, recv), members in sorted(groups.items()):
        width = sum(len(src.q) for src, _q in members)
        if width < 2:
            continue
        cells = sorted({src.name for src, _q in members})
        obligations.append({"register": label, "width": width, "from_domain": send,
                            "to_domain": recv, "cells": cells})
        findings.append(_finding(
            "CDC_MULTIBIT_PROOF_REQUIRED", "PROOF",
            f"{width}-bit '{label}' crosses '{send}'->'{recv}' through per-bit synchronisers; "
            "it is cleared only by a proof that at most one bit changes per source clock edge",
            register=label, width=width, from_domain=send, to_domain=recv, cells=cells))
    for (bit, recv), stages in sorted(stage1_of.items(), key=lambda item: (str(item[0][0]), item[0][1])):
        if len(stages) > 1:
            source = lookup.q_of[bit]
            findings.append(_finding(
                "CDC_DIVERGENT_SYNC", "ERROR",
                f"'{lookup.bit_label(bit)}' (clock '{lookup.domain(source)}') is synchronised into "
                f"clock '{recv}' by {len(stages)} separate synchronisers, which can resolve differently",
                register=lookup.label(source), cell=source.name, from_domain=lookup.domain(source),
                to_domain=recv, stage1_cells=sorted(name for name, _lane in stages)))
    owner = {b: key for key, bits in chains.items() for b in bits}
    chain_bits = set(owner)
    reported: Set[Tuple[str, str]] = set()
    for flop, _index, cone in lookup.data_cones():
        recv = lookup.domain(flop)
        if any(q in chain_bits for q in flop.q):
            continue
        sources = sorted({owner[b][0] for b in cone & chain_bits if owner[b][2] == recv})
        key = (lookup.label(flop), recv)
        if len(sources) > 1 and key not in reported:
            reported.add(key)
            findings.append(_finding(
                "CDC_RECONVERGENCE", "ERROR" if register_names else "OBSERVED",
                f"'{key[0]}' (clock '{recv}') combines separately synchronised signals "
                + ", ".join(f"'{name}'" for name in sources),
                register=key[0], cell=flop.name, to_domain=recv, sources=sources))
    if metadata is not None:
        metadata.update({"scope": "decoded_register_Q_to_D_cones",
                         "traversal_complete": not nl.ambiguous_drivers,
                         "ambiguous_driver_bits": sorted(nl.ambiguous_drivers),
                         "clock_domains": domains,
                         "decoded_flops": len(nl.flops),
                         "source_q_bits_examined": source_bits_examined,
                         "destination_d_bits": sum(len(f.d) for f in nl.flops),
                         "synchronisers": synchronisers,
                         "proof_obligations": obligations,
                         "crossings": population})
    return findings


def async_input_findings(nl: Netlist, is_candidate,
                         lookup: Optional[_LookupSnapshot] = None, *, calibrate: bool = True,
                         require_private_stage: bool = False, metadata: Optional[dict] = None,
                         unclassified: Iterable[str] = ()) -> List[dict]:
    """A top-level async input port sampled without a 2-flop synchroniser.

    `is_candidate(name)` is the regex gate's own port-name classifier; the
    candidate set is drawn from the netlist's PORTS only, so an internal net is
    never an async input whatever it is called (#2063).
    """
    lookup = lookup or _LookupSnapshot(nl)
    clock_or_reset = {nl.root(f.clk) for f in nl.flops} | \
        {nl.root(f.arst) for f in nl.flops if f.arst is not None}
    findings: List[dict] = []
    for name, (direction, bits) in sorted(nl.ports.items()):
        if direction not in ("input", "inout"):
            continue
        candidate = is_candidate(name)
        report_unclassified = metadata is not None and name in unclassified
        if not (candidate or report_unclassified):
            continue
        for bit in bits:
            if bit in clock_or_reset:
                continue
            captures = _consumers(nl, bit, lookup)
            if report_unclassified and captures:
                metadata.setdefault("sampled_unclassified", set()).add(name)
                report_unclassified = False
            if not candidate:
                if not report_unclassified:
                    break
                continue
            for f, i, direct in captures:
                stages = lookup.sync_stage2_flops(f, i, lookup.domain(f)) if direct else []
                if stages and (not require_private_stage or
                               (len(stages) == 1 and _only_feeds_d_of(nl, f.q[i], stages[0][0]))):
                    continue
                if not direct:
                    reason = "through logic"
                elif not stages:
                    reason = "with no second synchroniser stage"
                else:
                    reason = "whose output feeds more than its second synchroniser stage"
                label = lookup.label(f)
                findings.append(_finding(
                    "ASYNC_INPUT_NO_SYNC", "ERROR",
                    f"async input port '{name}' reaches flop '{label}' {reason}",
                    port=name, flop=label, direct=direct))
                if metadata is not None:
                    metadata.setdefault("port_bits", set()).add((name, bit))
                break
    return findings


def netlist_instance(cell_name: str) -> str:
    """The implemented-netlist instance that owns a flattened Liberty flop.

    The implemented row reads each Liberty cell's function and flattens it, so
    the flop of instance ``_2138_`` is ``$flatten\\_2138_.$auto$...create_ff$N``.
    Other names are returned unchanged.
    """
    if not cell_name.startswith("$flatten"):
        return cell_name
    owner = cell_name[len("$flatten"):].lstrip("\\")
    cut = owner.rfind(".$")
    return owner[:cut] if cut > 0 else owner


def _raw_sinks(nl: Netlist, bit, limit: int = 64) -> Optional[List[Tuple[str, str]]]:
    """Readers reached through buffers, or None when traversal is incomplete.

    An output port reading the bit is reported as ("<port>", name).
    """
    sinks: List[Tuple[str, str]] = []
    frontier, seen = [bit], {bit}
    while frontier and limit:
        limit -= 1
        current = frontier.pop()
        for name, (direction, bits) in nl.ports.items():
            if direction in ("output", "inout") and current in bits:
                sinks.append(("<port>", name))
        for cell_name, cell in nl.cells.items():
            directions = cell.get("port_directions", {})
            for pin, bits in cell.get("connections", {}).items():
                if current not in bits or directions.get(pin, "output" if pin in _OUTPUT_PORTS else "input") != "input":
                    continue
                if cell["type"] in ("$buf", "$pos", "$_BUF_"):
                    for out in cell["connections"].get("Y", []):
                        if out not in seen:
                            seen.add(out)
                            frontier.append(out)
                else:
                    sinks.append((cell_name, pin))
    return None if frontier else sinks


def _only_feeds_d_of(nl: Netlist, bit, flop: Flop) -> bool:
    """`bit` has exactly one raw sink: `flop`'s D, directly or through the data
    arm of a mux whose output in turn feeds only that D."""
    sinks = _raw_sinks(nl, bit)
    if sinks is None or len(sinks) != 1:
        return False
    cell_name, pin = sinks[0]
    if cell_name == flop.name:
        return pin == "D"
    cell = nl.cells.get(cell_name, {})
    if cell.get("type") in ("$mux", "$_MUX_") and pin in ("A", "B") and len(cell["connections"].get("Y", [])) == 1:
        return _only_feeds_d_of(nl, cell["connections"]["Y"][0], flop)
    return False


def declared_async_input_synchronisers(nl: Netlist, declared: Dict[str, list],
                                       lookup: Optional[_LookupSnapshot] = None,
                                       rejected: Optional[List[dict]] = None, *,
                                       pin_scope=None) -> List[dict]:
    """Two-flop synchronisers on input ports the design declares asynchronous.

    `declared` maps a top-level port name to the sources of its structured
    declaration (L9 ``timing_class: asynchronous``); a name never qualifies a
    port. A record is a first-stage flop whose D samples the port bit with no
    logic between (``direct_source``: buffers, and a mux arm that is a constant
    or the flop's own Q) and whose Q has exactly one raw sink in the netlist
    (following $buf/$pos only): the D of one second-stage flop of the same
    clock domain and edge, directly or through that flop's own hold/reset mux
    data arm. Any other sink (logic, a reset select, a gated clock, a memory
    or black-box pin, an output port) rejects the candidate. A port bit captured by more
    than one first stage in a domain (divergent synchronisation) yields no
    record. Candidates that fail are appended to `rejected` with the reason.
    """
    lookup = lookup or _LookupSnapshot(nl)
    clock_or_reset = {nl.root(f.clk) for f in nl.flops} | \
        {nl.root(f.arst) for f in nl.flops if f.arst is not None}
    outputs = [b for _n, (d, bits) in nl.ports.items() if d in ("output", "inout") for b in bits]
    output_q = lookup.cone(outputs)[0] if outputs else set()
    rejected = rejected if rejected is not None else []
    records: List[dict] = []
    for name, (direction, bits) in sorted(nl.ports.items()):
        if direction not in ("input", "inout") or not declared.get(name):
            continue
        for port_index, bit in enumerate(bits):
            if bit in clock_or_reset:
                continue
            by_domain: Dict[str, List[Tuple[Flop, int]]] = {}
            for flop, index, direct in _consumers(nl, bit, lookup):
                if direct:
                    by_domain.setdefault(lookup.domain(flop), []).append((flop, index))
            for domain, captures in sorted(by_domain.items()):
                where = {"port": name, "port_bit_index": port_index, "to_domain": domain,
                         "stage1_labels": [lookup.label(f) for f, _i in captures]}
                if len(captures) != 1:
                    rejected.append({**where, "reason": "the port bit is captured by more than one flop in the domain"})
                    continue
                flop, index = captures[0]
                q_bit = flop.q[index]
                stage2 = lookup.sync_stage2_flops(flop, index, domain)
                readers = _consumers(nl, q_bit, lookup)
                reason = ("no second-stage flop" if not stage2 else
                          "the first stage has a sink other than one second-stage D" if (
                              len(stage2) != 1 or not _only_feeds_d_of(nl, q_bit, stage2[0][0])) else
                          "the first stage feeds more than one flop or logic" if (
                              len(stage2) != 1 or len(readers) != 1 or not readers[0][2]
                              or readers[0][0] is not stage2[0][0]) else
                          "the first stage drives a clock or reset" if q_bit in {
                              nl.root(f.clk) for f in nl.flops} | {
                              nl.root(f.arst) for f in nl.flops if f.arst is not None} else
                          "the first stage reaches an output port" if q_bit in output_q else None)
                if reason:
                    rejected.append({**where, "stage1_cell": flop.name, "reason": reason})
                    continue
                scope = pin_scope(flop, index) if pin_scope is not None else {}
                if scope is None:
                    continue
                second = stage2[0][0]
                records.append({
                    **scope, "port": name, "port_bit_index": port_index, "to_domain": domain,
                    "stage1_cell": flop.name, "stage1_instance": netlist_instance(flop.name),
                    "stage1_d_index": index, "stage1_label": lookup.label(flop),
                    "stage2_cells": [second.name], "stage2_instances": [netlist_instance(second.name)],
                    "stage2_labels": [lookup.label(second)],
                    "declaration_sources": declared[name]})
    return records


def reset_role_candidates(nl: Netlist) -> List[dict]:
    """Intrinsic pre-adoption census; reviewed roles never erase requests."""
    return [{"state": f.name, "label": f.label, "q": f.q,
             "selector": f.srst,
             "source": nl.cells.get(f.name, {}).get("attributes", {}).get("src", "")}
            for f in sorted(nl.flops, key=lambda f: f.name)
            if f.srst is not None and not nl.is_const(f.srst)
            and f.srst_origin == "d_mux_candidate"]


def reset_dependency_findings(
        nl: Netlist, lookup: Optional[_LookupSnapshot] = None, *,
        metadata: Optional[dict] = None, reset_roles: Optional[dict] = None,
        calibrate: bool = True, require_reset_roles: bool = True) -> List[dict]:
    """Complete reset-cycle detection; one ERROR witness per cyclic SCC.

    Reset roles and graph edges retain their existing meaning. Iterative
    Kosaraju visits the entire graph without a depth cap or simple-path
    enumeration. Sorting fixes traversal/witness order; the two SCC passes
    examine each node/edge exactly twice. Witness walks examine at most one
    further graph's worth of edges, with no recursion limit.
    """
    lookup = lookup or _LookupSnapshot(nl)
    reset_roles = reset_roles or {}
    unresolved = [r for r in (reset_role_candidates(nl) if require_reset_roles else [])
                  if reset_roles.get(r["state"]) not in ("synchronous_reset", "functional_update")]
    resets: Dict[object, List[Flop]] = {}
    for f in nl.flops:
        srst = f.srst if (f.srst_origin == "native_pin"
                         or reset_roles.get(f.name) == "synchronous_reset") else None
        for r in (f.arst, srst):
            if r is not None and not nl.is_const(r):
                resets.setdefault(nl.root(r), []).append(f)
    reset_of: Dict[str, Set[object]] = {}
    for r, flops in resets.items():
        for f in flops:
            reset_of.setdefault(f.name, set()).add(r)
    edges: Dict[object, Set[object]] = {r: set() for r in resets}
    q_of = lookup.q_of
    for r in resets:
        qbits, _ports = lookup.cone([r])
        for qb in qbits:
            for r2 in reset_of.get(q_of[qb].name, ()):
                edges.setdefault(r2, set()).add(r)
    nodes = sorted(edges, key=str)
    graph = {node: tuple(sorted(edges[node], key=str)) for node in nodes}
    reverse: Dict[object, List[object]] = {node: [] for node in nodes}
    for node in nodes:
        for child in graph[node]:
            reverse[child].append(node)
    seen, order = set(), []
    node_visits = edge_visits = 0
    for start in nodes:
        if start in seen:
            continue
        seen.add(start)
        node_visits += 1
        stack = [(start, iter(graph[start]))]
        while stack:
            node, children = stack[-1]
            try:
                child = next(children)
            except StopIteration:
                stack.pop()
                order.append(node)
                continue
            edge_visits += 1
            if child not in seen:
                seen.add(child)
                node_visits += 1
                stack.append((child, iter(graph[child])))
    seen, components = set(), []
    for start in reversed(order):
        if start in seen:
            continue
        component, pending = [], [start]
        seen.add(start)
        while pending:
            node = pending.pop()
            node_visits += 1
            component.append(node)
            for parent in reverse[node]:
                edge_visits += 1
                if parent not in seen:
                    seen.add(parent)
                    pending.append(parent)
        components.append(sorted(component, key=str))
    components.sort(key=lambda component: str(component[0]))

    findings: List[dict] = []
    witness_edge_visits = cyclic_nodes = 0
    for component in components:
        if len(component) == 1 and component[0] not in edges[component[0]]:
            continue
        cyclic_nodes += len(component)
        members = set(component)
        # Every vertex of a cyclic SCC has an internal successor. Following
        # the first sorted successor must repeat a vertex, yielding a real
        # closed cycle (not merely the SCC's ordered membership).
        positions, path = {}, []
        node = component[0]
        while node not in positions:
            positions[node] = len(path)
            path.append(node)
            for child in graph[node]:
                witness_edge_visits += 1
                if child in members:
                    node = child
                    break
        cycle = path[positions[node]:]
        first = min(range(len(cycle)), key=lambda i: str(cycle[i]))
        cycle = cycle[first:] + cycle[:first]
        labels = [lookup.bit_label(bit) for bit in cycle]
        findings.append(_finding(
            "CIRCULAR_RESET_DEPENDENCY", "ERROR",
            "reset net(s) " + " -> ".join(labels + [labels[0]])
            + " feed back through flops they reset",
            cycle=labels, cycle_bits=cycle))
    if metadata is not None:
        metadata.update({
            "reporting_policy": "one_witness_per_cyclic_scc",
            "cycle_detection_complete": not unresolved,
            "confirmed_reset_cycle_detection_complete": True,
            "all_cycles_enumerated": False,
            "reset_nodes": len(nodes),
            "reset_edges": sum(map(len, graph.values())),
            "scc_count": len(components),
            "cyclic_scc_count": len(findings),
            "acyclic_scc_count": len(components) - len(findings),
            "cyclic_scc_nodes": cyclic_nodes,
            "largest_scc_nodes": max(map(len, components), default=0),
            "witness_count": len(findings),
            "scc_nodes_visited": node_visits,
            "scc_edges_examined": edge_visits,
            "witness_edges_examined": witness_edge_visits,
            "intrinsic_role_candidates": len(reset_role_candidates(nl)),
            "unresolved_role_candidates": len(unresolved),
        })
    findings.extend(_finding(
        "RESET_ROLE_UNRESOLVED", "ERROR",
        f"state {row['label']!r} ({row['state']}) has a constant-arm D-mux "
        "whose reset/functional role is unresolved; current expert intent is required",
        candidate=row) for row in unresolved)
    return findings


def judge(nl: Netlist, rule: str, is_candidate=None, *,
          metadata: Optional[dict] = None, reset_roles: Optional[dict] = None,
          calibrate: bool = True, require_reset_roles: bool = True,
          register_names: bool = True, require_private_stage: bool = False,
          unclassified: Iterable[str] = ()) -> List[dict]:
    """Apply the selected structural rule to the native netlist."""
    lookup = _LookupSnapshot(nl)
    if rule == "reg_crossing":
        return reg_crossing_findings(nl, lookup, metadata=metadata, calibrate=calibrate,
                                     register_names=register_names)
    if rule == "async_input":
        return async_input_findings(
            nl, is_candidate or (lambda _n: False), lookup, calibrate=calibrate,
            require_private_stage=require_private_stage, metadata=metadata, unclassified=unclassified)
    if rule == "reset_dependency":
        return reset_dependency_findings(nl, lookup, metadata=metadata, reset_roles=reset_roles,
                                        calibrate=calibrate, require_reset_roles=require_reset_roles)
    raise ValueError(rule)


# ───────────────────────────── the dual arm ───────────────────────────────

def disagreement(regex_findings: List[dict], netlist_findings: List[dict],
                 regex_scanned: int) -> Dict[str, object]:
    """Name what one front end reports that the other does not.

    Findings are compared by (rule, blocking?) counts and by verdict; the
    two front ends name signals differently (source text vs netlist nets),
    so a per-signal comparison would report spelling, not disagreement.
    """
    def _block(rows):
        return sorted({r["rule"] for r in rows if r.get("severity") == "ERROR"})
    rv = "FAIL" if _block(regex_findings) else ("PASS" if regex_scanned else "NOT_MEASURED")
    nv = "FAIL" if _block(netlist_findings) else "PASS"
    return {"regex_verdict": rv, "netlist_verdict": nv,
            "regex_blocking_rules": _block(regex_findings),
            "netlist_blocking_rules": _block(netlist_findings),
            "agree": rv == nv and _block(regex_findings) == _block(netlist_findings)}


def netlist_for_gate(project: Path, explicit: Optional[str]) -> Optional[Path]:
    path = Path(explicit) if explicit else Path(project) / NETLIST_REL
    return path if path.is_file() else None


def resolve_mode(project: Path, front_end: Optional[str],
                 netlist_arg: Optional[str]) -> str:
    """`--front-end` wins; an explicit `--netlist` opts in; else the switch."""
    if front_end and front_end != "auto":
        return {"regex": "direct", "netlist": "librelane"}.get(front_end, front_end)
    if netlist_arg:
        return "librelane"
    return gate_mode(project)


def apply_front_end(project: Path, mode: str, netlist_arg: Optional[str],
                    rule: str, regex_findings: List[dict], regex_scanned: int,
                    is_candidate=None) -> Tuple[List[dict], Dict[str, object]]:
    """The findings a step-3 gate reports under `mode`, and what it read.

    direct    -> the regex findings, untouched.
    librelane -> the netlist findings only; no netlist is a blocking refusal.
    dual      -> the union, plus the named disagreement.
    """
    if mode == "direct":
        return regex_findings, {"front_end": "regex"}
    path = netlist_for_gate(project, netlist_arg)
    if path is None and not netlist_arg and not regex_scanned:
        # ORGANIC #887, HARVESTED onto the netlist front end (R-0929-TOOL-DEFAULT
        # amendment): a project with no RTL has nothing to elaborate, so there
        # is no netlist to expect. That is INPUT MISSING -- the gate examines
        # zero sources and discloses it (the shared vacuous rc) -- never a
        # plain PASS and never a netlist FAIL. RTL present without its netlist
        # still refuses below.
        return ([], {"front_end": "netlist" if mode == "librelane" else "dual",
                     "netlist": NETLIST_REL, "netlist_read": False,
                     "netlist_absent_reason": "no RTL source to elaborate"})
    if path is None:
        return ([_finding("NETLIST_MISSING", "ERROR",
                          f"step-3 mode '{mode}' needs the Yosys JSON netlist "
                          f"{netlist_arg or NETLIST_REL}; the regex front end is "
                          f"not substituted for it")],
                {"front_end": "netlist" if mode == "librelane" else "dual",
                 "netlist": str(netlist_arg or NETLIST_REL), "netlist_read": False})
    try:
        nl = load(path)
        config = _load_clock_gates(project, nl)
        _load_combinational_clock_gates(project, nl, config)
        analysis: dict = {}
        roles = None
        if rule == "reset_dependency" and reset_role_candidates(nl):
            import ai_signed_judgement as expert
            roles, why = expert.reset_roles(project, nl, path)
            analysis["role_authority"] = why
            analysis["reset_role_request"] = expert.reset_role_request(project, nl, path)
        rows = judge(nl, rule, is_candidate, metadata=analysis, reset_roles=roles)
    except Refusal as exc:
        code = getattr(exc, "code", "NETLIST_RULE_UNCALIBRATED")
        return ([_finding(code, "ERROR", str(exc))],
                {"front_end": mode, "netlist": str(path), "netlist_read": False})
    extra: Dict[str, object] = {
        "netlist": str(path), "netlist_read": True,
        "netlist_top": nl.top, "netlist_flops": len(nl.flops),
        "netlist_clock_domains": clock_domains(nl)}
    if rule == "reset_dependency":
        extra["reset_dependency_analysis"] = analysis
    if rule == "reg_crossing":
        population = {"status": "NOT_MEASURED", "reason": "CDC_POPULATION_TRAVERSAL_INCOMPLETE"}
        if nl.ambiguous_drivers:
            population.update(reason="CDC_POPULATION_AMBIGUOUS_DRIVERS",
                              traversal_complete=False,
                              ambiguous_driver_bits=sorted(nl.ambiguous_drivers))
        elif nl.flops and analysis.get("traversal_complete") is True:
            population = {"status": "MEASURED", **analysis, "netlist": {"path": str(path)}}
        extra["reg_crossing_population"] = population
    if mode == "librelane":
        extra["front_end"] = "netlist"
        return rows, extra
    extra["front_end"] = "dual"
    extra["front_end_comparison"] = disagreement(regex_findings, rows, regex_scanned)
    return regex_findings + rows, extra
