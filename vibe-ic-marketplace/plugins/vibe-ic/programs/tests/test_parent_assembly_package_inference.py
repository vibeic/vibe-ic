"""A package belonging only to the parent assembly is not a local pin table."""
import json
from pathlib import Path

import pytest

import phase1_doc_one_shot_runner as runner


@pytest.mark.parametrize("text, expected", [
    ("- Parent assembly package only: BGA.\n- Local package: none.", None),
    ("- Parent assembly package only: QFN.\n- Local package: none.\n- Package: SOIC.", "SOIC"),
    ("- Parent assembly package only: BGA.\n- Local package: BGA.", "BGA"),
    ("- Parent assembly package only: BGA, also used here.", "BGA"),
    ("- Parent assembly package only: BGA.", "BGA"),
    ("- Local package: none.\n- Parent assembly package only: BGA.\n## Variant B\n"
     "- Package: same as parent.", "BGA"),
    ("- Local package: none.\n## Next variant\n- Parent assembly package only: BGA.\n"
     "- Local package: same as parent.", "BGA"),
    ("- Local package: none.\n- Parent assembly package only: BGA.\n"
     "- Local package: same as parent.", "BGA"),
    ("- Package: BGA.\n- Local package: none.", "BGA"),
    ("- Parent and local package: BGA.\n- Local package: none.", "BGA"),
    ("- Local package: none.\n- Parent assembly package only: QFN.\n## Variant B\n"
     "- Package type: same as parent.", "QFN"),
    ("- Local package: none.\n- Parent assembly package only: QFN.\n## Variant B\n"
     "- Package: same as parent.\n## Variant C\n- Package: SOIC.", "QFN"),
    ("- Local package:  none.\n- Parent assembly package only:  QFN.", None),
    ("- Local package: none.\n- Parent assembly package only: BGA.\n## Variant B\n"
     "- Packaging: same as parent.", "BGA"),
    ("- Local package: none.\n- Parent assembly package only: QFN.\n"
     "- Package type: SOIC.", "SOIC"),
    ("- PARENT ASSEMBLY PACKAGE ONLY: QFN.\n- LOCAL PACKAGE: NONE.", None),
    ("- Local package: none.\n- Parent assembly package only: QFN.\n"
     "- Package: SOIC.\n- Shipping package: none.", "SOIC"),
    ("- Local package: none.\n- Parent assembly package only: QFN.\n"
     "- Package: SOIC.\n- Unrelated text says the package: cardboard.", "SOIC"),
    ("- Local package: none.\n- Parent assembly package only: BGA.\n"
     "Package type: same as parent.", "BGA"),
    ("- Local package: none.\n- Parent assembly package only: QFN.\n"
     "- Package: SOIC.\n* Packaging: same as parent.", "QFN"),
    ("- Local package: none.\n- Parent assembly package only: QFN.\n"
     "- Local package: SOIC.", "QFN"),
    ("- Local package: none.\n- Parent assembly package only: BGA.\n## Variant B\n"
     "- **Package type:** same as parent.", "BGA"),
    ("- Local package: none.\n- Parent assembly package only: BGA.\n## Variant B\n"
     "- **Package type**: same as parent.", "BGA"),
    ("- Local package: none.\n- Parent assembly package only: QFN.\n"
     "- Package: SOIC.\n- __Package type:__ same as parent.", "QFN"),
    ("- Local package: none.\n- Parent assembly package only: QFN.\n"
     "- Package: SOIC.\n- *Packaging*: same as parent.", "QFN"),
    ("- Local package: none.\n- Parent assembly package only: QFN.\n"
     "- Package: SOIC.\n- **Shipping package:** none.", "SOIC"),
    ("- Local package: none.\n- Parent assembly package only: QFN.\n"
     "- Package: SOIC.\n- **Package type: same as parent.", "SOIC"),
    ("- Local package: none.\n- Parent assembly package only: QFN.\n"
     "- Package: SOIC.\n- **Package type__: same as parent.", "SOIC"),
])
def test_only_unambiguous_parent_package_is_external(tmp_path, text, expected):
    source = tmp_path / "input/docs/interface.md"
    source.parent.mkdir(parents=True)
    source.write_text("# Delivery\n" + text + "\n")
    result = runner.gen_l1_datasheet(tmp_path, {source.name: runner.extract_one(source)})
    layer = json.loads(Path(result.path).read_text())
    assert (layer["package_info"] or {}).get("package_type") == expected
    assert layer["no_package_in_input"] is (expected is None)

def test_parent_pair_must_be_within_one_document(tmp_path):
    root = tmp_path / "input/docs"
    root.mkdir(parents=True)
    one, two = root / "one.md", root / "two.md"
    one.write_text("# A\n- Local package: none.\n")
    two.write_text("# B\n- Parent assembly package only: BGA.\n")
    result = runner.gen_l1_datasheet(tmp_path, {p.name: runner.extract_one(p) for p in (one, two)})
    layer = json.loads(Path(result.path).read_text())
    assert layer["package_info"]["package_type"] == "BGA"
    assert layer["no_package_in_input"] is False
