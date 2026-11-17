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
