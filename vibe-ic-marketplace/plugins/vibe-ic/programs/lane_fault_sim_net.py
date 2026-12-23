#!/usr/bin/env python3
"""Network side of the lane fault simulator (lane_fault_sim.py): read the netlist part of the
compiled Icarus `.vvp` file and write the flat network the C engine (lane_fault_sim.c) runs.

Only structural statements are read; thread code is not interpreted (the bench is read from
its Verilog text by lane_fault_sim.py). What vvp does at compile time that decides event
order is reproduced:

* fan-out order (vvp/compile.cc resolv_submit + compile_cleanup, vvp/vvp_net.cc link): an
  input whose label is already defined links at once, otherwise it waits on a LIFO list that
  compile_cleanup drains head first; every link is prepended to the source's fan-out list, so
  the list runs newest link first;
* the initialisation list (schedule_init_*) and the time-0 active list (schedule_set_vector
  for C4<> inputs, schedule_vthread for plain .thread) in the order the statements appear;
* a `.net` names the vvp_net_t of its source and gives it a filter (the first one wins).

Three-state pads: a BUFIF1 or RNMOS, its fixed delay and the `tri` resolver of up to four drivers
carry strengths (vvp_scalar_t), and so does a BUFT whose input does. A vector port whose bits are such
pads is one `tran` island: a wide port nothing else drives and one `.tranvp` per bit to the pad's net.
These become their own kinds; every other node sees the reduced four-state value, as vvp's recv_vec8 default does.

Then the supported subset is checked, nodes whose output reaches nothing are pruned (their
events cannot change any other event's order or value), and each UDP gets a transition table
built by running vvp's own calculate_output rules (vvp/udp.cc) on every (inputs, output,
changed port, new value). Anything outside the subset raises Unsupported naming it.
"""
from __future__ import annotations

import re

SUPPORTED_FUNCTORS = {"AND", "OR", "NOT", "BUF", "BUFZ", "BUFT", "MUXZ", "NAND", "NOR", "BUFIF1", "RNMOS"}
BENCH = "production_fault_grade_tb"     # the generated bench's top module (its text is template-checked)
_VPI_MODULES = {"system", "vhdl_sys", "vhdl_textio", "v2005_math", "va_math", "v2009"}
_HEADERS = {":ivl_version", ":ivl_delay_selection", ":vpi_module", ":vpi_time_precision", ":file_names"}


class Unsupported(ValueError):
    pass


_CONST_RE = re.compile(r"^C4<([01xz]*)>$")
_UNDRIVEN_RE = re.compile(r"^c4<([01xz]*)>$")            # an undriven net's value, set before time 0
_STRENGTH_RE = re.compile(r"^C8<([0-7])([0-7])([01xz])>$")


def scalar(value, strength0=6, strength1=6):
    """vvp_scalar_t(value, strength0, strength1)."""
    if value == "z" or not (strength0 or strength1):
        return 0
    if value == "0":
        return strength0 | strength0 << 4
    if value == "1":
        return strength1 | strength1 << 4 | 0x88
    return strength0 | strength1 << 4 | 0x80


def _split_args(text):
    return [item.strip() for item in text.split(",") if item.strip()]


class Model:
    def __init__(self):
        self.nodes = []
        self.symbols = {}
        self.links = []          # chronological (src, dst, port)
        self.pending = []        # LIFO resolve list
        self.init_events = []    # ("var"|"delay"|"udp"|"cinit"|"thread", ...)
        self.t0_events = []      # ("set", dst, port, bits) | ("thread", label)
        self.scopes = {}         # S_ label -> (name, parent, kind, units, precision)
        self.nets = {}           # hierarchical name -> node id
        self.udp_defs = {}
        self.time_precision = None
        self.threads = {}        # T_n -> list of instruction lines
        self.thread_scope = {}   # T_n -> S_ label of the scope its .thread names
        self.first_line = ""     # "#! <path of the vvp that runs this file>"
        self.ivl_version = None  # the :ivl_version header
        self.trans = []          # (wide port label, pad port label, width, part, offset) of each .tranvp
        self.current = None      # S_ label of the scope being read (where a refused line sits)

    def new(self, label, kind, **extra):
        node = {"id": len(self.nodes), "label": label, "kind": kind, "filter": None, "scope": self.current, **extra}
        self.nodes.append(node)
        return node

    def connect(self, dst, port, label):
        const = _CONST_RE.match(label)
        if const:
            self.t0_events.append(("set", dst, port, const[1]))
            return
        undriven = _UNDRIVEN_RE.match(label)
        if undriven and self.nodes[dst]["kind"] == "F_BUFZ" and port == 0:
            self.init_events.append(("cinit", dst, 0, undriven[1]))
            return
        strong = _STRENGTH_RE.match(label)
        if strong and self.nodes[dst]["kind"] == "F_BUFT" and port == 0:
            self.nodes[dst]["strong"] = True
            self.t0_events.append(("set8", dst, port, scalar(strong[3], int(strong[1]), int(strong[2]))))
            return
        if label.startswith(("C8<", "Cr<", "c4<", "c8<", "cr<")):
            raise Unsupported(f"constant form {label}")
        self._submit(("link", (dst, port, label)))

    def _submit(self, item):
        if not self._resolve(item):
            self.pending.insert(0, item)

    def _resolve(self, item):
        kind, payload = item
        if kind == "link":
            dst, port, label = payload
            src = self.symbols.get(label)
            if src is None:
                return False
            self.links.append((src, dst, port))
            return True
        label, src_label, hier, filt = payload
        src = self.symbols.get(src_label)
        if src is None:
            return False
        node = self.nodes[src]
        if node["filter"] is None:
            node["filter"] = filt
        self.symbols[label] = src
        if hier is not None:
            self.nets.setdefault(hier, src)
        return True

    def cleanup(self):
        errors, last_errors = 0, -1
        while True:
            items, self.pending = self.pending, []
            last = errors == last_errors
            last_errors, errors = errors, 0
            for item in items:
                if not self._resolve(item):
                    errors += 1
                    self.pending.insert(0, item)
            if not errors or last:
                break
        if self.pending:
            raise Unsupported(f"{len(self.pending)} unresolved vvp references, e.g. {self.pending[0]}")


