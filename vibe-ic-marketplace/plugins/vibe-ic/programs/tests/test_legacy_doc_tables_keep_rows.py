"""A legacy Word (.doc) table keeps one line per row, as a .docx table does.

Reproduced on a real input set: the pin and command tables of two .doc
specifications reached Phase 1 one cell per line, because without antiword or
catdoc the .doc went through LibreOffice's plain-text filter. The pin
extractor then found no pin table and L1.pin_table stayed empty, while the same
table in a .docx keeps its rows through python-docx.

chip-AGNOSTIC: a synthetic two-row table.
"""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import phase1_doc_one_shot_runner as runner  # noqa: E402

pytest.importorskip("docx")
SOFFICE = shutil.which("soffice") or shutil.which("libreoffice")


@pytest.mark.skipif(SOFFICE is None, reason="LibreOffice is not installed")
def test_a_doc_table_row_stays_on_one_line(tmp_path, monkeypatch):
    source = tmp_path / "spec.html"
    source.write_text("<html><body><p>Pin Assignments</p><table border='1'>"
                      "<tr><td>Pin Name</td><td>Pin#</td><td>I/O</td></tr>"
                      "<tr><td>SIGNAL_A</td><td>B1</td><td>I/O</td></tr></table></body></html>")
    subprocess.run([SOFFICE, "--headless", "--convert-to", "doc:MS Word 97", "--outdir",
                    str(tmp_path), str(source)], check=True, capture_output=True)
    legacy = tmp_path / "spec.doc"
    assert legacy.is_file()
    # The host may carry antiword/catdoc; this pins the LibreOffice tier.
    real_run = runner._run
    monkeypatch.setattr(runner, "_run", lambda cmd: (127, "", "absent")
                        if cmd[0] in ("antiword", "catdoc") else real_run(cmd))
    text = runner.extract_doc_legacy(legacy)
    assert "SIGNAL_A\tB1\tI/O" in text
