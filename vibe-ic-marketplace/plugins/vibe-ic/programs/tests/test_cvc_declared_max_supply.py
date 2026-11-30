"""CVC over-voltage at the declared maximum supply: same deck, same rating table, only rail voltages change."""
import gzip
import re
from time import ctime, time
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

import signoff_inputs


SENTENCE = ("the chip runs from one supply, VDD, for core and IO, at minimum 4.50 V, "
            "typical 5.00 V and maximum 5.50 V.")


def stated(monkeypatch, *sentences):
    citations = [{"document": "input/docs/signoff_requirements.md", "line": line, "text": text,
                  "value": {"value": value, "unit": "V"}}
                 for line, (text, values) in enumerate(sentences, 1) for value in values]
    record = {"status": "STATED", "value": [c["value"] for c in citations], "citations": citations}
    monkeypatch.setattr(signoff_inputs, "resolve",
                        lambda project, route: {"inputs": {"operating_supply_voltage_range": record}})


def answered(monkeypatch, value):
    monkeypatch.setattr(signoff_inputs, "resolve", lambda project, route: {"inputs": {
        "operating_supply_voltage_range": {"status": "ANSWERED", "value": value}}})


def test_the_named_rail_takes_its_own_explicit_maximum_with_its_citation(monkeypatch, tmp_path):
    stated(monkeypatch, (SENTENCE, [4.5, 5.0, 5.5]))
    maxima, record = signoff_inputs.declared_supply_maxima(tmp_path, {"VDD": 5.0})
    assert maxima == {"VDD": 5.5}
    assert record["rails"]["VDD"]["citation"]["line"] == 1


def test_a_rail_no_declaration_names_is_not_measured(monkeypatch, tmp_path):
    stated(monkeypatch, (SENTENCE, [4.5, 5.0, 5.5]))
    maxima, record = signoff_inputs.declared_supply_maxima(tmp_path, {"VDD": 5.0, "/VDD33": 3.3})
    assert maxima is None and "/VDD33: no declaration names this rail" in record["not_measured"]
    assert record["rails"]["VDD"]["declared_max_v"] == 5.5


def test_a_range_for_another_rail_is_never_applied_by_voltage(monkeypatch, tmp_path):
    stated(monkeypatch, ("IO_ONLY supply 4.5 V to 5.5 V", [4.5, 5.5]))
    maxima, record = signoff_inputs.declared_supply_maxima(tmp_path, {"CORE": 5.0})
    assert maxima is None and record["rails"]["CORE"]["not_measured"] == "no declaration names this rail"


def test_rails_at_the_same_nominal_keep_their_own_named_ranges(monkeypatch, tmp_path):
    stated(monkeypatch, ("VDD 4.5 V to 5.5 V; VDDIO 4.75 V to 5.25 V", [4.5, 5.5, 4.75, 5.25]))
    assert signoff_inputs.declared_supply_maxima(tmp_path, {"VDD": 5.0, "VDDIO": 5.0})[0] == {
        "VDD": 5.5, "VDDIO": 5.25}


def test_a_two_domain_answer_is_bound_per_rail_not_merged(monkeypatch, tmp_path):
    answered(monkeypatch, {"CORE": {"min": 1.60, "max": 1.98}, "IO": {"min": 3.00, "max": 3.63}})
    assert signoff_inputs.declared_supply_maxima(tmp_path, {"CORE": 1.8, "IO": 3.3})[0] == {
        "CORE": 1.98, "IO": 3.63}


def test_a_nominal_is_never_taken_as_the_maximum(monkeypatch, tmp_path):
    answered(monkeypatch, {"VDD": {"min": 4.5, "nominal": 5}})
    maxima, record = signoff_inputs.declared_supply_maxima(tmp_path, {"VDD": 5.0})
    assert maxima is None and record["rails"]["VDD"]["not_measured"] == "named without an explicit maximum"


def test_an_answer_that_names_no_rail_binds_nothing(monkeypatch, tmp_path):
    answered(monkeypatch, {"min": 4.5, "nominal": 5, "max": 5.5})
    maxima, record = signoff_inputs.declared_supply_maxima(tmp_path, {"VDD": 5.0})
    assert maxima is None and "VDD: no declaration names this rail" in record["not_measured"]