def scope_name(model, scope):
    parts = []
    while scope is not None and scope in model.scopes:
        parts.append(model.scopes[scope][0])
        scope = model.scopes[scope][1]
    return ".".join(reversed(parts))


def _hier(model, scope, name):
    parts = [name]
    while scope is not None and scope in model.scopes:
        parts.append(model.scopes[scope][0])
        scope = model.scopes[scope][1]
    return ".".join(reversed(parts))


# Per-compile labels (addresses and numbering Icarus picks) never reach a reason: a reason names the
# construct and where it sits in the design, the same for every compile of the same source.
_LABEL_RE = re.compile(r"\b(?:[A-Za-z]+_)?v?0x[0-9a-fA-F]+(?:_\d+)?\b|\bT_\d+(?:\.\d+)?\b")


def stable_reason(message, model, where=None):
    """`message` with each compiled label replaced by the source name of the net it labels (or the
    design scope of the node), else dropped; `where` names the scope of the refused line."""
    named = {node["label"]: node for node in model.nodes}
    names = {nid: name for name, nid in model.nets.items()}

    def source(match):
        node = named.get(match[0])
        if node is None:
            return ""
        if node["id"] in names:
            return names[node["id"]]
        return f"in {scope_name(model, node['scope'])}" if node.get("scope") else ""
    text = re.sub(r"\(\s*\)", "", _LABEL_RE.sub(source, message))
    text = re.sub(r"\s+", " ", text).strip(" :")
    return f"{text} (in {where})" if where else text


def read_vvp(path):
    model = Model()
    try:
        return _read_vvp(path, model)
    except Unsupported as exc:
        where = scope_name(model, model.current) if model.current else None
        raise Unsupported(stable_reason(str(exc), model, where)) from None


