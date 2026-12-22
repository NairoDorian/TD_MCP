"""Wave 18 bridge tests: ALLOW_EXEC params bypass, capture_viewport, set_dat_text modes,
edit_custom_parameters, search_network, reinit_extensions, and HTTP-thread dialog tools."""

import os
import sys
import time
import types

import pytest

from tests.td_double import build_bridge


@pytest.fixture
def bridge():
    br, td = build_bridge()
    br["ALLOW_EXEC"] = True
    br["EXEC_MODE"] = "on"
    br["PROTECTED"] = []
    return br, td


def test_build_network_allow_exec_blocks_params_key(bridge):
    br, _td = bridge
    br["ALLOW_EXEC"] = False
    spec = {
        "operators": [
            {"name": "s1", "type": "scriptCHOP", "params": {"callbacks": "print(1)"}},
        ]
    }
    res = br["_do_build_network"](spec, target_parent="/project1")
    assert res["ok"] is False
    assert res.get("error_code") == "exec_disabled" or "disabled" in res.get("error", "").lower()

    spec2 = {
        "operators": [
            {"name": "t1", "type": "textDAT", "text": "print(1)"},
        ]
    }
    res2 = br["_do_build_network"](spec2, target_parent="/project1")
    assert res2["ok"] is False


def test_capture_viewport_unique_files_pruning_and_width(bridge, tmp_path, monkeypatch):
    br, td = bridge
    proj = td.root.op("/project1")
    top = proj.create("noiseTOP", "n1")
    def _fake_save(p):
        with open(p, "wb") as fh:
            fh.write(b"\x89PNG\r\n\x1a\n")
    top.save = _fake_save
    monkeypatch.setenv("TD_MCP_CAPTURE_KEEP", "3")
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))

    files = []
    for _i in range(5):
        r = br["_do_capture_viewport"](top.path, width=160)
        assert r["ok"] is True
        files.append(r["file"])
        assert "td_mcp_captures" in r["file"]
        assert os.path.exists(r["file"])
        os.utime(r["file"], (time.time() + _i, time.time() + _i))
    assert len(set(files)) == 5
    cap_dir = tmp_path / "td_mcp_captures"
    kept = [fn for fn in os.listdir(cap_dir) if fn.startswith("capture_") and fn.endswith(".png")]
    assert len(kept) <= 3


def test_set_dat_text_modes_and_shader_errors(bridge):
    from tests.td_double import FakePar
    br, td = bridge
    proj = td.root.op("/project1")
    d = proj.create("textDAT", "pix1")
    gl = proj.create("glslTOP", "gl1")
    gl.par._add(FakePar("pixeldat", d.name, "", style="DAT"))
    gl.compileResult = "Pixel Shader Compile Results:\nERROR: syntax error at line 1"
    gl._errors = "Shader compile failed"

    r1 = br["_do_set_dat_text"](d.path, "hello world", mode="replace")
    assert r1["ok"] is True and r1["mode"] == "replace"
    assert d.text == "hello world"
    assert r1.get("shader_errors") and r1["shader_errors"][0]["op"] == gl.path

    r2 = br["_do_set_dat_text"](d.path, "!", mode="append")
    assert r2["ok"] is True and d.text == "hello world!"

    r3 = br["_do_set_dat_text"](d.path, "", mode="patch", find="world", replace="TD")
    assert r3["ok"] is True and d.text == "hello TD!"

    r4 = br["_do_set_dat_text"](d.path, "", mode="patch", find="missing", replace="x")
    assert r4["ok"] is False

    r5 = br["_do_set_dat_text"](d.path, "nope", mode="replace", expected_sha256="0" * 64)
    assert r5["ok"] is False