def test_an_answered_named_range_in_millivolts(monkeypatch, tmp_path):
    answered(monkeypatch, {"rail": "VPWR", "min": 1620, "max": 1980, "unit": "mV"})
    assert signoff_inputs.declared_supply_maxima(tmp_path, {"VPWR": 1.8})[0] == {"VPWR": 1.98}


def test_an_empty_rail_map_is_not_measured(monkeypatch, tmp_path):
    stated(monkeypatch, (SENTENCE, [4.5, 5.0, 5.5]))
    maxima, record = signoff_inputs.declared_supply_maxima(tmp_path, {})
    assert maxima is None and "declares no supply rail" in record["not_measured"]


def test_an_undeclared_supply_range_is_not_measured(monkeypatch, tmp_path):
    monkeypatch.setattr(signoff_inputs, "resolve", lambda project, route: {"inputs": {
        "operating_supply_voltage_range": {"status": "QUESTION", "question": "What supply?"}}})
    maxima, record = signoff_inputs.declared_supply_maxima(tmp_path, {"VDD": 5.0})
    assert maxima is None and record["not_measured"].startswith("operating_supply_voltage_range is not declared")


ERROR_BLOCK = """! Checking Vgs overvoltage errors

Overvoltage Error:Gate vs Source/Drain: Vgs=3.63
/MSEEDOV M nfet_03v3 w=1u l=0.28u (r=1960)
G: VDD
 Min: VDD@5500 r=0
 Sim: VDD@5500 r=0
 Max: VDD@5500 r=0
S: VSS
 Min: VSS@0 r=0
 Max: VSS@0 r=0

! Finished
"""


def test_overvoltage_blocks_name_the_instance_model_rating_and_voltages():
    pytest.importorskip("librelane")
    import flow_ic_checks
    [error] = flow_ic_checks.overvoltage_errors(ERROR_BLOCK)
    assert error["device"] == "/MSEEDOV" and error["model"] == "nfet_03v3"
    assert error["check"] == "Gate vs Source/Drain" and error["rating"] == "Vgs=3.63"
    assert error["terminals"]["G"] == {"net": "VDD", "min": "VDD@5500", "max": "VDD@5500"}


MODELS = {
    "rated": " Model> nfet_03v3       1 M->nmos       Parameters> Vth=0.63 Vds=3.63 Vgs=3.63 Vbg=3.63 R=L/W*7000\n",
    "unrated_resistor": " Model> ppolyf_u         1 R->resistor   Parameters> R=l/w*350\n",
    "unrated_transistor": " Model> nfet_xx         4 M->nmos       Parameters> Vth=0.6 R=L/W*7000\n",
}


def report(models, overvoltage=(0, 0, 0, 0), model_errors=0, leaks=0):
    vbg, vbs, vds, vgs = overvoltage
    return ("CVC: 1(1) instances, 3(3) nets, 2(2) devices.\nModelList> filename models\n" + models
            + "ModelList> end\n"
            f"CVC: Leaks:                 {leaks}\nCVC: Overvoltage-VBG:       {vbg}\n"
            f"CVC: Overvoltage-VBS:       {vbs}\nCVC: Overvoltage-VDS:       {vds}\n"
            f"CVC: Overvoltage-VGS:       {vgs}\n"
            + ("" if model_errors is None else f"CVC: Model errors:          {model_errors}\n")
            + f"CVC: Total:                 {sum(overvoltage) + (model_errors or 0) + leaks}\nCVC: End: now\n")