def _read_vvp(path, model):
    current = None
    lines = open(path, encoding="utf-8", errors="replace").read().split("\n")
    statement_re = re.compile(r"^(\S+)\s+(\.\S+)\s*(.*)$")
    thread_re = re.compile(r"^(T_\d+) ;")
    code = None
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line:
            continue
        if i == 1:
            if not line.startswith("#!"):
                raise Unsupported("the compiled file does not name the vvp that runs it")
            model.first_line = line
            continue
        if line[0] == ":":
            head = line.split()[0]
            if head not in _HEADERS:
                raise Unsupported(f"compiled header {head}")
            if head == ":ivl_version":
                model.ivl_version = line.split(None, 1)[1].strip().rstrip(";").strip()
            if head == ":ivl_delay_selection" and line.split(None, 1)[1].strip().rstrip(";") != '"TYPICAL"':
                raise Unsupported(f"delay selection {line.split(None, 1)[1]}")
            if head == ":vpi_module":
                module = re.search(r'/([^/"]+)\.vpi"', line)
                if not module or module[1] not in _VPI_MODULES:
                    raise Unsupported(f"VPI module {line[12:]}")
            if head != ":vpi_time_precision":
                continue
        if line[0] in "#;":
            continue
        tm = thread_re.match(line)
        if tm:
            code = model.threads.setdefault(tm[1], [])
            continue
        if code is not None and line.lstrip(" \t").startswith("%") and line[0] in " \t":
            code.append(line.strip())
            continue
        if re.match(r"^T_[\d.]+\s*;", line):
            continue
        td = re.match(r"^TD_\S+\s*;\s*(\S*)", line)
        if td:
            # Tasks and functions run only when a thread calls them: the bench template's own (its
            # Verilog text is checked line by line) are allowed, any other is outside the replay.
            if not re.fullmatch(BENCH + r"\.(?:check|inject|remove|walk|p_deposit|p_observe|p_release)", td[1]):
                raise Unsupported(f"task or function {td[1] or line[:40]} outside the bench")
            code = []
            continue
        if line.startswith(":vpi_time_precision"):
            m = re.match(r":vpi_time_precision\s*([+-])\s*(\d+)", line)
            model.time_precision = int(m[2]) * (-1 if m[1] == "-" else 1)
            continue
        if line[0] in " \t":
            stripped = line.strip()
            if stripped.startswith(".scope S_"):
                current = model.current = stripped.split()[1].rstrip(";")
            elif stripped.startswith(".timescale") and current in model.scopes:
                m = re.match(r"\.timescale\s+(-?\d+)\s+(-?\d+)", stripped)
                name, parent, kind, _u, _p = model.scopes[current]
                model.scopes[current] = (name, parent, kind, int(m[1]), int(m[2]))
            elif stripped.startswith((".port_info", '"')) or (stripped.startswith(".timescale") and current not in model.scopes):
                pass
            elif stripped.startswith(".tranvp"):
                m = re.match(r"\.tranvp\s+(\d+)\s+(\d+)\s+(\d+),\s*(\S+),\s*(\S+)\s+(\S+?);$", stripped)
                if not m:
                    raise Unsupported(f"compiled line {stripped[:60]}")
                model.trans.append((m[5], m[6], int(m[1]), int(m[2]), int(m[3])))
            elif not stripped.startswith(".thread"):
                raise Unsupported(f"compiled line {stripped[:60]}")
            elif stripped.startswith(".thread"):
                m = re.match(r"\.thread\s+(\S+?)(?:\s*,\s*(\S+?))?\s*;", stripped)
                model.thread_scope[m[1]] = current
                if m[2] == "$init":
                    model.init_events.append(("thread", m[1]))
                elif m[2] in (None, "$push"):
                    model.t0_events.append(("thread", m[1]))
                else:
                    raise Unsupported(f"thread flag {m[2]}")
            continue
        if line[0] in "#:":
            continue
        match = statement_re.match(line)
        if not match:
            raise Unsupported(f"compiled line {line[:60]}")
        label, directive, rest = match.groups()
        while not rest.rstrip().endswith(";") and i < len(lines) and lines[i].startswith(" ,"):
            rest += lines[i].strip()
            i += 1
        rest = re.sub(r"; HiZ drive$", "", rest.rstrip()) if directive == ".functor" else rest
        rest = rest.rstrip().rstrip(";")
        if directive == ".scope":
            m = re.match(r'(\w+), "((?:[^"\\]|\\.)*)" "((?:[^"\\]|\\.)*)"(.*)$', rest)
            parents = re.findall(r"(S_0x[0-9a-f]+)", m[4])
            model.scopes[label] = (m[2], parents[-1] if parents else None, m[1], None, None)
            current = model.current = label
        elif directive in (".timescale", ".port_info"):
            continue
        elif directive == ".functor":
            m = re.match(r"(\w+)(\s*\([^)]*\))?\s+(\d+)\s*(?:\[([^\]]*)\])?\s*,\s*(.*)$", rest)
            if not m:
                raise Unsupported(f"functor form: {line}")
            ftype, width, strength, args = m[1], int(m[3]), m[4], _split_args(m[5])
            if m[2]:
                raise Unsupported(f"functor delay/flags {m[2]} ({label})")
            if ftype not in SUPPORTED_FUNCTORS:
                raise Unsupported(f"functor type {ftype} ({label})")
            if strength is not None and strength.split() != ["6", "6"]:
                raise Unsupported(f"functor with drive strength [{strength}] ({label})")
            node = model.new(label, "F_" + ftype, width=width, nports=len(args), scope=current)
            for port, arg in enumerate(args):
                model.connect(node["id"], port, arg)
            model.symbols[label] = node["id"]
        elif directive == ".cmp/eq":
            m = re.match(r"(\d+),\s*(.*)$", rest)
            node = model.new(label, "CMPEQ", width=int(m[1]), nports=2, scope=current)
            for port, arg in enumerate(_split_args(m[2])):
                model.connect(node["id"], port, arg)
            model.symbols[label] = node["id"]
        elif directive == ".island":
            if rest.strip() != "tran" or any(node["kind"] == "ISLAND" for node in model.nodes):
                raise Unsupported(f"island {rest.strip()}" if rest.strip() != "tran" else "more than one switch island")
            model.new(label, "ISLAND", width=0, scope=current)
        elif directive == ".port":
            args = _split_args(rest)
            node = model.new(label, "PADNET", width=1, nports=1, scope=current)
            model.connect(node["id"], 0, args[1])
            model.symbols[label] = node["id"]
        elif directive == ".resolv":
            m = re.match(r"(\w+)\s*,\s*(.*)$", rest)
            args = _split_args(m[2]) if m else []
            if not m or m[1] != "tri" or not 2 <= len(args) <= 4:
                raise Unsupported(f"resolver {rest.split(',')[0]} of {len(args)} drivers ({label})")
            node = model.new(label, "RESOLV", width=1, nports=len(args), scope=current)
            model.symbols[label] = node["id"]
            for port, arg in enumerate(args):
                model.connect(node["id"], port, arg)
        elif directive == ".delay" and re.match(r"\d+\s+\(", rest):
            m = re.match(r"(\d+)\s+\((\d+),(\d+),(\d+)\)\s+(\S+)$", rest)
            if not m or int(m[4]) != min(int(m[2]), int(m[3])):
                raise Unsupported(f"fixed delay with its own turn-off time ({label})" if m else f"delay form ({label}): {rest}")
            node = model.new(label, "FDELAY", width=int(m[1]), nports=1, scope=current, rise=int(m[2]), fall=int(m[3]))
            model.init_events.append(("delay", node["id"]))
            model.connect(node["id"], 0, m[5])
            model.symbols[label] = node["id"]
        elif directive == ".delay":
            m = re.match(r"(\d+)\s+(.*)$", rest)
            args = _split_args(m[2])
            if len(args) != 4 or args[3] != "0":
                raise Unsupported(f"delay form ({label}): {rest}")
            node = model.new(label, "DELAY", width=int(m[1]), nports=3, scope=current)
            model.init_events.append(("delay", node["id"]))
            for port, arg in enumerate(args[:3]):
                model.connect(node["id"], port, arg)
            model.symbols[label] = node["id"]
        elif directive == ".udp/sequ":
            m = re.match(r'"([^"]*)",\s*(\d+),\s*(\d+)\s*(.*)$', rest)
            rows = re.findall(r'"([^"]*)"', m[4])
            model.udp_defs[label] = {"name": m[1], "nports": int(m[2]), "init": int(m[3]), "rows": rows}
        elif directive.startswith(".udp/"):
            raise Unsupported(f"UDP kind {directive} ({label})")
        elif directive == ".udp":
            args = _split_args(rest)
            if args[0] not in model.udp_defs:
                raise Unsupported(f"UDP {args[0]} used before its table")
            node = model.new(label, "UDP", udp=args[0], nports=len(args) - 1, scope=current)
            model.symbols[label] = node["id"]
            if model.udp_defs[args[0]]["init"] != 2:
                raise Unsupported(f"UDP {args[0]} with a known initial value")
            model.init_events.append(("udp", node["id"]))
            for port, arg in enumerate(args[1:]):
                model.connect(node["id"], port, arg)
        elif directive == ".concat8":
            m = re.match(r"\[([^\]]*)\]\s*,\s*(.*)$", rest)
            widths = [int(x) for x in m[1].split() if x != "0"]      # a node of up to four parts lists the unused as 0
            args = _split_args(m[2])
            if any(w != 1 for w in widths) or len(args) != len(widths):
                raise Unsupported(f"concat8 part widths {widths}")
            node = model.new(label, "CONCAT8", width=len(widths), nports=len(args), scope=current)
            for port, arg in enumerate(args):
                model.connect(node["id"], port, arg)
            model.symbols[label] = node["id"]
        elif directive in (".var", ".var/i", ".var/s"):
            m = re.match(r'"((?:[^"\\]|\\.)*)"(?:,\s*(-?\d+)\s+(-?\d+))?', rest)
            width = abs(int(m[2]) - int(m[3])) + 1 if m[2] is not None else 1
            node = model.new(label, "VAR", name=m[1], width=width, scope=current)
            node["filter"] = ("vec4", "x")
            model.symbols[label] = node["id"]
            model.nets.setdefault(_hier(model, current, m[1]), node["id"])
            model.init_events.append(("var", node["id"]))
        elif directive in (".var/2s", ".var/2u", ".var/real", ".var/str"):
            raise Unsupported(f"variable kind {directive} ({label})")
        elif directive.startswith(".net"):
            m = re.match(r'(\*?)"((?:[^"\\]|\\.)*)",\s*(?:(-?\d+)\s+(-?\d+),\s*)?([^;\s,]+)', rest)
            if not m:
                raise Unsupported(f"net form: {line}")
            local, name, src = m[1], m[2], m[5]
            width = abs(int(m[3]) - int(m[4])) + 1 if m[3] is not None else 1
            if directive in (".net/2s", ".net/2u"):
                filt = ("vec4", "0")
            elif directive in (".net8", ".net8/s"):
                filt = ("vec8", "z")
            elif directive in (".net", ".net/s"):
                filt = ("vec4", "z")
            else:
                raise Unsupported(f"net kind {directive}")
            hier = None if local else _hier(model, current, name)
            const = _CONST_RE.match(src)
            if const:
                node = model.new(label + "#const", "F_BUFZ", width=width, nports=1, scope=current)
                model.symbols[label + "#const"] = node["id"]
                model.init_events.append(("cinit", node["id"], 0, const[1]))
                src = label + "#const"
            model._submit(("net", (label, src, hier, filt)))
        elif directive in (".array/4u", ".array", ".array/i", ".array/s", ".array/real", ".array/2u", ".array/2s"):
            # Memories are read only by the bench's own threads (its tables); one in the design is not replayed.
            if scope_name(model, current) != BENCH:
                raise Unsupported("a memory outside the bench")
        elif directive.startswith("."):
            raise Unsupported(f"directive {directive}")
    model.cleanup()
    _view_vector_nets(model)
    _join_island(model)
    return model


