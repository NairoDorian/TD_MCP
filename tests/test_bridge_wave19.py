"""Wave 19 tests: Textport tee, undo/redo, dependencies, save_project, capture_grid,
wire_insert, observe(strip=True), instance registry, discover, and config_gen."""

import json
import os
import sys

import pytest

from td_mcp import config_gen, discover
from td_mcp.tools import risk
from tests.td_double import FakePar, build_bridge


@pytest.fixture
def bridge():
    br, td = build_bridge()
    br["ALLOW_EXEC"] = True
    br["EXEC_MODE"] = "on"
    br["PROTECTED"] = []
    return br, td


def test_textport_tee_capture_clear_and_no_double_wrap(bridge):
    br, _td = bridge
    br["_textport_buf"].clear()
    orig_out, orig_err = sys.stdout, sys.stderr
    try:
        br["_install_textport_tee"]()
        wrapped = sys.stdout
        assert getattr(wrapped, "_TDMCP_TEE", False) is True
        # Installing twice must unwrap, not nest two tees.
        br["_install_textport_tee"]()
        assert getattr(sys.stdout._target, "_TDMCP_TEE", False) is False
        sys.stdout.write("hello stdout line\n")
        sys.stderr.write("error boom line\n")
        # HTTP-thread safe even when pump is stalled.
        br["_last_pump"] = 0.0
        all_lines = br["_invoke"]("read_textport", {"tail": 20, "stream": "all"})
        assert all_lines["ok"] is True
        assert any("hello stdout line" in r["text"] for r in all_lines["lines"])
        assert any("error boom line" in r["text"] for r in all_lines["lines"])
        err_only = br["_invoke"]("read_textport", {"stream": "stderr", "pattern": "boom"})
        assert err_only["count"] == 1
        clr = br["_invoke"]("clear_textport", {})
        assert clr["ok"] is True and clr["cleared"] >= 2
        assert br["_invoke"]("read_textport", {})["count"] == 0
    finally:
        br["_remove_textport_tee"]()
        sys.stdout, sys.stderr = orig_out, orig_err


def test_undo_skips_undo_block_and_steps_stacks(bridge):
    br, td = bridge
    td.ui.undo.startBlock("edit1")
    td.ui.undo.endBlock()
    td.ui.undo.startBlock("edit2")
    td.ui.undo.endBlock()

    st = br["_run_tool"]("undo", {"action": "status"})
    assert st["ok"] is True and st["can_undo"] is True and st["undo_stack"] == ["edit1", "edit2"]
    assert risk.effective_class("undo", {"action": "undo"}) == "DESTRUCTIVE"
    assert br["effective_risk"]("undo", {"action": "redo"}) == "DESTRUCTIVE"
    assert br["effective_risk"]("undo", {"action": "status"}) == "WRITE_CHECKPOINT"

    # Must NOT raise "cannot call undo() inside an open undo block".
    u = br["_run_tool"]("undo", {"action": "undo", "steps": 1})
    assert u["ok"] is True and u["performed"] == 1
    assert u["undo_stack"] == ["edit1"] and u["redo_stack"] == ["edit2"]

    r = br["_run_tool"]("undo", {"action": "redo", "steps": 1})
    assert r["ok"] is True and r["performed"] == 1
    assert r["undo_stack"] == ["edit1", "edit2"] and r["redo_stack"] == []


