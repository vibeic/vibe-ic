"""Structured signoff and route features for ATPG finisher tests."""

import json

import flow_engine as engine


def atpg_features(project, table, feature, stuck_at=None):
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True, exist_ok=True)
    topology = docs / "L20_DFT_SCAN_TOPOLOGY.json"
    fields = json.loads(topology.read_text())["fields"] if topology.is_file() else {}
    topology.write_text(json.dumps({"fields": {**fields, "dft_intent_status": "REQUIRED", feature: True}}))
    targets = {model: {"declaration": "EXPLICIT_NONE"} for model in
               ("stuck_at", "transition", "path_delay", "small_delay")}
    if stuck_at is not None:
        targets["stuck_at"] = stuck_at
    (docs / "L24_SIGNOFF.json").write_text(json.dumps({"fields": {"fault_coverage_targets": targets}}))
    return engine.design_features(project, {"delivery_target": "shippable_gds"}, table)


def stated_stuck_at(target, *, citation=None):
    entry = {"declaration": "STATED", "value": target}
    if citation is not None:
        entry["citations"] = [citation]
    return entry


def unsettled_stuck_at(question):
    return {"declaration": "QUESTION", "question": question}
