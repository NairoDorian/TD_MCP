"""Wave 17: live-audit fixes from studying PluginBuilder_V2 and Plugin_FFT.

Six defects found when driving TouchDesigner 2025.33230 on a real C++ custom
operator project (Plugin_FFT.toe + PluginBuilder_V2.tox, 2026-12-02):

* ``_resolve_op_type``: installed C++ custom operators start with an uppercase
  letter (``FftcustomCHOP``, ``EssentiaspectrumCHOP``); ``normalize_op_type``
  lowercased them and ``describe_op_type`` rejected uppercase names outright.
* ``health`` dead-expression scan: calling ``par.eval()`` on cook-context
  expressions (``selectDAT.rowexpr`` / ``colexpr`` referencing
  ``me.inputCell``) raised outside cook, flagging every ``selectDAT`` as an
  error.
* ``health`` failed-extensions scan: checked legacy ``extension1..4`` instead
  of TD 2025's ``ext`` sequence (``ext0object``, ``ext1object``, ...).
* ``validate_network``: walked into the bridge's own ``td_mcp`` COMP and keyed
  overlap positions globally across unrelated parent COMPs.
* ``get_parameter_info``: omitted ``enable``, ``readOnly``, ``isCustom``, and
  skipped ``StrMenu`` menu lists.
* ``scripts/td_study.py``: copied only the ``.toe`` file, breaking relative
  ``__Plugins__/`` C++ DLLs and external assets; ``--with-siblings`` links
  sibling dirs via safe junctions/symlinks.
"""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path

import pytest

from tests.td_double import FakePar, FakeParMode, build_bridge


@pytest.fixture()
def bridge():
    return build_bridge()


def _run(br, tool, args):
    return br["_run_tool"](tool, args)


# --------------------------------------------------------------------------
# Custom C++ operator resolution
# --------------------------------------------------------------------------
def test_resolve_op_type_handles_custom_cpp_operators(bridge, monkeypatch):
    br, _td = bridge

    class noiseTOP:
        pass

    class FftcustomCHOP:
        pass

    class MyWeirdMixTOP:
        pass

    class CHOP:
        """Base family class — must NOT be matched as a concrete op type."""
        pass

    fake_td = types.ModuleType("td")
    fake_td.noiseTOP = noiseTOP
    fake_td.FftcustomCHOP = FftcustomCHOP
    fake_td.MyWeirdMixTOP = MyWeirdMixTOP
    fake_td.CHOP = CHOP
    monkeypatch.setitem(sys.modules, "td", fake_td)

    resolve = br["_resolve_op_type"]
    assert resolve("noiseTOP") == ("noiseTOP", noiseTOP)
    assert resolve("Noise TOP") == ("noiseTOP", noiseTOP)
    assert resolve("FftcustomCHOP") == ("FftcustomCHOP", FftcustomCHOP)
    assert resolve("fftcustomCHOP") == ("FftcustomCHOP", FftcustomCHOP)
    assert resolve("Fft Custom CHOP") == ("FftcustomCHOP", FftcustomCHOP)
    assert resolve("myweirdmixTOP") == ("MyWeirdMixTOP", MyWeirdMixTOP)
    # Bare family base class is not a concrete op type.
    assert resolve("CHOP")[1] is None


# --------------------------------------------------------------------------
# health: cook-context expressions & TD 2025 ext0object failed extensions
# --------------------------------------------------------------------------
def test_health_skips_cook_context_expressions_but_catches_broken_ones(bridge):
    br, td = bridge
    sel = td.make("sel1", "selectDAT")
    # Default TD selectDAT colexpr + rowexpr referencing me.inputCell:
    # calling eval() outside cook raises AttributeError.
    p_row = FakePar("rowexpr", "", mode=FakeParMode.EXPRESSION,
                    expr="re.match(parent().SourceDir, me.inputCell.val) != None")
    p_row.eval_error = AttributeError("'td.selectDAT' object has no attribute 'inputCell'")
    p_col = FakePar("colexpr", "", mode=FakeParMode.EXPRESSION,
                    expr="re.match('.*',me.inputCell.val) != None")
    p_col.eval_error = AttributeError("'td.selectDAT' object has no attribute 'inputCell'")
    p_disabled = FakePar("rowindexend", 0, mode=FakeParMode.EXPRESSION,
                         expr="me.inputs[0].numRows - 1")
    p_disabled.enable = False
    p_disabled.eval_error = IndexError("list index out of range")
    sel.par._add(p_row)
    sel.par._add(p_col)
    sel.par._add(p_disabled)

    bad = td.make("noise_bad", "noiseTOP")
    p_bad = FakePar("amp", 1.0, mode=FakeParMode.EXPRESSION, expr="1 / 0")
    p_bad.eval_error = ZeroDivisionError("division by zero")
    bad.par._add(p_bad)

    out = _run(br, "health", {"path": "/project1"})
    assert out["ok"] is True
    dead_findings = [f for f in out["findings"] if f["kind"] == "dead-expression"]
    assert len(dead_findings) == 1
    assert dead_findings[0]["paths"] == ["/project1/noise_bad"]
    assert dead_findings[0]["parameters"] == {"/project1/noise_bad": ["amp"]}