def test_get_dependencies_wires_dock_expr_bind_and_par(bridge):
    br, td = bridge
    proj = td.root.op("/project1")
    src = proj.create("noiseTOP", "src_noise")
    dst = proj.create("levelTOP", "dst_level")
    dst.inputConnectors[0].connect(src)
    ref_op = proj.create("selectTOP", "sel_ref")
    ref_op.par._add(FakePar("top", "src_noise", "", style="TOP"))
    expr_op = proj.create("constantCHOP", "expr_host")
    expr_op.par._add(FakePar("value0", 0.0, 0.0))
    expr_op.par.value0.expr = "op('/project1/src_noise').width"
    bind_op = proj.create("constantCHOP", "bind_host")
    bind_op.par._add(FakePar("value0", 0.0, 0.0))
    bind_op.par.value0.bindExpr = "op('./src_noise').par.seed"
    dock_child = proj.create("infoDAT", "dock_info")
    dock_child.dock = src
    src.docked.append(dock_child)

    dep = br["_do_get_dependencies"](src.path, direction="both", depth=2, scope="/project1")
    assert dep["ok"] is True
    assert any(d["path"] == dst.path for d in dep["downstream"])
    assert dep["docked"] == [dock_child.path]
    ref_hosts = {(r["path"], r["kind"]) for r in dep["referenced_by"]}
    assert (ref_op.path, "par") in ref_hosts
    assert (expr_op.path, "expr") in ref_hosts
    assert (bind_op.path, "bind") in ref_hosts


def test_save_project_overwrite_guard_and_incremental(bridge, tmp_path):
    br, td = bridge
    td.project.folder = str(tmp_path)
    td.project.name = "Show.1.toe"
    existing = tmp_path / "Other.toe"
    existing.write_bytes(b"existing")
    (tmp_path / "Show.1.toe").write_bytes(b"cur")

    refused = br["_do_save_project"](str(existing), incremental=False, overwrite=False)
    assert refused["ok"] is False and refused["error_code"] == "exists"

    inc = br["_do_save_project"](incremental=True)
    assert inc["ok"] is True and inc["file"].endswith("Show.2.toe")
    assert os.path.exists(inc["file"])

    ov = br["_do_save_project"](str(existing), overwrite=True)
    assert ov["ok"] is True and ov["file"] == str(existing)
    assert br["effective_risk"]("save_project", {"overwrite": True}) == "DESTRUCTIVE"
    assert risk.effective_class("save_project", {"overwrite": True}) == "DESTRUCTIVE"


def test_capture_grid_caps_and_stitches(bridge, tmp_path, monkeypatch):
    import types
    br, td = bridge
    proj = td.root.op("/project1")
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))

    bad_empty = br["_do_capture_grid"]([])
    assert bad_empty["ok"] is False
    bad_many = br["_do_capture_grid"]([f"/project1/n{i}" for i in range(10)])
    assert bad_many["ok"] is False

    written = {}

    class _FakeArr:
        def __init__(self, shape):
            self.shape = shape
        def __setitem__(self, _key, _val):
            return None

    fake_np = types.ModuleType("numpy")
    fake_np.uint8 = "uint8"
    fake_np.full = lambda shape, _fill, dtype=None: _FakeArr(shape)

    fake_cv2 = types.ModuleType("cv2")
    fake_cv2.IMREAD_COLOR = 1
    fake_cv2.INTER_AREA = 3
    fake_cv2.FONT_HERSHEY_SIMPLEX = 0
    fake_cv2.LINE_AA = 16
    fake_cv2.imread = lambda _p, _flags=1: _FakeArr((64, 96, 3))
    fake_cv2.resize = lambda _img, size, interpolation=None: _FakeArr((size[1], size[0], 3))
    fake_cv2.rectangle = lambda *_a, **_kw: None
    fake_cv2.putText = lambda *_a, **_kw: None

    def _imwrite(path, arr):
        written[path] = arr.shape
        with open(path, "wb") as fh:
            fh.write(b"PNGFAKE")
        return True

    fake_cv2.imwrite = _imwrite
    monkeypatch.setitem(sys.modules, "numpy", fake_np)
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)

    tops = []
    for i in range(3):
        t = proj.create("noiseTOP", f"g{i}")
        t.save = lambda p: open(p, "wb").close()
        tops.append(t.path)

    res = br["_do_capture_grid"](tops, cols=2, tile_width=160)
    assert res["ok"] is True and res["count"] == 3
    assert res.get("file") and os.path.exists(res["file"])
    assert written[res["file"]][1] == 320

    # Verify graceful note when cv2 is absent.
    monkeypatch.setitem(sys.modules, "cv2", None)
    grid_none, note = br["_stitch_capture_grid"]([{"path": "/project1/g0", "ok": True, "file": res["file"]}])
    assert grid_none is None and note and "cv2" in note