def write_native_outputs(config, report_path, text, errors="", *, stamp=None):
    from flow109_final_perc import _CVC_ELECTRICAL_CATEGORIES

    stamp = stamp or ctime()
    context = f"CVC: Error archive for {report_path} (process 123, start {stamp})"
    detail = (context + "\n\n! Switch shorts\n\n! Finished\n\n" + errors
              + "\n! Checking expected values:\n\n! Finished\n\nCVC: Error archive finished\n").encode()
    compressed = gzip.compress(detail)
    Path(f"{report_path}.error.gz").write_bytes(compressed)
    echoes = [f"{name} = '{value.strip(chr(39))}'" for line in config.splitlines()
              for name, sep, value in [line.partition(" = ")] if sep]
    population, *others = text.splitlines()
    models = [line for line in others if line.startswith((" Model>", "ModelList>"))]
    if models:
        [model_file] = re.findall(r"^CVC_MODEL_FILE = ([^\n]+)$", config, re.M)
        models = [f"ModelList> filename {model_file}" if line.startswith("ModelList> filename ")
                  else line for line in models]
        devices = sum(int(line.split()[2]) for line in models if line.startswith(" Model>"))
        population = re.sub(r"\d+\(\d+\) devices", f"{devices}({devices}) devices", population)
    counts = {name.strip(): int(value) for name, value in re.findall(r"^CVC: ([^:\n]+): +([0-9]+)$", text, re.M)}
    summary = [f"CVC: {name}: {counts.get(name, 0)}" for name in (*_CVC_ELECTRICAL_CATEGORIES, "Total")
               if name != "Model errors" or name in counts or not models]
    output = "\n".join([*echoes, f"CVC: Start: {stamp}", population, *models, "CVC: Error Counts",
                        *summary, context, f"CVC: Error archive gzip bytes: {len(compressed)}",
                        f"CVC: Error archive gzip CRC32: {zlib.crc32(detail)}",
                        f"CVC: End: {stamp}", ""])
    report_path.write_text(output)
    return output


def rerun(monkeypatch, tmp_path, text, errors="", returncode=0, corrupt=False, payload=None, change=None):
    import flow_ic_checks
    stated(monkeypatch, (SENTENCE, [4.5, 5.0, 5.5]))
    (tmp_path / "top.power").write_text("VSS power 0.0\nVDD power 5.0\n#define std_input min@VSS max@VDD\n")
    cvcrc = (f"CVC_MODEL_FILE = {tmp_path / 'models'}\nCVC_POWER_FILE = {tmp_path / 'top.power'}\n"
             f"CVC_REPORT_FILE = {tmp_path / 'report.rpt'}\nCVC_TOP = unit\nCVC_SOI = 'false'\n"
             f"CVC_NETLIST = {tmp_path / 'design.cdl'}\n")
    seen = []

    def run(argv):
        cfg = Path(argv[1]).read_text()
        seen.append(cfg)
        stdout = ""
        if returncode == 0:
            output = tmp_path / "report.declared_max.rpt"
            archive = Path(f"{output}.error.gz")
            stdout = write_native_outputs(cfg, output, text, errors)
            if payload is not None:
                archive.write_bytes(payload)
            elif corrupt:
                archive.write_bytes(b"not a gzip stream")
            if change:
                stdout = change(cfg, output, archive, stdout)
        return SimpleNamespace(returncode=returncode, stdout=stdout)

    metrics = flow_ic_checks.declared_max_supply_overvoltage(tmp_path, cvcrc, SimpleNamespace(run=run), tmp_path)
    return metrics, cvcrc, seen


def record(tmp_path):
    import json
    return json.loads((tmp_path / "cvc_declared_max_supply.json").read_text())


