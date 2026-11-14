import json
from pathlib import Path
import re

from verilator_coverage_measure import COVERAGE_LINE_RE


def _nodes(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _nodes(child)
    elif isinstance(value, list):
        for child in value:
            yield from _nodes(child)


def _one(value):
    return value[0] if isinstance(value, list) and len(value) == 1 else {}


def _variable(node):
    while node.get("type") in {"EXTEND", "EXTENDS", "SFORMATARG"}:
        node = _one(node.get("exprp", node.get("lhsp")))
    return node.get("varp") if node.get("type") == "VARREF" else None


def _constant(node, value):
    if node.get("type") != "CONST":
        return False
    match = re.fullmatch(r"[0-9]+'s?([hbd])([0-9a-fA-F]+)", node.get("name", ""))
    return bool(match and int(match[2], {"h": 16, "b": 2, "d": 10}[match[1]]) == value)


def _increment(node):
    target = _variable(_one(node.get("lhsp")))
    addition = _one(node.get("rhsp"))
    if (node.get("type") == "ASSIGN" and target and addition.get("type") == "ADD"
            and _variable(_one(addition.get("lhsp"))) == target
            and _constant(_one(addition.get("rhsp")), 1)):
        return target
    return None


def _statements(nodes):
    for node in nodes:
        if node.get("type") == "BEGIN":
            yield from _statements(node.get("stmtsp", []))
        else:
            yield node


def _error_variables(nodes):
    variables = set()
    for node in nodes:
        if node.get("type") != "SFORMATF":
            continue
        arguments = node.get("exprsp", [])
        formats = list(re.finditer(r"%(?:%|[-+ #0-9.]*[a-zA-Z])", node.get("name", "")))
        formats = [item for item in formats if item[0] != "%%"]
        if len(formats) != len(arguments):
            continue
        for item, argument in zip(formats, arguments):
            if re.search(r"(?:^|\s)errors=$", node["name"][:item.start()]):
                variable = _variable(argument)
                if variable:
                    variables.add(variable)
    return variables


def _action(nodes, errors):
    increments = []
    pure_display = {"DISPLAY", "SFORMATF", "SFORMATARG", "SCOPENAME", "VARREF",
                    "CONST", "EXTEND", "EXTENDS"}
    for node in _statements(nodes):
        kind = node.get("type")
        if kind == "STOP":
            return ("fatal", None, None) if node.get("isFatal") else None
        if kind == "COVERINC":
            continue
        if kind == "DISPLAY" and all(n.get("type") in pure_display for n in _nodes(node)):
            continue
        variable = _increment(node)
        if variable:
            increments.append((variable, node.get("addr")))
            continue
        return None
    if len(increments) == 1 and increments[0][0] in errors:
        return "counter", *increments[0]
    return None


def _measure(tree, meta, records, bench, top, exit_code):
    nodes = list(_nodes(tree))
    index = {node["addr"]: node for node in nodes if "addr" in node}
    modules = tree.get("modulesp", [])
    parents = [m for m in modules if m.get("name") == tree.get("resolvedTopModuleName")]
    if len(parents) != 1:
        return None
    parent = parents[0]
    bench_nodes = list(_nodes(parent))
    cells = [n for n in bench_nodes if n.get("type") == "CELL" and n.get("modName") == top]
    if len(cells) != 1:
        return None
    outputs = set()
    for pin in cells[0].get("pinsp", []):
        formal = index.get(pin.get("modVarp"), {})
        dtype = index.get(formal.get("dtypep"), {})
        actual = _one(pin.get("exprp"))
        if (formal.get("direction") == "OUTPUT" and dtype.get("type") == "BASICDTYPE"
                and dtype.get("range") in (None, "0:0") and actual.get("type") == "VARREF"):
            variable = index.get(actual.get("varp"), {})
            actual_type = index.get(variable.get("dtypep"), {})
            if (variable.get("type") == "VAR" and actual_type.get("type") == "BASICDTYPE"
                    and actual_type.get("range") in (None, "0:0")):
                outputs.add(actual["varp"])
    errors = _error_variables(bench_nodes)
    increments, observations, counted_errors = set(), [], set()
    used_points = set()

    def hits(statement, side):
        counters = []
        for node in _statements(statement.get(side, [])):
            if node.get("type") != "COVERINC":
                continue
            decl = index.get(node.get("declp"), {})
            if decl.get("type") == "COVEROTHERDECL" and decl.get("loc") == statement.get("loc"):
                counters.append(decl)
        if not counters:
            return None, False
        if len(counters) != 1:
            return None, True
        decl = counters[0]
        loc = re.match(r"([^,]+),([0-9]+):([0-9]+),", decl.get("loc", ""))
        if not loc:
            return None, True
        filename = meta.get("files", {}).get(loc[1], {}).get("filename")
        if filename != str(bench):
            return None, True
        page = decl.get("page", "")
        category = {"v_branch": "branch", "v_line": "line"}.get(page.split("/")[0])
        expected = {"f": filename, "l": loc[2], "n": str(int(loc[3]) + decl.get("offset", 0)),
                    "page": page, "t": category, "o": "if" if side == "thensp" else "else",
                    "h": parent["name"]}
        matches = [count for fields, count in records
                   if all(fields.get(k) == v for k, v in expected.items())
                   and fields.get("S") == decl.get("linescov")]
        key = tuple(sorted(expected.items()))
        if len(matches) != 1 or key in used_points:
            return None, True
        used_points.add(key)
        return matches[0], True

    for statement in bench_nodes:
        if statement.get("type") != "IF":
            continue
        condition = _one(statement.get("condp"))
        if condition.get("type") not in {"NEQCASE", "EQCASE", "NEQ", "EQ"}:
            continue
        left, right = _one(condition.get("lhsp")), _one(condition.get("rhsp"))
        if not ({_variable(left), _variable(right)} & outputs):
            continue
        if any(not _variable(operand) and operand.get("type") != "CONST" for operand in (left, right)):
            return None
        actions = [(side, action) for side in ("thensp", "elsesp")
                   if (action := _action(statement.get(side, []), errors))]
        if not actions:
            if any(node.get("type") not in {"ASSIGN", "COVERINC", "DISPLAY"}
                   for side in ("thensp", "elsesp") for node in _statements(statement.get(side, []))):
                return None
            continue
        if len(actions) != 1:
            return None
        side, (kind, variable, address) = actions[0]
        other = "elsesp" if side == "thensp" else "thensp"
        if any(node.get("type") != "COVERINC" for node in _statements(statement.get(other, []))):
            return None
        bad, bad_present = hits(statement, side)
        good, good_present = hits(statement, "elsesp" if side == "thensp" else "thensp")
        if good is None or not good_present:
            return None
        if kind == "fatal":
            if exit_code != 0 or good <= 0 or bad_present and bad != 0:
                return None
            bad = 0
        elif bad is None or not bad_present or bad + good <= 0:
            return None
        if variable:
            counted_errors.add(variable)
            increments.add(address)
        if kind == "fatal":
            increments.update(node.get("addr") for node in _statements(statement.get(side, []))
                              if _increment(node) in errors)
        observations.append(bad)
    if exit_code == 0:
        for node in bench_nodes:
            if node.get("type") == "IF":
                for side in ("thensp", "elsesp"):
                    action = _action(node.get(side, []), errors)
                    if action and action[0] == "fatal":
                        increments.update(n.get("addr") for n in _statements(node.get(side, []))
                                          if _increment(n) in errors)
    for variable in errors:
        initializers = []
        for node in bench_nodes:
            if node.get("type") == "INITIALSTATIC":
                initializers += [n.get("addr") for n in _nodes(node)
                                 if n.get("type") == "ASSIGN"
                                 and _variable(_one(n.get("lhsp"))) == variable
                                 and _constant(_one(n.get("rhsp")), 0)]
        if variable in counted_errors and len(initializers) != 1:
            return None
        if variable not in counted_errors:
            initializers = [n.get("addr") for n in bench_nodes if n.get("type") == "ASSIGN"
                            and _variable(_one(n.get("lhsp"))) == variable
                            and _constant(_one(n.get("rhsp")), 0)]
        permitted = increments | set(initializers)
        for node in bench_nodes:
            if node.get("type") == "VARREF" and node.get("varp") == variable and node.get("access") != "RD":
                if not any(n.get("addr") in permitted and node in list(_nodes(n.get("lhsp", [])))
                           for n in bench_nodes if n.get("type") == "ASSIGN"):
                    return None
    return sum(observations) if observations else None


def measure(build, data, bench, top, exit_code):
    trees = list(Path(build).glob("*_coverage.tree.json"))
    metas = list(Path(build).glob("*.tree.meta.json"))
    if len(trees) != 1 or len(metas) != 1:
        return None
    try:
        records = []
        for line in Path(data).read_text().splitlines():
            match = COVERAGE_LINE_RE.match(line)
            if match:
                fields = re.findall(r"\x01([^\x02]+)\x02([^\x01]*)", match[1])
                if len(dict(fields)) != len(fields):
                    return None
                records.append((dict(fields), int(match[2])))
        return _measure(json.loads(trees[0].read_text()), json.loads(metas[0].read_text()),
                        records, Path(bench), top, exit_code)
    except (OSError, ValueError, KeyError, TypeError):
        return None