def _join_island(model):
    """The island's wide port takes the place of the island: port k receives pad k's drivers, and the
    island sends pad k's resolved value on. Any other shape is refused."""
    ports = {node["id"] for node in model.nodes if node["kind"] == "PADNET"}
    if not ports and not model.trans:
        return
    refuse = Unsupported("a switch island that is not a vector port on three-state pads")
    wide = {model.symbols.get(row[0]) for row in model.trans}
    pads = {model.symbols.get(row[1]): row[4] for row in model.trans}
    if len(wide) != 1 or len(pads) != len(model.trans) or wide | set(pads) != ports or wide & set(pads):
        raise refuse
    top = wide.pop()
    width = model.trans[0][2]
    if not 1 < width <= 8 or any(row[2:4] != (width, 1) for row in model.trans) or sorted(pads.values()) != list(range(width)):
        raise refuse
    undriven = {event[1] for event in model.init_events if event[0] == "cinit" and set(event[3]) == {"z"}}
    links = []
    for src, dst, port in model.links:
        if dst == top:
            if src not in undriven:         # the bench or the design drives the vector itself
                raise refuse
            model.nodes[src]["width"] = 1   # its z is the island's own rule for the wide port; it feeds nothing now
            model.init_events = [event for event in model.init_events if event[:2] != ("cinit", src)]
        else:
            links.append((src, top, pads[dst]) if dst in pads else (src, dst, port))
        if src == top:
            raise refuse
    if sorted(port for _src, dst, port in links if dst == top) != list(range(width)):
        raise refuse
    model.links = links + [(top, model.symbols[row[1]], 0) for row in model.trans]
    model.nodes[top].update(kind="ISLAND", width=width, nports=width)
    for pad, bit in pads.items():
        model.nodes[pad]["bit"] = bit


