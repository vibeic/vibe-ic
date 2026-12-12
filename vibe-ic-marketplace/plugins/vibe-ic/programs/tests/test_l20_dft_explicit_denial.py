"""An explicit denial of scan/DFT settles the Phase-1 DFT intent; delivery sentences are not test intent."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from l20_dft_scan_topology_extract import extract_dft_scan_topology  # noqa: E402

DENIAL = "- This revision has no scan chain and no DFT insertion is requested.\n"
# The four sentences that left the intent UNDETERMINED next to an explicit denial.
SENTENCES = [
    "- Stuck-at fault test coverage of the production test set: at least 98 %.\n"
    "  In this revision the production test set is the functional pattern set; its coverage "
    "is measured by fault-grading those patterns.\n",
    "- A grade below the target means the chip needs scan or more patterns.\n",
    "- Package: bare die. The chip is delivered as bare dies, as the shuttle provider delivers "
    "a slot without the chip-on-board option.\n",
    "- The scan variant of this chip is the separate design spm_dft.\n",
]


def _status(tmp_path, body, heading="Production test"):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text(f"# Chip\n\nA multiplier.\n\n## {heading}\n\n{body}")
    found = extract_dft_scan_topology(tmp_path)
    return None if found is None else found["dft_intent_status"]


@pytest.mark.parametrize("sentence", SENTENCES)
def test_explicit_denial_settles_intent_next_to_other_test_sentences(tmp_path, sentence):
    assert _status(tmp_path, DENIAL + sentence) == "NOT_REQUIRED"


def test_a_delivery_sentence_alone_states_no_test_intent(tmp_path):
    assert _status(tmp_path, SENTENCES[2], heading="Delivery") is None


def test_a_consequence_is_not_a_scan_requirement(tmp_path):
    assert _status(tmp_path, SENTENCES[1]) != "REQUIRED"


def test_a_scan_requirement_still_resolves_required(tmp_path):
    body = ("This revision requires production test by full scan of all functional flip-flops.\n"
            "Provide one serial scan chain.\n")
    assert _status(tmp_path, body) == "REQUIRED"


def test_a_denial_contradicted_in_the_same_sentence_stays_undetermined(tmp_path):
    body = "The customer asks for scan support, but the current scope excludes scan logic.\n"
    assert _status(tmp_path, body) == "UNDETERMINED"


def test_documents_that_never_mention_test_declare_nothing(tmp_path):
    assert _status(tmp_path, "The product multiplies two numbers.\n", heading="Function") is None


@pytest.mark.parametrize("text, expected", [
    ("Production scan and a package are outside the prototype scope.", "NOT_REQUIRED"),
    ("A package and production scan are out of scope.", "NOT_REQUIRED"),
    ("Production scan is outside the prototype scope.", "NOT_REQUIRED"),
    ("A package is outside the prototype scope.", None),
    ("If production scan and a package are outside the prototype scope, discuss the test plan.",
     "UNDETERMINED"),
    ("Production scan is required and a package is outside the prototype scope.", "REQUIRED"),
    ("Production scan and a package are outside the prototype scope. Provide one scan chain.",
     "UNDETERMINED"),
])
def test_scope_exclusion_applies_to_each_coordinated_subject(tmp_path, text, expected):
    assert _status(tmp_path, text, heading="Implementation") == expected


@pytest.mark.parametrize("text", [
    "Production scan is outside the scope",
    "Production scan and a package are outside the prototype scope",
    "Production scan is outside the scope of package qualification.",
    "Production scan is outside the scope of package qualification but is required for this release.",
    "Production scan and a package are outside the prototype scope but are required for this release.",
    "Production scan and a package are outside the prototype scope. Scan insertion remains undecided.",
])
def test_incomplete_or_qualified_scope_keeps_scan_unresolved(tmp_path, text):
    assert _status(tmp_path, text, heading="Implementation") == "UNDETERMINED"


def test_prototype_scope_cannot_cancel_a_declared_topology(tmp_path):
    text = ("Production scan and a package are outside the prototype scope.\n\n"
            "## DFT scan topology\n\n"
            "| Name | Length | Scan in | Scan out | Clock |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| core_chain | 16 | scan_in | scan_out | clk |\n")
    assert _status(tmp_path, text, heading="Prototype background") == "UNDETERMINED"
    fields = extract_dft_scan_topology(tmp_path)
    assert any("header_line" in source for source in fields["scan_topology_sources"])