@pytest.mark.parametrize("damage", ["missing", "empty", "nan", "truncated", "duplicate", "stale", "foreign"])
@pytest.mark.parametrize("source", ["summary", "archive"])
def test_native_cvc_zero_requires_current_complete_outputs(tmp_path, damage, source):
    from flow109_final_perc import _cvc_zero_supported

    path = tmp_path / "report.rpt"
    cfg = (f"CVC_MODEL_FILE = {tmp_path / 'models'}\nCVC_POWER_FILE = {tmp_path / 'top.power'}\n"
           f"CVC_REPORT_FILE = {path}\nCVC_TOP = unit\nCVC_SOI = 'false'\n"
           f"CVC_NETLIST = {tmp_path / 'design.cdl'}\n")
    archive = Path(f"{path}.error.gz")
    sample = report(MODELS["rated"])
    stale = write_native_outputs(cfg, path, sample, stamp=ctime(time() - 3600))
    old = archive.read_bytes()
    foreign = tmp_path / "other.rpt"
    write_native_outputs(cfg.replace(str(path), str(foreign)), foreign, sample)
    started = time()
    current = write_native_outputs(cfg, path, sample)
    assert _cvc_zero_supported(path, current, current, cfg, started)
    if source == "summary":
        changed = {
            "missing": current.replace("CVC: Overvoltage-VGS: 0\n", ""),
            "empty": "",
            "nan": current.replace("CVC: Total: 0", "CVC: Total: NaN"),
            "truncated": current.split("CVC: End:")[0],
            "duplicate": current.replace("CVC: Total: 0", "CVC:\n Total: 0\nCVC: Total: 0"),
            "stale": stale,
            "foreign": current.replace("CVC_TOP = 'unit'", "CVC_TOP = 'other'"),
        }[damage]
        assert not _cvc_zero_supported(path, changed, changed, cfg, started)
        assert not _cvc_zero_supported(path, current, changed, cfg, started)
    else:
        compressed = archive.read_bytes()
        detail = gzip.decompress(compressed)
        if damage == "missing":
            archive.unlink()
        else:
            archive.write_bytes({
                "empty": b"",
                "nan": gzip.compress(detail.replace(b"! Switch shorts", b"NaN")),
                "truncated": gzip.compress(detail.splitlines(keepends=True)[0] +
                                            b"CVC: Error archive finished\n"),
                "duplicate": gzip.compress(detail + detail),
                "stale": old,
                "foreign": Path(f"{foreign}.error.gz").read_bytes(),
            }[damage])
        assert not _cvc_zero_supported(path, current, current, cfg, started)


def test_rerun_uses_the_same_deck_with_only_the_rails_raised(monkeypatch, tmp_path):
    pytest.importorskip("librelane")
    metrics, cvcrc, seen = rerun(monkeypatch, tmp_path, report(MODELS["rated"], (1, 0, 0, 1)), ERROR_BLOCK)
    assert metrics == {"cvc_overvoltage_errors_at_declared_max_supply": 2}
    assert seen == [cvcrc.replace("top.power", "top.declared_max.power").replace("report.rpt", "report.declared_max.rpt")]
    assert f"CVC_MODEL_FILE = {tmp_path / 'models'}" in seen[0]
    assert (tmp_path / "top.declared_max.power").read_text() == (
        "VSS power 0.0\nVDD power 5.5\n#define std_input min@VSS max@VDD\n")
    assert record(tmp_path)["overvoltage"][0]["device"] == "/MSEEDOV"


def test_rated_transistors_with_no_overvoltage_count_zero(monkeypatch, tmp_path):
    pytest.importorskip("librelane")
    metrics, _, _ = rerun(monkeypatch, tmp_path, report(MODELS["rated"] + MODELS["unrated_resistor"]))
    assert metrics == {"cvc_overvoltage_errors_at_declared_max_supply": 0}
    assert list(record(tmp_path)["not_judged_unrated_models"]) == ["ppolyf_u"]


def test_a_design_with_only_unrated_devices_is_not_a_zero(monkeypatch, tmp_path):
    pytest.importorskip("librelane")
    metrics, _, _ = rerun(monkeypatch, tmp_path, report(MODELS["unrated_resistor"], leaks=1))
    assert metrics == {} and "no MOS transistor" in record(tmp_path)["not_measured"]


def test_an_unrated_transistor_model_is_not_a_zero(monkeypatch, tmp_path):
    pytest.importorskip("librelane")
    metrics, _, _ = rerun(monkeypatch, tmp_path, report(MODELS["rated"] + MODELS["unrated_transistor"]))
    assert metrics == {} and "nfet_xx" in record(tmp_path)["not_measured"]


def test_a_cvc_model_error_is_not_a_zero(monkeypatch, tmp_path):
    pytest.importorskip("librelane")
    metrics, _, _ = rerun(monkeypatch, tmp_path, report(MODELS["rated"], model_errors=1))
    assert metrics == {} and "model error" in record(tmp_path)["not_measured"]