def _view_vector_nets(model):
    """The bench's own net on a vector port of the design is a BUFT of the design's concat8 net: it
    only repeats that net's (filtered) value, so its names read the concat8 node."""
    source = {}
    for src, dst, port in model.links:
        source.setdefault(dst, {})[port] = src
    drives = {src for src, _dst, _port in model.links}
    for node in model.nodes:
        src = source.get(node["id"], {}).get(0)
        if (node["kind"] == "F_BUFT" and node["width"] > 1 and src is not None and node["id"] not in drives
                and model.nodes[src]["kind"] == "CONCAT8" and model.nodes[src]["width"] == node["width"]
                and node["filter"] == model.nodes[src]["filter"] == ("vec8", "z")):
            model.links = [link for link in model.links if link[1] != node["id"]]
            for name, nid in model.nets.items():
                if nid == node["id"]:
                    model.nets[name] = src


def fanouts(model):
    """{src: [(dst, port), ...]} in vvp iteration order (newest link first)."""
    out = {}
    for src, dst, port in model.links:
        out.setdefault(src, []).insert(0, (dst, port))
    return out


K = {"F_AND": 0, "F_OR": 1, "F_NAND": 2, "F_NOR": 3, "F_NOT": 4, "F_BUF": 5, "F_BUFZ": 6,
     "WCONST": 7, "F_MUXZ": 8, "CMPEQ": 9, "DELAY": 10, "UDP": 11, "CONCAT8": 12,
     "VAR1": 13, "VARW": 14, "FDELAY": 15, "SDELAY": 16, "BUFIF1": 17, "RNMOS": 18, "RESOLV": 19, "BUFT8": 20,
     "PADNET": 21, "ISLAND": 22}
STRONG = {"SDELAY", "BUFIF1", "RNMOS", "RESOLV", "BUFT8", "PADNET"}       # nodes whose output carries strengths
CODE = {"0": 0, "1": 1, "z": 2, "x": 3}
FILT = {None: 0, "vec4": 1, "vec8": 2}

# ---------------------------------------------------------------- UDP (vvp/udp.cc)
def _lev_char(ch, bit, t):
    m0, m1, mx = t
    if ch == "0": m0 |= bit
    elif ch == "1": m1 |= bit
    elif ch == "x": mx |= bit
    elif ch == "b": m0 |= bit; m1 |= bit
    elif ch == "l": m0 |= bit; mx |= bit
    elif ch == "h": mx |= bit; m1 |= bit
    elif ch == "?": m0 |= bit; mx |= bit; m1 |= bit
    else: raise Unsupported(f"UDP level char {ch}")
    return (m0, m1, mx)


_EDGE = {  # char: (cur mask chars, edge_mask0, edge_maskx, edge_mask1)
    "B": ("01", 0, 1, 0), "f": ("0", 0, 0, 1), "F": ("0", 0, 1, 0), "M": ("x", 0, 0, 1),
    "N": ("0x", 0, 0, 1), "P": ("x1", 1, 0, 0), "q": ("x", 1, 0, 1), "Q": ("x", 1, 0, 0),
    "r": ("1", 1, 0, 0), "R": ("1", 0, 1, 0), "%": ("x", 1, 0, 1), "+": ("1", 1, 1, 0),
    "_": ("0", 0, 1, 1),
}


def _edge_row(chars, nports):
    m0 = m1 = mx = 0
    pos = 0
    e0 = ex = e1 = 0
    for p, ch in enumerate(chars):
        bit = 1 << p
        if ch in _EDGE:
            cur, a, b, c = _EDGE[ch]
            for cc in cur:
                if cc == "0": m0 |= bit
                elif cc == "1": m1 |= bit
                else: mx |= bit
            pos, e0, ex, e1 = p, a, b, c
        else:
            m0, m1, mx = _lev_char(ch, bit, (m0, m1, mx))
    return (m0, m1, mx, pos, e0, ex, e1)


def udp_tables(rows, nports):
    lev = {"0": [], "1": [], "x": [], "-": []}
    edg = {"0": [], "1": [], "-": []}
    for row in rows:
        if len(row) != nports + 2:
            raise Unsupported("UDP row width")
        out = row[nports + 1]
        if len(row[:nports + 1]) - len(row[:nports + 1].lstrip("01xblh?")) >= 0 and all(c in "01xblh?" for c in row[:nports + 1]):
            t = (0, 0, 0)
            for p in range(nports):
                t = _lev_char(row[p + 1], 1 << p, t)
            t = _lev_char(row[0], 1 << nports, t)
            lev[out].append(t)
        else:
            ports = row[1:nports + 1]
            variants = []
            if "n" in ports:
                variants = [ports.replace("n", "N"), ports.replace("n", "_")]
            elif "p" in ports:
                variants = [ports.replace("p", "P"), ports.replace("p", "+")]
            elif "*" in ports:
                variants = [ports.replace("*", "P"), ports.replace("*", "N"), ports.replace("*", "B")]
            else:
                variants = [ports]
            if out == "x":
                continue
            for v in variants:
                r = _edge_row(v + row[0], nports)
                edg[out].append(r)
    return lev, edg


