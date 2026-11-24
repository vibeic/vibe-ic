"""Conservative SDF timing-limit preparation for GF180 split timing checks."""

from bisect import bisect_right
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
import json
import math
import re


# Keep offsets into the original SDF: SDF identifiers can contain escaped
# delimiters, and comments or quoted strings may contain apparent SDF records.
_TOKEN = re.compile(
    r'(?P<comment>//[^\n]*|/\*[\s\S]*?\*/)|(?P<quote>"(?:\\.|[^"\\])*")'
    r'|(?P<open>\()|(?P<close>\))|(?P<atom>(?:\\.|[^\s()"\\])+)|(?P<space>\s+)'
)
_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?")
_SPLIT = {"SETUP": 2, "HOLD": 2, "RECOVERY": 2, "REMOVAL": 2, "WIDTH": 1, "PERIOD": 1}


@dataclass
class _Item:
    start: int
    end: int
    children: list | None


def _parse(text):
    stack = [[]]
    spans = []
    offset = 0
    while offset < len(text):
        match = _TOKEN.match(text, offset)
        if not match or text.startswith("/*", offset) and match.lastgroup != "comment":
            raise ValueError(f"Invalid SDF token at offset {offset}")
        kind = match.lastgroup
        if kind == "open":
            stack.append([])
            spans.append(offset)
        elif kind == "close":
            if not spans:
                raise ValueError("Unexpected closing parenthesis in SDF")
            item = _Item(spans.pop(), match.end(), stack.pop())
            stack[-1].append(item)
        elif kind not in {"space", "comment"}:
            stack[-1].append(_Item(offset, match.end(), None))
        offset = match.end()
    if spans or len(stack[0]) != 1:
        raise ValueError("SDF must contain one complete DELAYFILE")
    return stack[0][0]


def _text(source, item):
    return source[item.start:item.end]


def _kind(source, item):
    return _text(source, item.children[0]) if item.children else ""


def check_sdf_operating_point(source, corner, sta_log):
    """Compare optional SDF PVT headers against the producer's first Liberty."""
    root = _parse(source)
    fields = {}
    for item in root.children or ():
        kind = _kind(source, item)
        if kind not in {"PROCESS", "VOLTAGE", "TEMPERATURE"}:
            continue
        if kind in fields or len(item.children) != 2 or item.children[1].children is not None:
            raise ValueError(f"Malformed or duplicate SDF {kind} header")
        values = _text(source, item.children[1]).strip('"').split(":")
        present = [value for value in values if value]
        if (len(values) not in {1, 3} or not present
                or any(not _NUMBER.fullmatch(value) or not math.isfinite(float(value)) for value in present)):
            raise ValueError(f"Invalid SDF {kind} operating condition")
        fields[kind] = [Decimal(value) for value in present]
    if not fields:
        return

    import gzip
    from pathlib import Path

    pattern = rf"^Reading cell library for the '{re.escape(corner)}' corner at '([^'\n]+)'"
    match = re.search(pattern, sta_log.read_text(), re.M)
    if not match:
        raise ValueError(f"OpenSTA did not name the Liberty for corner {corner!r}")
    library_path = Path(match[1])
    opener = gzip.open if library_path.suffix == ".gz" else open
    with opener(library_path, "rt") as stream:
        header = []
        for line in stream:
            if re.match(r"\s*cell\s*\(", line):
                break
            header.append(line)
    text = re.sub(r"/\*[\s\S]*?\*/|//[^\n]*", "", "".join(header))
    defaults = re.findall(r'\bdefault_operating_conditions\s*:\s*"?([^";\s]+)"?\s*;', text)
    if len(defaults) != 1:
        raise ValueError(f"Liberty has no unique default operating point for {corner!r}")
    name = re.escape(defaults[0])
    conditions = re.findall(rf'\boperating_conditions\s*\(\s*"?{name}"?\s*\)\s*\{{([^{{}}]*)\}}', text)
    if len(conditions) != 1:
        raise ValueError(f"Liberty has no unique operating point {defaults[0]!r}")
    for kind, values in fields.items():
        found = re.findall(rf"\b{kind.lower()}\s*:\s*({_NUMBER.pattern})\s*;", conditions[0])
        if len(found) != 1 or not math.isfinite(float(found[0])):
            raise ValueError(f"Liberty does not report a unique {kind} for {corner!r}")
        # OpenSTA writes the operating point with three decimal places.
        if any(value != Decimal(f"{float(found[0]):.3f}") for value in values):
            raise ValueError(f"SDF {kind} contradicts Liberty for corner {corner!r}")