def test_an_overvoltage_stays_an_error_beside_unrated_models(monkeypatch, tmp_path):
    pytest.importorskip("librelane")
    metrics, _, _ = rerun(monkeypatch, tmp_path, report(MODELS["rated"] + MODELS["unrated_transistor"], (0, 0, 0, 1)))
    assert metrics == {"cvc_overvoltage_errors_at_declared_max_supply": 1}


def test_a_failed_rerun_keeps_the_nominal_verdict_and_records_the_failure(monkeypatch, tmp_path):
    pytest.importorskip("librelane")
    metrics, _, _ = rerun(monkeypatch, tmp_path, "", returncode=3)
    assert metrics == {} and "exited with code 3" in record(tmp_path)["not_measured"]


def test_no_declared_maximum_reruns_nothing(monkeypatch, tmp_path):
    pytest.importorskip("librelane")
    import flow_ic_checks
    stated(monkeypatch, (SENTENCE, [4.5, 5.0, 5.5]))
    (tmp_path / "top.power").write_text("VSS power 0.0\nVDDA power 1.8\n")
    run = lambda argv: pytest.fail("CVC must not rerun without a declared maximum")
    assert flow_ic_checks.declared_max_supply_overvoltage(tmp_path, "", SimpleNamespace(run=run), tmp_path) == {}
    assert "VDDA: no declaration names this rail" in record(tmp_path)["not_measured"]


def test_an_empty_power_file_reruns_nothing(monkeypatch, tmp_path):
    pytest.importorskip("librelane")
    import flow_ic_checks
    stated(monkeypatch, (SENTENCE, [4.5, 5.0, 5.5]))
    (tmp_path / "top.power").write_text("VSS power 0.0\n")
    run = lambda argv: pytest.fail("CVC must not rerun the nominal deck unchanged")
    assert flow_ic_checks.declared_max_supply_overvoltage(tmp_path, "", SimpleNamespace(run=run), tmp_path) == {}
    assert "declares no supply rail" in record(tmp_path)["not_measured"]


@pytest.mark.parametrize("foreign", ["VDD-IO", "VDD.IO", "VDDX"])
def test_a_declaration_for_a_longer_rail_name_never_binds_vdd(monkeypatch, tmp_path, foreign):
    stated(monkeypatch, (SENTENCE.replace("VDD,", f"{foreign},"), [4.5, 5.0, 5.5]))
    maxima, record = signoff_inputs.declared_supply_maxima(tmp_path, {"VDD": 5.0})
    assert maxima is None and record["not_measured"] == "VDD: no declaration names this rail"


@pytest.mark.parametrize("foreign", ["VDD-IO", "VDD.IO", "VDDX"])
def test_a_foreign_rail_name_reruns_nothing(monkeypatch, tmp_path, foreign):
    pytest.importorskip("librelane")
    import flow_ic_checks
    stated(monkeypatch, (SENTENCE.replace("VDD,", f"{foreign},"), [4.5, 5.0, 5.5]))
    (tmp_path / "top.power").write_text("VSS power 0.0\nVDD power 5.0\n")
    run = lambda argv: pytest.fail("CVC must not rerun for a rail no declaration names")
    assert flow_ic_checks.declared_max_supply_overvoltage(tmp_path, "", SimpleNamespace(run=run), tmp_path) == {}
    assert record(tmp_path)["not_measured"] == "VDD: no declaration names this rail"


def test_a_report_without_a_model_errors_count_is_not_a_zero(monkeypatch, tmp_path):
    pytest.importorskip("librelane")
    metrics, _, _ = rerun(monkeypatch, tmp_path, report(MODELS["rated"], model_errors=None))
    assert metrics == {} and record(tmp_path)["not_measured"] == "CVC report has no Model errors count"


def test_an_unreadable_error_listing_keeps_the_nominal_verdict(monkeypatch, tmp_path):
    pytest.importorskip("librelane")
    metrics, _, _ = rerun(monkeypatch, tmp_path, report(MODELS["rated"]), corrupt=True)
    assert metrics == {} and "unreadable" in record(tmp_path)["not_measured"]