def udp_calc(lev, edg, nports, cur, prev, cur_out):
    if cur == prev:
        return cur_out
    m0, m1, mx = cur
    ob = 1 << nports
    if cur_out == "0": m0 |= ob
    elif cur_out == "1": m1 |= ob
    else: mx |= ob
    for out in ("0", "1", "x"):
        for (r0, r1, rx) in lev[out]:
            if m0 == m0 & r0 and m1 == m1 & r1 and mx == mx & rx:
                return out
    for (r0, r1, rx) in lev["-"]:
        if m0 == m0 & r0 and m1 == m1 & r1 and mx == mx & rx:
            return "0" if m0 & ob else "1" if m1 & ob else "x"
    # edges
    p0, p1, px = prev
    mask = ((m0 ^ p0) | (mx ^ px) | (m1 ^ p1)) & ~(-1 << nports)
    if mask == 0:
        return "x"
    pos = (mask & -mask).bit_length() - 1
    assert mask == 1 << pos
    bit = 1 << pos
    a0, ax, a1 = (1 if p0 & bit else 0), (1 if px & bit else 0), (1 if p1 & bit else 0)
    for out in ("0", "1", "-"):
        for (r0, r1, rx, rpos, e0, ex, e1) in edg[out]:
            if rpos != pos: continue
            if a0 and not e0: continue
            if ax and not ex: continue
            if a1 and not e1: continue
            if m0 != m0 & r0: continue
            if mx != mx & rx: continue
            if m1 != m1 & r1: continue
            if out == "-":
                return "0" if m0 & ob else "1" if m1 & ob else "x"
            return out
    return "x"