def _records(source, design, family, *, allow_foreign=False):
    root = _parse(source)
    if _kind(source, root) != "DELAYFILE":
        raise ValueError("Missing SDF DELAYFILE")
    headers = [item for item in root.children if _kind(source, item) == "DESIGN"]
    if len(headers) != 1 or len(headers[0].children) != 2 or (
        _text(source, headers[0].children[1]) != json.dumps(design)
    ):
        raise ValueError(f"SDF DESIGN does not match {design!r}")
    seen = set()
    instance_types = {}
    for cell in root.children:
        if _kind(source, cell) != "CELL":
            continue
        for section in cell.children:
            if _kind(source, section) != "TIMINGCHECK":
                continue
            fields = {
                field: [item for item in cell.children if _kind(source, item) == field]
                for field in ("INSTANCE", "CELLTYPE")
            }
            if any(len(items) != 1 or len(items[0].children) != 2 for items in fields.values()):
                raise ValueError("Timing CELL needs a unique CELLTYPE and concrete INSTANCE")
            instance_item, celltype_item = (fields[field][0].children[1]
                                            for field in ("INSTANCE", "CELLTYPE"))
            instance, celltype = _text(source, instance_item), _text(source, celltype_item)
            if allow_foreign and not celltype.startswith(f'"{family}__'):
                for item in section.children[1:]:
                    if _kind(source, item) in {"SETUP", "HOLD", "RECOVERY", "REMOVAL"}:
                        limit = _text(source, item.children[-1])
                        tokens = [part.strip() for part in limit[1:-1].split(":")]
                        if any(_NUMBER.fullmatch(token) and Decimal(token) < 0 for token in tokens):
                            raise ValueError(f"Negative standalone timing limit in non-GF180 cell {instance}: {celltype}")
                continue
            if (
                instance_item.children is not None or instance.startswith('"') or instance == "*"
                or not celltype.startswith(f'"{family}__') or not celltype.endswith('"')
            ):
                raise ValueError(f"Unqualified split timing model for {instance}: {celltype}")
            if instance_types.setdefault(instance, celltype) != celltype:
                raise ValueError(f"Inconsistent CELLTYPE for timing instance {instance}")
            if len(section.children) == 1:
                raise ValueError(f"Empty TIMINGCHECK at {instance}")
            for item in section.children[1:]:
                kind = _kind(source, item)
                if kind not in _SPLIT or len(item.children) != _SPLIT[kind] + 2:
                    raise ValueError(f"Unsupported GF180 timing check at {instance}: {kind}")
                events = item.children[1:-1]
                identity = (instance, celltype, kind, tuple(_text(source, event) for event in events))
                key = (*identity[:3], tuple(
                    tuple(match[0] for match in _TOKEN.finditer(event)
                          if match.lastgroup not in {"space", "comment"})
                    for event in identity[3]
                ))
                if key in seen:
                    raise ValueError(f"Duplicate timing check: {identity}")
                seen.add(key)
                yield identity, item, item.children[-1]


