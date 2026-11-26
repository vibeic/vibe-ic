from __future__ import annotations

import hashlib
import json
import shutil

import pytest

from flow_native_adapters import Commands
from flow_native_verification import eqy, eqy_partitions
from librelane_eqy import failed_partition_merges


@pytest.mark.parametrize("damaged_file, contents", [
    ("partition.list", ""),
    ("partition.list", "unit result : y\n"),
    ("partition.list", "unit result : y\nother foreign : p\n"),
    ("partition.list", "unit result : y\nunit producer : p\nother producer : p\n"),
    ("partitions/producer.json", None),
    ("partitions/producer.json", ""),
    ("partitions/producer.json", '{"partition":'),
    ("partitions/producer.json", '{"partition":{"name":"foreign","inbits":{},"outbits":{"p":[0]}}}'),
    ("partitions/producer.json", '{"partition":{"name":"producer","outbits":{"p":[0]}}}'),
    ("partitions/producer.json", '{"partition":{"name":"producer","inbits":{},"outbits":{"p":[NaN]}}}'),
    ("partitions/producer.json", '{"partition":{"name":"producer","inbits":{},"outbits":{"p":[0,0]}}}'),
    ("partitions/producer.json", '{"partition":{"name":"producer","inbits":{},"outbits":{"p":[3],"p":[0]}}}'),
])
def test_unusable_native_partition_metadata_keeps_disproof(tmp_path, damaged_file, contents):
    listing = tmp_path / "partition.list"
    listing.write_text("unit result : y\nunit producer : p\n")
    partitions = tmp_path / "partitions"
    partitions.mkdir()
    for name, inputs, outputs in (("result", {"p": [0]}, {"y": [0]}),
                                  ("producer", {}, {"p": [0]})):
        (partitions / f"{name}.json").write_text(json.dumps({
            "partition": {"name": name, "inbits": inputs, "outbits": outputs},
        }))
        status = tmp_path / "strategies" / name / "sat" / "status"
        status.parent.mkdir(parents=True)
        status.write_text("FAIL\n" if name == "result" else "PASS\n")

    assert "merge /^y$/ /^p$/" in failed_partition_merges(tmp_path)

    damaged = tmp_path / damaged_file
    if contents is None:
        damaged.unlink()
    else:
        damaged.write_text(contents)
    assert eqy_partitions(tmp_path)[:2] == ("FAIL", 1)
    assert failed_partition_merges(tmp_path) == ""


def _proof(project, gold_text, gate_text, *, slang, pads=False):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    gold, gate, cells = [project / name for name in ("gold.v", "gate.v", "cells.lib")]
    gold.write_text(gold_text)
    gate.write_text(gate_text)
    cells.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)],
              "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(cells)]},
              "USE_SLANG": slang}
    inputs = [gold, gate, cells]
    if pads:
        model = project / "pads.v"
        model.write_text("(* blackbox *) module INPAD(input PAD,output Y);endmodule\n")
        config["PAD_VERILOG_MODELS"] = [str(model)]
        inputs.append(model)
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}
    directory = project / "native"
    directory.mkdir()
    result = eqy(project, directory, {}, Commands(directory),
                 state={"nl": str(gate)}, config=config)
    after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}
    (project / "source-inputs.json").write_text(json.dumps({"before": before, "after": after}, indent=2))
    (project / "native-result.json").write_text(json.dumps(result, indent=2, default=str))
    assert before == after
    return result, directory


def _assert_native_result(result, directory, different):
    rows = {row["name"]: row for row in result["native_steps"]}
    core = rows.get("Yosys.EQY.Core", rows.get("Yosys.EQY", {}))
    errors = [line[:240] for path in directory.glob("command_*.log")
              for line in path.read_text(errors="replace").splitlines() if line.startswith("ERROR:")]
    assert core.get("status") == ("FAIL" if different else "PASS"), {
        "core": core, "detail": result["detail"], "native_errors": errors}
    assert core.get("exit_code") == (2 if different else 0), core
    if different:
        assert result["metrics"].get("unproved_equivalence", -1) > 0
    else:
        assert result["metrics"].get("unproved_equivalence") == 0
    listing = directory / "scratch/partition.list"
    assert listing.is_file()
    names = [line.partition(":")[0].split()[1] for line in listing.read_text().splitlines() if line.strip()]
    status_names = {p.parent.parent.name for p in (directory / "scratch/strategies").glob("*/*/status")}
    assert names and len(names) == len(set(names)) and set(names) == status_names
    assert eqy_partitions(directory / "scratch")[0] == ("FAIL" if different else "PASS")
    if "Yosys.Wrapper" in rows:
        assert rows["Yosys.Wrapper"]["status"] == "PASS", result