@pytest.mark.parametrize("overvoltage", [(0, 0, 0, 0), (1, 0, 0, 1)])
def test_a_corrupt_deflate_stream_behind_a_valid_header_keeps_the_nominal_verdict(monkeypatch, tmp_path, overvoltage):
    pytest.importorskip("librelane")
    payload = bytearray(gzip.compress(ERROR_BLOCK.encode()))
    payload[10] |= 0b110  # first deflate block type set to the reserved value; gzip header intact
    with pytest.raises(Exception):
        gzip.decompress(bytes(payload))
    metrics, _, _ = rerun(monkeypatch, tmp_path, report(MODELS["rated"], overvoltage), payload=bytes(payload))
    if sum(overvoltage):
        assert metrics == {"cvc_overvoltage_errors_at_declared_max_supply": sum(overvoltage)}
        assert "unreadable" in record(tmp_path)["error_listing_error"]
    else:
        assert metrics == {} and "unreadable" in record(tmp_path)["not_measured"]


PAD_SENTENCE = ("IO supply pins by name: the pad-ring IO supply net VDDIO_PAD, with the VDDIO_Q and VDDA "
                "supplies of the IO cells, runs at minimum 3.00 V, typical 3.30 V and maximum 3.60 V.")


def test_an_instance_pin_net_is_bound_by_the_pin_the_documents_name(monkeypatch, tmp_path):
    stated(monkeypatch, (PAD_SENTENCE, [3.0, 3.3, 3.6]))
    maxima, record = signoff_inputs.declared_supply_maxima(
        tmp_path, {"VDDIO_PAD": 3.3, "/u_pad_supply_5/VDDIO_Q": 3.3, "/u_pad_supply_5/VDDA": 3.3})
    assert maxima == {"VDDIO_PAD": 3.6, "/u_pad_supply_5/VDDIO_Q": 3.6, "/u_pad_supply_5/VDDA": 3.6}
    assert record["rails"]["/u_pad_supply_5/VDDA"]["citation"]["line"] == 1


def test_an_instance_pin_net_is_not_bound_below_its_nominal_or_by_another_pin(monkeypatch, tmp_path):
    stated(monkeypatch, ("the VDD supply runs at maximum 1.95 V.", [1.95]))
    maxima, record = signoff_inputs.declared_supply_maxima(tmp_path, {"/u_io/VDD": 3.3, "/u_io/VDDX": 1.8})
    assert maxima is None
    assert record["rails"]["/u_io/VDD"]["not_measured"] == "no declaration names this rail"
    assert record["rails"]["/u_io/VDDX"]["not_measured"] == "no declaration names this rail"


def test_native_cvc_report_line_mutations_preserve_main_counts():
    import re
    from flow109_final_perc import _cvc_positive_count, _parse_native_cvc_report

    fixtures = Path(__file__).with_name("fixtures") / "cvc"
    disk = (fixtures / "report.declared_max.rpt").read_text()
    live = (fixtures / "command.stdout").read_text()
    overvoltage = ("Overvoltage-VBG", "Overvoltage-VBS", "Overvoltage-VDS", "Overvoltage-VGS")

    def check(report, stdout):
        old = _parse_native_cvc_report(report)["counts"]
        assert max(map(_cvc_positive_count, (report, stdout))) >= old.get("Total", 0)
        assert max(_cvc_positive_count(stream, overvoltage, electrical=False)
                   for stream in (report, stdout)) >= sum(old.get(name, 0) for name in overvoltage)

    def mutations(native):
        lines = native.splitlines(keepends=True)
        for index, line in enumerate(lines):
            # Include clipping inside the quotes: this is the original send-back.
            for replacement in ("", "\n", line[:len(line)//2] + "\n", line + line,
                                re.sub(r"[^:=]+$", " NaN\n", line.rstrip()),
                                re.sub(r"([^'\n])'\n$", "'\n", line)):
                yield "".join([*lines[:index], replacement, *lines[index+1:]])
            other = (index + 1) % len(lines)
            reordered = list(lines)
            reordered[index], reordered[other] = reordered[other], reordered[index]
            yield "".join(reordered)


    check(disk, live)
    for report in mutations(disk):
        check(report, live)
        check(report, "")
    for stdout in mutations(live):
        check(disk, stdout)
        check("", stdout)
    check(disk + "CVC:\n Total: 600000\n", live)