def test_edit_custom_parameters_lifecycle_and_guards(bridge, monkeypatch):
    br, td = bridge
    proj = td.root.op("/project1")
    comp = proj.create("baseCOMP", "ctrl")

    bad_name = br["_do_edit_custom_parameters"](comp.path, action="add", page="Main", name="badCamel")
    assert bad_name["ok"] is False

    bad_def = br["_do_edit_custom_parameters"](comp.path, action="add", page="Main", name="Gain", default=[1, 2])
    assert bad_def["ok"] is False

    r_add = br["_do_edit_custom_parameters"](
        comp.path, action="add", page="Main", name="Gain", style="Float",
        label="Gain", default=0.5, min_val=0.0, max_val=2.0,
    )
    assert r_add["ok"] is True and r_add["created"] == ["Gain"]
    assert comp.par.Gain.default == 0.5 and comp.par.Gain.val == 0.5

    r_menu = br["_do_edit_custom_parameters"](
        comp.path, action="add", page="Main", name="Mode", style="Menu",
        menu_names=["a", "b"], menu_labels=["Alpha", "Beta"], default="b",
    )
    assert r_menu["ok"] is True and comp.par.Mode.val == "b"

    r_list = br["_do_edit_custom_parameters"](comp.path, action="list")
    assert r_list["ok"] is True and len(r_list["pages"]) == 1
    assert [p["name"] for p in r_list["pages"][0]["pars"]] == ["Gain", "Mode"]

    r_upd = br["_do_edit_custom_parameters"](comp.path, action="update", name="Gain", val=1.25)
    assert r_upd["ok"] is True and comp.par.Gain.val == 1.25

    assert br["effective_risk"]("edit_custom_parameters", {"action": "remove"}) == "DESTRUCTIVE"
    assert br["effective_risk"]("edit_custom_parameters", {"action": "remove_page"}) == "DESTRUCTIVE"
    assert br["effective_risk"]("edit_custom_parameters", {"action": "add"}) == "WRITE_ADDITIVE"

    r_rm = br["_do_edit_custom_parameters"](comp.path, action="remove", name="Gain")
    assert r_rm["ok"] is True and "Gain" not in [p.name for p in comp.customPars]

    r_rmp = br["_do_edit_custom_parameters"](comp.path, action="remove_page", page="Main")
    assert r_rmp["ok"] is True and comp.customPages == []

    # Self-guard fences edits inside td_mcp
    td_mcp_comp = proj.create("baseCOMP", "td_mcp")
    monkeypatch.setitem(br, "_bridge_home", lambda: td_mcp_comp.path)
    guarded = br["_run_tool"]("edit_custom_parameters", {"path": td_mcp_comp.path, "action": "add", "page": "X", "name": "Foo"})
    assert guarded["ok"] is False


def test_search_network_all_scopes_and_max_hits(bridge):
    from tests.td_double import FakePar
    br, td = bridge
    proj = td.root.op("/project1")
    n = proj.create("noiseTOP", "hero_noise")
    n.comment = "needle comment"
    n.tags.add("needle_tag")
    n.par._add(FakePar("period", 1.0, 1.0))
    n.par.period.expr = "needle_expr"
    d = proj.create("textDAT", "script_d")
    d.text = "line1\nneedle_dat\nline3"

    r_all = br["_do_search_network"]("/project1", "needle", scope="all")
    assert r_all["ok"] is True
    kinds = {h["kind"] for h in r_all["hits"]}
    assert {"comment", "tag", "par", "dat"} <= kinds

    r_name = br["_do_search_network"]("/project1", "hero_", scope="name")
    assert r_name["ok"] is True and r_name["count"] == 1

    r_cap = br["_do_search_network"]("/project1", "needle", scope="all", max_hits=2)
    assert r_cap["count"] == 2 and r_cap["truncated"] is True


def test_reinit_extensions_exec_gate_and_errors(bridge):
    br, td = bridge
    proj = td.root.op("/project1")
    comp = proj.create("baseCOMP", "ext_comp")

    br["ALLOW_EXEC"] = False
    denied = br["_do_reinit_extensions"](comp.path)
    assert denied["ok"] is False

    br["ALLOW_EXEC"] = True
    ok_res = br["_do_reinit_extensions"](comp.path)
    assert ok_res["ok"] is True and ok_res["errors"] == ""

    def _fail_init():
        comp._scriptErrors = "RuntimeError: boom"
    comp._on_init_extensions = _fail_init
    bad_res = br["_do_reinit_extensions"](comp.path)
    assert bad_res["ok"] is False and "boom" in bad_res["errors"]


def test_dialogs_bypass_main_thread_and_protect_main_window(bridge, monkeypatch):
    br, _td = bridge
    br["_last_pump"] = 0.0  # simulate stalled/blocked main thread

    fake_dialogs = {"ok": True, "supported": True, "pid": 123,
                    "dialogs": [{"hwnd": 42, "title": "Save Changes?", "class_name": "#32770",
                                 "width": 300, "height": 150, "owner_hwnd": 1}]}
    monkeypatch.setitem(br, "_enumerate_pid_dialogs", lambda: fake_dialogs)
    listed = br["_invoke"]("list_dialogs", {})
    assert listed["ok"] is True and listed["dialogs"][0]["hwnd"] == 42

    posted = []
    if sys.platform == "win32":
        import ctypes
        orig_windll = ctypes.windll

        class _FakeUser32:
            def PostMessageW(self, hwnd, msg, wp, lp):
                posted.append((hwnd, msg, wp, lp))
                return 1

        monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(user32=_FakeUser32()), raising=False)
        refused = br["_invoke"]("dismiss_dialog", {"hwnd": 999, "action": "close"})
        assert refused["ok"] is False

        ok_res = br["_invoke"]("dismiss_dialog", {"hwnd": 42, "action": "close"})
        assert ok_res["ok"] is True and posted == [(42, 0x0010, 0, 0)]
        assert orig_windll is not None