@pytest.mark.parametrize("slang", [False, True], ids=["yosys", "slang"])
@pytest.mark.parametrize("different", [False, True], ids=["equivalent", "wrong-logic"])
@pytest.mark.parametrize("literal", ["signal", "signal/part", "signal/[x].*+$|()"],
                         ids=["ordinary", "slash", "slash-metacharacters"])
@pytest.mark.parametrize("position", ["noamend", "amend", "group"])
def test_native_eqy_preserves_literal_names_in_generated_rules(tmp_path, slang, different, literal, position):
    name = "\\" + literal + " "
    pad = "wire padded;\nINPAD pad(.PAD(pad_only),.Y(padded));\n"
    operator = "|" if different else "&"
    if position == "noamend":
        header = f"module unit(input {name},b,pad_only,output y);\n" + pad
        gold = header + f"assign y={name}&b;endmodule\n"
        gate = header + f"assign y={name}{operator}b;endmodule\n"
    elif position == "amend":
        header = "module unit(input clk,a,b,pad_only,output reg y);\n" + pad
        header += f"wire {name};initial y=0;\n"
        gold = header + f"assign {name}=a&b;always @(posedge clk) y<={name};endmodule\n"
        gate = header + f"assign {name}=a{operator}b;always @(posedge clk) y<={name};endmodule\n"
    else:
        header = "module unit(input [1:0] a,b,input pad_only,output [1:0] y);\n" + pad
        header += f"wire [1:0] {name};\n"
        gold = header + f"assign {name}=a&b;assign y={name};endmodule\n"
        gate = header + f"assign {name}=a{operator}b;assign y={name};endmodule\n"
    decoy = literal.replace("/", r"\x2f") if "/" in literal else None
    if decoy:
        width = "[1:0] " if position == "group" else ""
        expression = f"{name}^b" if position == "noamend" else "a^b"
        addition = f"wire {width}\\{decoy} ;assign \\{decoy} ={expression};assign monitor=\\{decoy} ;"
        gold = gold.replace(");\n", f",output {width}monitor);\n", 1).replace("endmodule", addition + "endmodule")
        gate = gate.replace(");\n", f",output {width}monitor);\n", 1).replace("endmodule", addition + "endmodule")
    result, directory = _proof(tmp_path, gold, gate, slang=slang, pads=True)
    script = (directory / "equivalence.eqy").read_text()
    assert "\n" + position + " /" in script
    for side in ("gold", "gate"):
        module = json.loads((directory / "core" / (side + ".json")).read_text())["modules"]["unit"]
        assert literal in module["netnames"]
        if decoy:
            assert decoy in module["netnames"]
            assert module["netnames"][literal]["bits"] != module["netnames"][decoy]["bits"]
    _assert_native_result(result, directory, different)


@pytest.mark.parametrize("slang", [False, True], ids=["yosys", "slang"])
@pytest.mark.parametrize("different", [False, True], ids=["equivalent", "wrong-logic"])
@pytest.mark.parametrize("literal", ["qualifier", "qualifier/path"], ids=["ordinary", "slash"])
def test_native_eqy_refinement_selects_literal_failed_cones(tmp_path, slang, different, literal):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L8_CLOCK_RESET.json").write_text(json.dumps({"fields": {
        "clocks": [{"name": "clk", "edge": "posedge"}],
        "resets": [{"name": "rst_n", "polarity": "active_low"}]}}))
    name = "\\" + literal + " "
    header = ("module unit(input clk,rst_n,data,other_data,output result,independent);\n"
              f"wire {name}=rst_n & data;reg q;reg [2:0] other;\n"
              "always @(posedge clk) if(!rst_n) other<=0;else other<={other[1:0],other_data};\n"
              f"assign result=q ^ {name};assign independent=other[2];\n")
    gold = header + f"always @(posedge clk) if(!rst_n) q<=0;else q<={name};endmodule\n"
    gate = header + f"always @(posedge clk) q<={'~' if different else ''}{name};endmodule\n"
    result, directory = _proof(tmp_path, gold, gate, slang=slang)
    _assert_native_result(result, directory, different)
    if not different:
        initial = [p for p in directory.glob("scratch*") if p.is_dir() and p.name != "scratch"
                   and eqy_partitions(p)[0] == "FAIL"]
        assert initial
        assert any(p for scratch in initial for p in (scratch / "strategies").glob("*/sat/trace.vcd"))