def normalize_gf180_sdf(source, *, design, family, corner, allow_foreign=False):
    """Return the prepared bytes as text and its per-component change ledger.

    This verifies lossless editing. The simulator transcript must independently
    establish annotation of the compiled checks for the deciding run.
    """
    if not design or not family.startswith("gf180mcu_fd_sc_") or not corner:
        raise ValueError("Path A requires explicit GF180 design, model family and corner")
    original = list(_records(source, design, family, allow_foreign=allow_foreign))
    if not original:
        raise ValueError("SDF contains no timing checks")
    newlines = [match.start() for match in re.finditer("\n", source)]
    changes = []
    edits = []
    checked = []
    for (instance, celltype, kind, events), item, limit in original:
        if limit.children is None:
            raise ValueError(f"Missing parenthesized timing limit at {instance}")
        raw = _text(source, limit)
        components = raw[1:-1].split(":")
        if len(components) not in (1, 3) or not any(part.strip() for part in components):
            raise ValueError(f"Invalid timing limit at {instance}: {raw}")
        line = bisect_right(newlines, item.start) + 1
        checked.append({"line": line, "instance": instance, "celltype": celltype[1:-1],
                        "kind": kind, "events": events, "source": _text(source, item)})
        point = limit.start + 1
        for index, component in enumerate(components):
            token = component.strip()
            if token:
                if not _NUMBER.fullmatch(token) or not math.isfinite(float(token)):
                    raise ValueError(f"Invalid timing limit at {instance}: {raw}")
                if kind not in {"WIDTH", "PERIOD"} and Decimal(token) < 0:
                    start = point + len(component) - len(component.lstrip())
                    edits.append((start, start + len(token), token))
                    changes.append({**{key: value for key, value in checked[-1].items() if key != "source"},
                                    "component": index, "original": raw,
                                    "value": token, "corner": corner})
            point += len(component) + 1

    output = []
    cursor = 0
    for start, stop, _ in edits:
        output.extend((source[cursor:start], "0"))
        cursor = stop
    output.append(source[cursor:])
    normalized = "".join(output)

    # Reparse the delivered form and invert the edit at each recorded position.
    # This checks the ledger against the bytes, including untouched SDF records.
    after = list(_records(normalized, design, family, allow_foreign=allow_foreign))
    if [identity for identity, _, _ in after] != [identity for identity, _, _ in original]:
        raise ValueError("Path A changed the timing-check inventory")
    differences = []
    for before, updated in zip(original, after):
        old_values = _text(source, before[2])[1:-1].split(":")
        new_values = _text(normalized, updated[2])[1:-1].split(":")
        if len(old_values) != len(new_values):
            raise ValueError("Path A changed the timing check's component count")
        for index, (old, new) in enumerate(zip(old_values, new_values)):
            if old != new:
                line = bisect_right(newlines, before[1].start) + 1
                differences.append((line, before[0][2], index, old.strip(), new.strip()))
    if differences != [(row["line"], row["kind"], row["component"], row["value"], "0") for row in changes]:
        raise ValueError("Path A change ledger does not match the edited limits")
    restored = []
    cursor = delta = 0
    for start, stop, value in edits:
        position = start - delta
        if normalized[position:position + 1] != "0":
            raise ValueError("Path A replacement was not written")
        restored.extend((normalized[cursor:position], value))
        cursor = position + 1
        delta += stop - start - 1
    restored.append(normalized[cursor:])
    if "".join(restored) != source or len(changes) != len(edits):
        raise ValueError("Path A ledger does not account for every changed byte")
    return normalized, {
        "design": design, "family": family, "corner": corner, "timing_checks": checked, "changes": changes,
        "original_sha256": sha256(source.encode()).hexdigest(),
        "normalized_sha256": sha256(normalized.encode()).hexdigest(),
    }


_NATIVE_SPLIT = re.compile(
    r"^SDF ERROR: (.+?\.sdf):(\d+): negative (SETUP|HOLD|RECOVERY|REMOVAL) limit "
    r"on standalone \3 in (.+); using zero\.$", re.M
)
_NATIVE_CENSUS = re.compile(r"TCHK SUMMARY: built=(\d+) executed=(\d+) retained=(\d+)")


def native_timing_census(transcript):
    """Read the Icarus fork's end-of-run timing-check summary."""
    lines = [line for line in transcript.splitlines() if line.startswith("TCHK SUMMARY")]
    match = _NATIVE_CENSUS.fullmatch(lines[0]) if len(lines) == 1 else None
    if not match:
        raise ValueError("Icarus did not publish one complete TCHK SUMMARY")
    built, executed, retained = map(int, match.groups())
    if not built or executed > built or retained > built:
        raise ValueError("Icarus reported an invalid TCHK SUMMARY population")
    return built, executed, retained


def split_binding_probe(source, ledger, mtm):
    """Expose every edited arc to the native signed-limit diagnostic.

    When only an unselected component changed, put that negative value in
    the probe's selected slot too. This deck is never used for stimulus.
    """
    selected = {item["line"] for item in selected_changes(ledger, mtm)}
    additional = {item["line"]: item for item in ledger["changes"] if item["line"] not in selected}
    if not additional:
        return source, []
    newlines = [match.start() for match in re.finditer("\n", source)]
    edits = []
    for _, item, limit in _records(source, ledger["design"], ledger["family"], allow_foreign=True):
        line = bisect_right(newlines, item.start) + 1
        if line in additional:
            original = _text(source, limit)
            replacement = _NUMBER.sub(additional[line]["value"], original)
            edits.append((limit.start, limit.end, replacement))
    if len(edits) != len(additional):
        raise ValueError("Cannot bind every unselected negative component to a probe arc")
    for start, end, replacement in reversed(edits):
        source = source[:start] + replacement + source[end:]
    return source, list(additional.values())


def selected_changes(ledger, mtm):
    component = {"MINIMUM": 0, "TYPICAL": 1, "MAXIMUM": 2}[mtm]
    changes = {}
    for item in ledger["changes"]:
        original = item["original"][1:-1].split(":")
        if len(original) == 1 or item["component"] == component or not original[component].strip():
            changes.setdefault((item["line"], item["kind"], item["instance"]), item)
    return list(changes.values())


_VIOLATION = re.compile(
    r"Timing violation: \$(setup|hold|recovery|removal) at (\S+) \(module units\), "
    r"interval=(\S+) limit=(\S+), .+, scope=(\S+)(?: \(notifier off\))?"
)
_PEER = {"SETUP": "HOLD", "HOLD": "SETUP", "RECOVERY": "REMOVAL", "REMOVAL": "RECOVERY"}