def test_health_detects_failed_extension_on_td2025_ext_sequence(bridge):
    br, td = bridge
    comp = td.make("broken_ext", "baseCOMP")
    comp.par._add(FakePar("ext0object", "op('./missing').module.Ext(me)", style="Str"))
    comp.extensions = [None]

    out = _run(br, "health", {"path": "/project1"})
    assert out["ok"] is True
    ext_findings = [f for f in out["findings"] if f["kind"] == "extension-failed"]
    assert len(ext_findings) == 1
    assert ext_findings[0]["paths"] == ["/project1/broken_ext"]


# --------------------------------------------------------------------------
# validate_network: skip bridge subtree & scope overlaps per parent COMP
# --------------------------------------------------------------------------
def test_validate_network_skips_bridge_and_scopes_overlaps_per_parent(bridge, monkeypatch):
    br, td = bridge
    td_mcp = td.make("td_mcp", "baseCOMP")
    td_mcp.nodeX, td_mcp.nodeY = 100, 100
    br_dat = td.make("bridge", "textDAT", parent=td_mcp)
    br_dat.nodeX, br_dat.nodeY = 0, 0  # sits at origin inside bridge — must be skipped

    comp_a = td.make("compA", "baseCOMP")
    comp_a.nodeX, comp_a.nodeY = 200, 100
    a1 = td.make("in1", "inCHOP", parent=comp_a)
    a1.nodeX, a1.nodeY = 50, 50

    comp_b = td.make("compB", "baseCOMP")
    comp_b.nodeX, comp_b.nodeY = 400, 100
    b1 = td.make("in1", "inCHOP", parent=comp_b)
    b1.nodeX, b1.nodeY = 50, 50  # same coords in DIFFERENT parent — not an overlap
    b2 = td.make("out1", "outCHOP", parent=comp_b)
    b2.nodeX, b2.nodeY = 50, 50  # same coords in SAME parent — IS an overlap

    monkeypatch.setitem(br, "_bridge_home", lambda: "/project1/td_mcp")
    out = _run(br, "validate_network", {"path": "/project1", "depth": 3})
    assert out["ok"] is True
    paths = [i["path"] for i in out["issues"]]
    assert "/project1/td_mcp/bridge" not in paths
    assert "/project1/compB/in1" not in paths
    overlap_issues = [i for i in out["issues"] if "overlaps" in i["issue"]]
    assert len(overlap_issues) == 1
    assert overlap_issues[0]["path"] == "/project1/compB/out1"
    assert "/project1/compB/in1" in overlap_issues[0]["issue"]


# --------------------------------------------------------------------------
# get_parameter_info: enable, readOnly, isCustom, StrMenu
# --------------------------------------------------------------------------
def test_get_parameter_info_exposes_enable_readonly_iscustom_and_strmenu(bridge):
    br, td = bridge
    node = td.make("sel_chop", "selectCHOP")
    p = FakePar("channames", "*", style="StrMenu")
    p.enable = False
    p.readOnly = True
    p.isCustom = True
    p.menuNames = ["*", "chan1"]
    p.menuLabels = ["All", "Channel 1"]
    node.par._add(p)

    out = _run(br, "get_parameter_info", {"path": "/project1/sel_chop", "names": ["channames"]})
    assert out["ok"] is True
    info = out["parameters"]["channames"]
    assert info["enable"] is False
    assert info["readOnly"] is True
    assert info["isCustom"] is True
    assert info["menuNames"] == ["*", "chan1"]
    assert info["menuLabels"] == ["All", "Channel 1"]


# --------------------------------------------------------------------------
# td_study: --with-siblings safe junction linking & cleanup
# --------------------------------------------------------------------------
def test_td_study_link_siblings_and_safe_rmtree_preserves_target(tmp_path):
    root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(root / "scripts"))
    import td_study  # noqa: E402

    src_dir = tmp_path / "project"
    src_dir.mkdir()
    toe_file = src_dir / "demo.toe"
    toe_file.write_bytes(b"toe")
    plugins_dir = src_dir / "__Plugins__"
    plugins_dir.mkdir()
    sentinel = plugins_dir / "keep_me.dll"
    sentinel.write_bytes(b"real-dll")
    (src_dir / ".git").mkdir()
    (src_dir / "Backup").mkdir()

    work = tmp_path / "work"
    work.mkdir()
    linked = td_study._link_siblings(toe_file, work)
    assert "__Plugins__" in linked
    assert ".git" not in linked
    assert "Backup" not in linked
    assert (work / "__Plugins__" / "keep_me.dll").read_bytes() == b"real-dll"

    # Removing the work folder MUST NOT delete files inside the target!
    td_study._safe_rmtree(work)
    assert not work.exists()
    assert sentinel.exists()
    assert sentinel.read_bytes() == b"real-dll"