def test_wire_insert_midpoint_and_refusals(bridge, monkeypatch):
    br, td = bridge
    proj = td.root.op("/project1")
    a = proj.create("noiseTOP", "a")
    a.nodeX, a.nodeY = 0, 100
    b = proj.create("nullTOP", "b")
    b.nodeX, b.nodeY = 400, 100
    b.inputConnectors[0].connect(a)

    # Reject non-connected pair
    c = proj.create("nullTOP", "c")
    bad = br["_do_wire_insert"](a.path, c.path, "levelTOP")
    assert bad["ok"] is False

    # Reject cross-COMP pair
    sub = proj.create("baseCOMP", "sub")
    d = sub.create("nullTOP", "d")
    bad2 = br["_do_wire_insert"](a.path, d.path, "levelTOP")
    assert bad2["ok"] is False

    # Valid splice
    ok_res = br["_do_wire_insert"](a.path, b.path, "levelTOP", name="mid_lvl")
    assert ok_res["ok"] is True
    assert ok_res["position"] == [200, 100]
    mid = proj.op("mid_lvl")
    assert mid is not None
    assert mid.inputConnectors[0].connections[0].owner is a
    assert b.inputConnectors[0].connections[0].owner is mid


def test_instance_registry_and_discover_merge(bridge, tmp_path, monkeypatch):
    br, _td = bridge
    monkeypatch.setenv("TD_MCP_HOME", str(tmp_path))
    br["_register_instance"](9985)
    reg = discover.read_registry()
    assert len(reg) == 1 and reg[0]["port"] == 9985

    def _probe(host, port, timeout):
        if host == "127.0.0.1" and port == 9985:
            return {"ok": True, "bridge_version": "1.22.0"}
        return None

    found = discover.discover_instances(probe=_probe, include_registry=True)
    assert len(found) == 1
    assert found[0]["port"] == 9985
    assert found[0]["info"]["bridge_version"] == "1.22.0"

    br["_unregister_instance"](9985)
    assert discover.read_registry() == []


def test_config_gen_passes_project_token_profile_and_new_clients(tmp_path):
    cfg = config_gen.generate_mcp_json(
        project_dir="/my/td_mcp", auth_token="SECRET", tool_profile="core")
    assert "/my/td_mcp" in cfg["mcpServers"]["td-mcp-offline"]["args"]
    assert cfg["mcpServers"]["td-mcp-offline"]["env"]["TD_MCP_TOOL_PROFILE"] == "core"
    assert cfg["mcpServers"]["td-mcp-live"]["env"] == {
        "TD_MCP_AUTH_TOKEN": "SECRET", "TD_MCP_TOOL_PROFILE": "core"
    }

    ag = config_gen.write_configs(str(tmp_path / "ag"), project_dir="/p", client="antigravity", auth_token="T", tool_profile="build")
    assert os.path.exists(ag["antigravity_config"]) and ag["docs"].endswith("AGENTS.md")
    with open(ag["antigravity_config"], encoding="utf-8") as fh:
        ag_json = json.load(fh)
    assert ag_json["mcpServers"]["td-mcp-live"]["env"]["TD_MCP_AUTH_TOKEN"] == "T"

    cx = config_gen.write_configs(str(tmp_path / "cx"), project_dir="/p", client="codex", auth_token="T", tool_profile="core")
    with open(cx["codex_toml"], encoding="utf-8") as fh:
        toml_txt = fh.read()
    assert "[mcp_servers.td-mcp-live]" in toml_txt and 'TD_MCP_TOOL_PROFILE = "core"' in toml_txt

    oc = config_gen.write_configs(str(tmp_path / "oc"), project_dir="/p", client="opencode")
    with open(oc["opencode_config"], encoding="utf-8") as fh:
        oc_json = json.load(fh)
    assert oc_json["$schema"].startswith("https://opencode.ai")