def udp_transition_table(udef):
    """table[((state*3 + out)*nports + port)*3 + new] -> out, values 0,1,2(=x)."""
    n = udef["nports"]
    lev, edg = udp_tables(udef["rows"], n)
    vals = "01x"
    table = []
    for state in range(3 ** n):
        digits = [(state // 3 ** p) % 3 for p in range(n)]
        for out in range(3):
            for port in range(n):
                for new in range(3):
                    prev = [0, 0, 0]
                    curm = [0, 0, 0]
                    for p in range(n):
                        d = digits[p]
                        prev[[0, 1, 2][d]] |= 1 << p
                        dd = new if p == port else d
                        curm[dd] |= 1 << p
                    # masks ordered (m0, m1, mx)
                    res = udp_calc(lev, edg, n, (curm[0], curm[1], curm[2]), (prev[0], prev[1], prev[2]), vals[out])
                    table.append(vals.index(res))
    return table


# ---------------------------------------------------------------- network
def build(m, keep_labels, fault_var):
    """fault_var: node id of the gross transition selector, or None for a force-table bench."""
    try:
        return _build(m, keep_labels, fault_var)
    except Unsupported as exc:
        m.current = None
        raise Unsupported(stable_reason(str(exc), m)) from None


def _build(m, keep_labels, fault_var):
    fo = fanouts(m)
    nodes = m.nodes

    # wide constants arrive on BUFT/BUFZ port 0
    wide_set = {}
    sets_by_node = {}
    for ev in m.t0_events:
        if ev[0] == "set":
            sets_by_node.setdefault(ev[1], []).append(ev)
            if len(ev[3]) > 1:
                if nodes[ev[1]]["kind"] not in ("F_BUFT", "F_BUFZ") or ev[2] != 0:
                    raise Unsupported(f"wide constant into {nodes[ev[1]]['kind']}")
                if any(c not in "01" for c in ev[3]):
                    raise Unsupported("wide constant with x/z bits")
                wide_set[ev[1]] = int(ev[3], 2)

    # what carries strengths: the three-state primitives, a strength constant, and a BUFT or fixed delay after them
    strong = {n["id"] for n in nodes if n["kind"] in ("F_BUFIF1", "F_RNMOS", "RESOLV", "PADNET") or n.get("strong")}
    todo = list(strong)
    while todo:
        for dst, port in fo.get(todo.pop(), []):
            if port == 0 and dst not in strong and nodes[dst]["kind"] in ("F_BUFT", "FDELAY") and nodes[dst]["width"] == 1:
                strong.add(dst)
                todo.append(dst)

    kind = []
    for n in nodes:
        k = n["kind"]
        if n["id"] in strong:
            k = {"F_BUFT": "BUFT8", "FDELAY": "SDELAY", "F_BUFIF1": "BUFIF1", "F_RNMOS": "RNMOS"}.get(k, k)
        if k == "F_BUFT":
            k = "F_BUFZ"
        if n["id"] in wide_set:
            k = "WCONST"
        if k == "VAR":
            k = "VARW" if n["id"] == fault_var else "VAR1"
            if k == "VAR1" and n["width"] != 1:
                k = "DEADVAR"
        kind.append(k)

    incoming = {}
    for src, dst, port in m.links:
        incoming.setdefault(dst, {})[port] = src

    # structural checks on the delay selection network
    for n in nodes:
        i = n["id"]
        k = kind[i]
        if k == "DEADVAR":
            if fo.get(i):
                raise Unsupported(f"multi-bit variable {n['label']} drives the netlist")
            continue
        if k == "WCONST":
            for dst, port in fo.get(i, []):
                if not ((kind[dst] == "CMPEQ" and port == 1) or (kind[dst] == "F_MUXZ" and port in (0, 1))):
                    raise Unsupported(f"wide constant feeds {kind[dst]} port {port}")
            # a net alias on a constant only sees the single time-0 send, which its
            # needs_init flag always passes
        elif k == "VARW":
            if n["width"] != 32:
                raise Unsupported("fault selector width")
            for dst, port in fo.get(i, []):
                if not (kind[dst] == "CMPEQ" and port == 0):
                    raise Unsupported(f"fault selector feeds {kind[dst]}")
        elif k == "CMPEQ":
            if n["width"] != 32 or incoming.get(i, {}).get(0) != fault_var or kind[incoming[i].get(1, 0)] != "WCONST":
                raise Unsupported(f"comparator {n['label']} is not fault==constant")
            for dst, port in fo.get(i, []):
                # an unchanged comparator output must be a no-op downstream
                if not (kind[dst] in ("F_AND", "F_OR", "F_NAND", "F_NOR", "F_NOT", "F_BUF")
                        or (kind[dst] == "F_MUXZ" and port == 2)):
                    raise Unsupported(f"comparator feeds {kind[dst]}")
        elif k == "F_MUXZ":
            if n["width"] != 32 or (n["filter"] is not None and n["filter"] != ("vec4", "z")):
                raise Unsupported(f"mux {n['label']} shape")
            inc = incoming.get(i, {})
            if kind[inc.get(0, 0)] != "WCONST" or kind[inc.get(1, 0)] != "WCONST" or 2 not in inc:
                raise Unsupported(f"mux {n['label']} inputs")
            for dst, port in fo.get(i, []):
                if not (kind[dst] == "DELAY" and port in (1, 2)):
                    raise Unsupported(f"mux {n['label']} feeds {kind[dst]} port {port}")
        elif k == "DELAY":
            inc = incoming.get(i, {})
            if n["width"] != 1 or kind[inc.get(1, 0)] != "F_MUXZ" or kind[inc.get(2, 0)] != "F_MUXZ":
                raise Unsupported(f"delay {n['label']} shape")
            if kind[inc.get(0, 0)] in STRONG:  # vvp delays the strengths too; this node keeps four states
                raise Unsupported(f"strengths into the fault-selected delay {n['label']}")
        elif k == "CONCAT8":
            if fo.get(i):
                raise Unsupported("concat8 drives further logic")
        elif k == "ISLAND":
            # the empty record of the `.island` line has no ports: nothing reaches it, and it is pruned
            if n["width"] and (n["filter"] != ("vec8", "z") or any(
                    kind[src] not in STRONG for src in incoming.get(i, {}).values())):
                raise Unsupported("a switch island that is not a vector port on three-state pads")
        elif k in STRONG or k == "FDELAY":
            if n["width"] != 1:
                raise Unsupported(f"{k} width {n['width']} ({n['label']})")
            if k == "PADNET" and n["filter"] != ("vec8", "z"):
                raise Unsupported(f"pad net without strengths ({n['label']})")
            if k == "FDELAY" and n["filter"] and n["filter"][0] == "vec8":
                raise Unsupported(f"strength-aware net on {n['label']}")
        elif k in ("F_AND", "F_OR", "F_NAND", "F_NOR", "F_NOT", "F_BUF", "F_BUFZ", "UDP", "VAR1"):
            if k != "UDP" and n["width"] != 1:
                raise Unsupported(f"{k} width {n['width']} ({n['label']})")
            if n["filter"] and n["filter"][0] == "vec8" and k != "CONCAT8":
                raise Unsupported(f"strength-aware net on {n['label']}")
        else:
            raise Unsupported(f"node kind {k}")
        if k not in ("WCONST", "VARW", "F_MUXZ"):
            for dst, port in fo.get(i, []):
                if kind[dst] in ("WCONST", "VARW", "VAR1", "DEADVAR"):
                    raise Unsupported(f"{k} drives a variable or constant")
                if kind[dst] == "CMPEQ" or (kind[dst] == "F_MUXZ" and port != 2) or (kind[dst] == "DELAY" and port != 0):
                    raise Unsupported(f"1-bit {k} into wide port of {kind[dst]}")

    # prune nodes whose output reaches nothing
    keep = set(keep_labels)
    alive = [True] * len(nodes)
    for i in range(len(nodes)):
        if kind[i] == "DEADVAR":
            alive[i] = False
    rev = {}
    for src, dst, port in m.links:
        rev.setdefault(dst, []).append(src)
    outdeg = [0] * len(nodes)
    for src, dst, port in m.links:
        outdeg[src] += 1
    stack = [i for i in range(len(nodes)) if outdeg[i] == 0 and i not in keep and alive[i]]
    while stack:
        i = stack.pop()
        if not alive[i]:
            continue
        alive[i] = False
        for src in rev.get(i, []):
            outdeg[src] -= 1
            if outdeg[src] == 0 and src not in keep and alive[src]:
                stack.append(src)

    new_id = {}
    for i in range(len(nodes)):
        if alive[i]:
            new_id[i] = len(new_id)

    udp_names = sorted({n["udp"] for n in nodes if n["kind"] == "UDP" and alive[n["id"]]})
    udp_index = {name: idx for idx, name in enumerate(udp_names)}
    out = ["FSIMNET 1", f"N {len(new_id)}"]
    prec = m.time_precision
    for i in new_id:
        n = nodes[i]
        k = kind[i]
        filt = n["filter"]
        fk = FILT[filt[0] if filt else None]
        finit = CODE[filt[1]] if filt else 0
        aux = 0
        aux2 = 0
        if k == "WCONST":
            aux = wide_set[i]
        elif k == "DELAY":
            name, parent, skind, units, precision = m.scopes[n["scope"]]
            aux = 10 ** (units - precision) * 10 ** (precision - prec)
        elif k in ("FDELAY", "SDELAY"):
            aux, aux2 = n["rise"], n["fall"]
        elif k == "RESOLV":
            aux2 = n["nports"]
        elif k == "ISLAND":
            aux2 = n["width"]
        elif k == "PADNET":
            aux = n["bit"]
        elif k == "UDP":
            aux = udp_index[n["udp"]]
            aux2 = nodes[i]["nports"]
        elif k == "CONCAT8":
            aux2 = n["width"]
        out.append(f"{K[k]} {fk} {finit} {aux} {aux2}")
    links = []
    for i in new_id:
        lst = [(new_id[d], p) for d, p in fo.get(i, []) if alive[d]]
        links.append(lst)
    out.append(f"FANOUT {sum(len(l) for l in links)}")
    for lst in links:
        out.append(" ".join([str(len(lst))] + [f"{d} {p}" for d, p in lst]))
    init = []
    for ev in m.init_events:
        if ev[0] == "thread":
            code = m.threads.get(ev[1], [])
            for idx, ins in enumerate(code):
                if ins.startswith("%pushi/vec4"):
                    continue
                if ins.startswith("%store/vec4"):
                    label = ins.split()[1].rstrip(",")
                    prev = code[idx - 1] if idx else ""
                    pv = re.match(r"%pushi/vec4 (\d+), 0, (\d+);", prev)
                    if not pv:
                        raise Unsupported(f"an initial-value thread in {scope_name(m, m.thread_scope.get(ev[1])) or 'no scope'} "
                                          "stores a computed value")
                    node = m.symbols.get(label)
                    if node is None or not alive[node] or kind[node] == "DEADVAR":
                        continue
                    if kind[node] == "VARW":
                        init.append(f"F {new_id[node]} {int(pv[1])}")
                    else:
                        raise Unsupported(f"an initial-value thread in {scope_name(m, m.thread_scope.get(ev[1])) or 'no scope'} "
                                          f"stores into a live {kind[node]}")
                elif ins == "%end;":
                    break
                else:
                    raise Unsupported(f"an initial-value thread in {scope_name(m, m.thread_scope.get(ev[1])) or 'no scope'} "
                                      f"runs {ins.split()[0].rstrip(';')}")
        elif alive[ev[1]]:
            if ev[0] == "cinit":
                if len(ev[3]) != 1:
                    raise Unsupported("wide constant net")
                init.append(f"C {new_id[ev[1]]} {CODE[ev[3]]}")
            else:
                init.append(f"{ {'var': 'R', 'delay': 'D', 'udp': 'U'}[ev[0]]} {new_id[ev[1]]}")
    out.append(f"INIT {len(init)}")
    out.extend(init)
    t0 = []
    for ev in m.t0_events:
        if ev[0] == "thread":
            # Allowlist: only the bench's own threads, whose Verilog text lane_fault_sim checks line by
            # line against the generated template. The main one reads the tables; the other prints
            # an activity dump only when asked. Any thread elsewhere is outside the replay.
            where = scope_name(m, m.thread_scope.get(ev[1]))
            if where != BENCH:
                raise Unsupported(f"a thread in {where or 'no scope'}: only the bench's own threads are replayed")
            if any("$readmemh" in ins for ins in m.threads.get(ev[1], [])):
                t0.append("M")
            continue
        what, dst, port, bits = ev
        if not alive[dst]:
            continue
        if what == "set8":
            t0.append(f"X {new_id[dst]} {port} {bits}")
            continue
        k = kind[dst]
        if (k in ("BUFIF1", "RNMOS") and port > 1) or (k in ("BUFT8", "FDELAY", "SDELAY") and port != 0):
            continue
        if k == "WCONST":
            if port == 0:
                t0.append(f"W {new_id[dst]}")
            continue
        if k in ("F_NOT", "F_BUF", "F_BUFZ") and port != 0:
            continue
        if k == "F_MUXZ" and port == 3:
            continue
        if len(bits) != 1:
            raise Unsupported(f"wide constant into {k}")
        t0.append(f"S {new_id[dst]} {port} {CODE[bits]}")
    if t0.count("M") != 1:
        raise Unsupported(f"{t0.count('M')} bench threads read the tables; the template has one")
    out.append(f"T0 {len(t0)}")
    out.extend(t0)
    out.append(f"UDPS {len(udp_names)}")
    for name in udp_names:
        udef = m.udp_defs[name]
        table = udp_transition_table(udef)
        out.append(f"{udef['nports']} {len(table)}")
        out.append("".join(str(v) for v in table))
    labels = {}
    for i in new_id:
        labels[nodes[i]["label"]] = new_id[i]
    return "\n".join(out) + "\n", m, new_id
