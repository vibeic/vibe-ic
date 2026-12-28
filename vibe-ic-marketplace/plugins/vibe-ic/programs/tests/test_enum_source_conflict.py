import pytest

from _specrtl_common import explicit_signal_conflicts
from spec_review_lint import explicit_conflict_review, validate_spec_clarification


@pytest.mark.parametrize("text", [
    "Valid values for tag are 0 through 7. Valid values for tag are 0 through 6.",
    "Field tag accepts exactly {0, 1, 3}.\nField tag accepts exactly {0, 1, 2}.",
    "All values from 0 to 7 are valid for tag. Value 5 is reserved for tag.",
    "tag = 3 is valid. tag = 3 is invalid.",
    "All values from 0 to 7 are valid for tag. Valid values for tag are 0..7 except 3.",
    "Field tag accepts exactly {0,1,2}. Value 2 is reserved for tag.",
    "tag = 3 is reserved. tag = 3 is valid.",
    "Valid values for tag are 0..7 except 3. tag = 3 is valid.",
])
def test_conflict_reaches_review(text):
    sources = {"spec": text}
    rows = explicit_signal_conflicts(text)
    review = explicit_conflict_review(sources)
    assert rows and rows[0]["signal"] == "tag"
    assert validate_spec_clarification(review, sources)["status"] == "SPEC_CLARIFICATION_REQUIRED"


@pytest.mark.parametrize("text", [
    "Valid values for tag are 0..7 except 3. Value 3 is reserved for tag.",
    "Valid values for tag are 0..7. Value 3 is reserved for tag.",
    "tag = 3 is reserved. tag = 3 is invalid.",
    "All values from 1 to 3 are valid for tag. Valid values for tag are 0..7.",
    "tag ranges from 0 to 7. tag = 3 is reserved.",
    "Valid values for tag are 0..3. Field tag accepts exactly {0,1,2,3}.",
    "tag = 3 is valid. Tag = 3 is invalid.",
    "tag = 3 is valid. tag = 4 is invalid.",
    "tag = 3 is valid when enabled. tag = 3 is invalid.",
    "## Examples\ntag = 3 is valid. tag = 3 is invalid.",
    "# Module a\ntag = 3 is valid.\n# Module b\ntag = 3 is invalid.",
    "Valid values for tag are 0..7 except. tag = 3 is valid.",
])
def test_no_inferred_conflict(text):
    assert not explicit_signal_conflicts(text)
    assert explicit_conflict_review({"spec": text}) is None
