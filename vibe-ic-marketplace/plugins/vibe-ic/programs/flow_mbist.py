"""Step-35 attachment for an L20-declared synchronous single-port SRAM."""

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


def declared_memories(l20):
    """Absent/empty or inventory only -> off; explicit intent -> validate or refuse.

    A tag or any attachment key is sufficient to request work, even if its
    value is missing or invalid. Only a list may carry attachment requests.
    """
    entries = (l20 or {}).get("bist_mbist")
    if not isinstance(entries, list):
        if _is_request(entries):
            _refuse("expected a list of typed entries")
        return []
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