def _native_instance(instance):
    return re.sub(r"\\(.)", r"\1", re.sub(r"(?<!\\)/", ".", instance))


def _selected_limit(source, mtm):
    parts = source[1:-1].split(":")
    index = {"MINIMUM": 0, "TYPICAL": 1, "MAXIMUM": 2}[mtm]
    return Decimal(parts[0] if len(parts) == 1 else parts[index].strip()
                   or next(part for part in parts if part.strip()))


def timing_violation_dispositions(transcript, mtm, inventory):
    """Associate native violations with the zeroed companion of the same arc."""
    from collections import defaultdict

    changes_by_arc = {}
    for item in selected_changes(inventory, mtm):
        changes_by_arc[item["instance"], item["kind"], item["events"]] = item
    rows_by_scope = defaultdict(list)
    for item in inventory["timing_checks"]:
        rows_by_scope[_native_instance(item["instance"]), item["kind"]].append(item)

    results = []
    for line in transcript.splitlines():
        if not line.startswith("Timing violation:"):
            continue
        result = {"native": line, "disposition": "sidecar arc not determined"}
        match = _VIOLATION.fullmatch(line)
        # Even an older simulator without event times exposes its scope and kind.
        scope = re.search(r", scope=(\S+)", line)
        kind_match = re.match(r"Timing violation: \$(setup|hold|recovery|removal)\b", line)
        if scope and kind_match:
            kind = kind_match[1].upper()
            options = [item for (instance, check_kind), items in rows_by_scope.items()
                       if check_kind == kind and scope[1].endswith("." + instance) for item in items]
            has_times = match and all(_NUMBER.fullmatch(value) for value in match.groups()[1:4])
            if has_times:
                # The annotator and the violation both report native module units.
                # A uniquely matching arc supplies the exact power-of-ten conversion.
                options = [item for item in options
                           if _limit_scale(item, mtm, Decimal(match[4])) is not None]
            peers = [changes_by_arc.get((item["instance"], _PEER[kind], item["events"]))
                     for item in options]
            if peers and all(peer is None for peer in peers):
                result["disposition"] = "original-window violation (arc absent from sidecar)"
            elif len(peers) == 1 and peers[0] is not None:
                peer = peers[0]
                result.update(sidecar_arc=peer, disposition="zeroed arc, window not determined")
                if has_times:
                    scale = _limit_scale(options[0], mtm, Decimal(match[4]))
                    distance = Decimal(match[3])
                    if scale is not None and distance.is_finite() and distance >= 0:
                        removed = -_selected_limit(peer["original"], mtm) * scale
                        result["disposition"] = ("original-window violation" if distance >= removed
                                                 else "added-window violation, check endpoint timing margin")
        elif re.match(r"Timing violation: \$(width|period)\b", line):
            result["disposition"] = "original-window violation (arc absent from sidecar)"
        results.append(result)
    return results


def _limit_scale(item, mtm, native_limit):
    # The final parenthesized expression is the original SDF limit triple.
    limit = re.search(r"(\([^()]*\))\s*\)$", item["source"])
    source_limit = _selected_limit(limit[1], mtm) if limit else None
    if not source_limit or not native_limit.is_finite() or native_limit <= 0:
        return None
    scale = (native_limit / source_limit).normalize()
    return scale if scale.as_tuple().digits == (1,) else None


def verify_native_split_bindings(transcript, path, mtm, ledger, *, scope_root, additional=()):
    """Match the signed deck's native standalone updates on the actual elaboration."""
    planned = {(item["line"], item["kind"], item["instance"])
               for item in (*selected_changes(ledger, mtm), *additional)}
    observed = []
    for deck, line, kind, scope in _NATIVE_SPLIT.findall(transcript):
        if deck != str(path):
            raise ValueError(f"Icarus reported a signed check from another deck: {deck}")
        matches = [item for item in planned if item[:2] == (int(line), kind)
                   and scope == scope_root + "." + _native_instance(item[2])]
        if len(matches) != 1:
            raise ValueError(f"Icarus did not uniquely bind {kind} at {path}:{line} in {scope}")
        observed.append(matches[0])
    missing = planned - set(observed)
    if missing or len(observed) != len(planned):
        raise ValueError(f"Missing or duplicated native standalone bindings: {sorted(missing)}")
    remaining = _NATIVE_SPLIT.sub("", transcript)
    if re.search(r"^SDF (?:ERROR|WARNING):", remaining, re.M):
        raise ValueError("Icarus reported an additional SDF error or warning on the signed deck")
