"""Step-35 attachment for an L20-declared synchronous single-port SRAM."""
from pathlib import Path
import re

ATTACHED = "dft__mbist__attached"
PIN_ROLES = ("clk", "en", "we", "addr", "din", "mask", "dout")
SIGNAL_ROLES = ("mode", "rst_n", "start", "done", "fail")
ATTACHMENT_FIELDS = {"instance", "master", "depth", "pins", "interface", "signals", "algorithm"}


def _refuse(message):
    from librelane.steps import StepError

    raise StepError(f"MBIST invalid L20 bist_mbist: {message}")


def _names(entry, key, roles):
    table = entry.get(key)
    if not isinstance(table, dict) or set(table) != set(roles) or not all(
            isinstance(name, str) and name.strip() for name in table.values()):
        _refuse(f"requires named {key}: {', '.join(roles)}")
    if len(set(table.values())) != len(table):
        _refuse(f"has aliased {key}")
    return table


def _is_request(entry):
    return isinstance(entry, dict) and (
        entry.get("kind") == "memory_test" or bool(ATTACHMENT_FIELDS.intersection(entry)))


def _contains_request(value):
    pending = [value]
    while pending:
        item = pending.pop()
        if _is_request(item):
            return True
        if isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return False


def declared_memories(l20):
    """Absent/empty or inventory only -> off; explicit intent -> validate or refuse.

    A tag or any attachment key is sufficient to request work, even if nested
    in a malformed wrapper. Never unwrap a request to attach it.
    """
    entries = (l20 or {}).get("bist_mbist")
    if not _contains_request(entries):
        return []
    if (not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries)
            or any(_contains_request(value) for entry in entries for value in entry.values())):
        _refuse("expected a list of typed entries, without nested attachment requests")
    memories = []
    for entry in entries:
        if not _is_request(entry):
            continue
        if entry.get("kind") != "memory_test":
            _refuse("expected kind memory_test for a memory declaration")
        missing = ATTACHMENT_FIELDS - entry.keys()
        if missing:
            _refuse("missing attachment fields: " + ", ".join(sorted(missing)))
        if not all(isinstance(entry[key], str) and entry[key].strip() for key in ("instance", "master")):
            _refuse("requires an instance and a macro master")
        if entry["interface"] != "sync_1rw_active_high_bit_mask" or entry["algorithm"] != "march_c_minus":
            _refuse("unsupported algorithm or interface")
        if type(entry["depth"]) is not int or entry["depth"] <= 0:
            _refuse("requires a positive integer depth")
        _names(entry, "pins", PIN_ROLES)
        _names(entry, "signals", SIGNAL_ROLES)
        memories.append(entry)
    return memories


def measurements(project, *, config, metrics):
    """Surface the coverage gap only when native attachment actually succeeded."""
    if metrics.get(ATTACHED):
        yield {"metric": "mbist_fault_coverage", "source": {"file": "programs/flow_mbist.py"},
               "missing": "attached; March run on the real macro not performed in the flow"}


def _question(message):
    from librelane.steps import StepException

    raise StepException(f"NOT_MEASURED: MBIST {message}")


def _attachment(block, entry):
    name, master = entry["instance"], entry["master"]
    macro = block.findInst(name)
    if macro is None or not macro.getMaster().isBlock() or macro.getMaster().getName() != master:
        _question(f"cannot find macro {name} of master {master} in the design")
    pins, controls = entry["pins"], entry["signals"]
    bindings = {}
    for role, net_name in controls.items():
        net = block.findNet(net_name)
        if net is None or net.getSigType() not in ("SIGNAL", "CLOCK"):
            _question(f"signal {net_name} for {name} is not a design signal net")
        drivers = sum(t.getIoType() in ("INPUT", "INOUT") for t in net.getBTerms()) + sum(
            t.getMTerm().getIoType() in ("OUTPUT", "INOUT") for t in net.getITerms())
        if drivers != (0 if role in ("done", "fail") else 1):
            _question(f"signal {net_name} for {name} does not have the required driver ownership")
        bindings[role, 0] = net

    terminals = set()

    def pin(role, index=None):
        label = pins[role] + (f"[{index}]" if index is not None else "")
        terminal = macro.findITerm(label)
        direction = "OUTPUT" if role == "dout" else "INPUT"
        if terminal is None or terminal.getMTerm().getIoType() != direction or terminal.getNet() is None:
            _question(f"needs a connected {direction.lower()} {name}/{label}")
        actual = terminal.getMTerm().getName()
        if actual in terminals:
            _refuse(f"multiple roles resolve to {name}/{actual}")
        terminals.add(actual)
        return terminal

    def bus(role):
        pattern = re.compile(re.escape(pins[role]) + r"\[(\d+)\]")
        indices = sorted(int(m[1]) for t in macro.getITerms()
                         if (m := pattern.fullmatch(t.getMTerm().getName())))
        if not indices or indices != list(range(len(indices))):
            _question(f"needs a contiguous zero-based bus {name}/{pins[role]}")
        return [pin(role, index) for index in indices]

    addr, din, mask, dout = map(bus, ("addr", "din", "mask", "dout"))
    if entry["depth"] != 2 ** len(addr) or len(din) != len(mask) or len(din) != len(dout):
        _question(f"geometry for {name} must match full address space and data/mask/read buses")
    bindings["clk", 0] = pin("clk").getNet()
    bindings.update({("mb_dout", bit): t.getNet() for bit, t in enumerate(dout)})
    if any(bindings[role, 0] == bindings["clk", 0] for role in controls):
        _question(f"control signals for {name} must not alias the SRAM clock")
    return bindings, {"en": [pin("en")], "we": [pin("we")], "addr": addr, "din": din, "mask": mask}


def attach(step, state, entries):
    """Map each March controller and splice its muxes onto the existing SRAM pins."""
    import odb
    from librelane.state import DesignFormat, State
    from mbist_wrapper_gen import emit_controller
    from flow_dft_steps import _block, _BoundaryViews, _merge, _synthesize

    database, block = _block(state[DesignFormat.ODB])
    create_net = getattr(odb.dbNet, "create", None) or odb.dbNet_create
    folder = Path(step.step_dir) / "mbist"
    folder.mkdir(exist_ok=True)
    seen = set()
    for index, entry in enumerate(entries):
        bindings, functional = _attachment(block, entry)
        if entry["instance"] in seen:
            _question(f"has multiple declarations for {entry['instance']}")
        seen.add(entry["instance"])
        top = f"vibeic_mbist_{index}"
        prefix = top + "_"
        if any(n.getName().startswith(prefix) for n in block.getNets()) or any(
                i.getName().startswith(prefix) for i in block.getInsts()):
            _question(f"cannot use occupied name prefix {prefix}")
        source = folder / f"{top}.v"
        source.write_text(emit_controller(top, len(functional["din"]), len(functional["addr"])))
        module = _synthesize(step, folder, source, top)
        for role, terminals in functional.items():
            for bit, terminal in enumerate(terminals):
                bindings[f"func_{role}", bit] = terminal.getNet()
                new_net = create_net(block, f"{prefix}ram_{role}_{bit}")
                terminal.disconnect()
                terminal.connect(new_net)
                bindings[f"ram_{role}", bit] = new_net
        _merge(block, module, bindings, prefix)
    merged = folder / "merged.odb"
    odb.write_db(database, str(merged))
    views = _BoundaryViews(step.config, State(state, overrides={DesignFormat.ODB: Path(merged)})).start(
        toolbox=step.toolbox, step_dir=str(folder / "views"))
    return {key: views[key] for key in _BoundaryViews.outputs}
