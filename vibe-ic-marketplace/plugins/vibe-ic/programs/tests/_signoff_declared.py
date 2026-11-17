"""Test fixture: record an owner answer for every signoff input, so a physical-route
test that is about something else is not NOT_MEASURED for missing declarations."""
import json
from pathlib import Path

import signoff_inputs


def declare_signoff_inputs(project):
    path = Path(project) / "input/step_0_5ic_answers.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(path.read_text()) if path.is_file() else {}
    names = list(signoff_inputs.table()["inputs"])
    data.setdefault("answers", {})["signoff_inputs"] = {name: "test fixture" for name in names}
    data.setdefault("answer_provenance", {}).update(
        {"signoff_inputs." + name: {"answered_by": "owner", "citation": "test fixture"} for name in names})
    path.write_text(json.dumps(data))
