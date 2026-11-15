#!/usr/bin/env python3
"""Explicit input-declared adapters stay visible to native frontends.

No particular benchmark simulator or hidden top is assumed.
"""
import os
import re
import sys

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                    "..", "..", "benchmark"))
import tb_toplevel_alias as A  # noqa: E402


def _mods(text):
    return re.findall(r"^\s*module\s+(\w+)", text or "", re.M)


_AUTHOR = ("module binary_to_gray (\n"
           "    input  wire [3:0] bin,\n"
           "    output wire [3:0] gray\n"
           ");\n"
           "  assign gray = bin ^ (bin >> 1);\n"
           "endmodule\n")

_ALIAS = "cvdp_copilot_binary_to_gray"


def _aliased():
    out = A.maybe_alias_completion(_AUTHOR, _ALIAS, _mods)
    assert _ALIAS in _mods(out), "fixture invalid: no alias was added"
    return out


def _strip_ifndef_verilator(text):
    """What a preprocessor with VERILATOR defined would keep."""
    return re.sub(r"(?ms)^`ifndef\s+VERILATOR\b.*?^`endif\s*$", "", text)


def test_explicit_alias_wrapper_is_visible_to_verilator():
    """With VERILATOR defined, both supplied interface and author module stay."""
    out = _aliased()
    seen_by_verilator = _mods(_strip_ifndef_verilator(out))
    assert _ALIAS in seen_by_verilator
    assert "binary_to_gray" in seen_by_verilator, (
        "the guard swallowed the AUTHOR's module — the guard must cover only "
        "the appended wrapper")


def test_alias_wrapper_is_still_visible_without_the_define():
    """iverilog/yosys do not define VERILATOR, so the alias must remain."""
    out = _aliased()
    assert _ALIAS in _mods(out)
    assert "binary_to_gray" in _mods(out)


def test_every_guard_opened_is_closed():
    out = _aliased()
    assert out.count("`ifndef VERILATOR") == out.count("`endif"), (
        "unbalanced `ifndef/`endif would break every downstream tool")






if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
