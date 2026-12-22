"""Wave 20 tests: security hardening, stable error codes, DAT undo/lines,
sequence blocks, Momentary/reset/unbind, stdout capture, read_pop -1,
project_info context, root get_performance, edit_table, introspect_python,
list_palette/load_tox, discover pruning/parallel, wiki navbox stripping,
and retriever Index caching."""

import asyncio
import json
import os
import sys
import types

import pytest

from td_mcp import discover, server_live
from td_mcp.kb import wiki_ingest
from td_mcp.rag import retriever
from td_mcp.tools import recovery, risk
from tests.td_double import FakePar, FakeParMode, build_bridge


@pytest.fixture
def bridge():
    br, td = build_bridge()
    br["ALLOW_EXEC"] = True
    br["EXEC_MODE"] = "on"
    br["PROTECTED"] = []
    return br, td


def test_allow_exec_off_blocks_bind_seq_edit_table_and_load_tox(bridge):
    br, td = bridge
    proj = td.root.op("/project1")
    ch = proj.create("constantCHOP", "c")
    tbl = proj.create("tableDAT", "t")
    br["ALLOW_EXEC"] = False
    br["EXEC_MODE"] = "off"

    # bind form refused in code_bearing_sources and set_parameters
    assert br["code_bearing_sources"](op_type="constantCHOP", params={"const0value": {"bind": "op('x').par.a"}})
    r_bind = br["_run_tool"]("set_parameters", {"path": ch.path, "params": {"const0value": {"bind": "op('x').par.a"}}})
    assert r_bind["ok"] is False and r_bind["error_code"] == "exec_disabled"

    # sequence-block expr/bind refused
    assert br["code_bearing_sources"](op_type="constantCHOP", params={"const": [{"value": {"expr": "1+1"}}]})
    assert br["code_bearing_sources"](op_type="constantCHOP", params={"const": [{"value": {"bind": "op('x').par.a"}}]})

    # edit_table & load_tox refused
    r_tbl = br["_run_tool"]("edit_table", {"path": tbl.path, "action": "clear"})
    assert r_tbl["ok"] is False and r_tbl["error_code"] == "exec_disabled"
    r_tox = br["_run_tool"]("load_tox", {"parent_path": proj.path, "file_path": "fake.tox"})
    assert r_tox["ok"] is False and r_tox["error_code"] == "exec_disabled"

    # read-only tools remain allowed
    assert br["_run_tool"]("introspect_python", {"target": "project"})["ok"] is True
    assert risk.risk_class("introspect_python") == "READ_ONLY"
    assert risk.risk_class("list_palette") == "READ_ONLY"
    assert risk.risk_class("edit_table") == "DESTRUCTIVE"
    assert risk.risk_class("load_tox") == "DESTRUCTIVE"


def test_stable_error_codes_and_mcp_is_error(bridge, monkeypatch):
    br, td = bridge
    proj = td.root.op("/project1")
    n = proj.create("noiseTOP", "n")
    n.par._add(FakePar("extend", "hold", "hold", style="Menu", menuNames=["hold", "zero"], owner=n))

    assert br["_run_tool"]("get_node", {"path": "/project1/nope"})["error_code"] == "not_found"
    assert br["_run_tool"]("no_such_tool", {})["error_code"] == "unknown_tool"
    assert br["_run_tool"]("set_parameters", {"path": n.path, "params": {"boguspar": 1}})["error_code"] == "unknown_parameter"
    assert br["_run_tool"]("set_parameters", {"path": n.path, "params": {"extend": "nope"}})["error_code"] == "invalid_menu"

    # recovery.attach_recovery sets error_code
    err = recovery.attach_recovery({"ok": False, "error": "node not found: /project1/x"})
    assert err["error_code"] == "not_found" and "recovery" in err

    # server_live._live_call_tool emits is_error=True on ok=False
    monkeypatch.setitem(server_live.TOOL_REGISTRY, "get_node", lambda _a: {"ok": False, "error_code": "not_found", "error": "not found"})
    params = types.SimpleNamespace(name="get_node", arguments={"path": "/project1/nope"})
    res = asyncio.run(server_live._live_call_tool(None, params))
    assert getattr(res, "is_error", False) is True
    payload = json.loads(res.content[0].text)
    assert payload["error_code"] == "not_found"


def test_capture_grid_multi_wraps_and_cleans_tile_pngs(bridge, tmp_path, monkeypatch):
    br, td = bridge
    proj = td.root.op("/project1")
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))

    # Empty paths wrapped with error_code
    bad = br["_capture_grid_multi"]({"paths": []})
    assert bad["ok"] is False and bad["error_code"] == "invalid_argument"

    class _FakeArr:
        def __init__(self, shape):
            self.shape = shape
        def __setitem__(self, _k, _v):
            return None

    fake_np = types.ModuleType("numpy")
    fake_np.uint8 = "uint8"
    fake_np.full = lambda shape, _fill, dtype=None: _FakeArr(shape)
    fake_cv2 = types.ModuleType("cv2")
    fake_cv2.IMREAD_COLOR = 1
    fake_cv2.INTER_AREA = 3
    fake_cv2.FONT_HERSHEY_SIMPLEX = 0
    fake_cv2.LINE_AA = 16
    fake_cv2.imread = lambda _p, _f=1: _FakeArr((32, 32, 3))
    fake_cv2.resize = lambda _img, size, interpolation=None: _FakeArr((size[1], size[0], 3))
    fake_cv2.rectangle = lambda *_a, **_kw: None
    fake_cv2.putText = lambda *_a, **_kw: None
    fake_cv2.imwrite = lambda p, _arr: (open(p, "wb").close() or True)
    monkeypatch.setitem(sys.modules, "numpy", fake_np)
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)

    tops = []
    for i in range(2):
        t = proj.create("noiseTOP", f"cg{i}")
        t.save = lambda p: open(p, "wb").close()
        tops.append(t.path)

    res = br["_capture_grid_multi"]({"paths": tops, "tile_width": 128})
    assert res["ok"] is True and res["file"] and os.path.exists(res["file"])
    cap_dir = os.path.dirname(res["file"])
    leftovers = [f for f in os.listdir(cap_dir) if f.startswith("capture_") and not f.startswith("capture_grid_")]
    assert leftovers == []


def test_wire_insert_preserves_output_index_and_rolls_back(bridge):
    br, td = bridge
    proj = td.root.op("/project1")
    src = proj.create("noiseTOP", "src")
    dst = proj.create("nullTOP", "dst")
    src.outputConnectors.append(type(src.outputConnectors[0])(src, 1))
    dst.inputConnectors[0].connect(src.outputConnectors[1])

    ok = br["_do_wire_insert"](src.path, dst.path, "levelTOP", name="mid_ok")
    assert ok["ok"] is True and ok["from_output"] == 1
    mid = proj.op("mid_ok")
    assert mid is not None
    assert mid.inputConnectors[0].connections[0].index == 1

    # Incompatible family splice fails, destroys orphan, and restores original wire.
    def _reject_cross_family(_from_p, to_p, _fo=0, _ti=0):
        if to_p.endswith("bad_chop"):
            return {"ok": False, "error": "incompatible families"}
        return {"ok": True}
    orig_conn = br["_do_connect_nodes"]
    br["_do_connect_nodes"] = lambda fp, tp, fo=0, ti=0: (
        _reject_cross_family(fp, tp, fo, ti) if tp.endswith("bad_chop") else orig_conn(fp, tp, fo, ti)
    )
    try:
        bad = br["_do_wire_insert"](src.path, mid.path, "noiseCHOP", name="bad_chop")
    finally:
        br["_do_connect_nodes"] = orig_conn
    assert bad["ok"] is False
    assert proj.op("bad_chop") is None
    assert mid.inputConnectors[0].connections[0].owner is src
    assert mid.inputConnectors[0].connections[0].index == 1


def test_pulse_momentary_reset_unbind_and_sequence_blocks(bridge):
    br, td = bridge
    proj = td.root.op("/project1")
    trig = proj.create("triggerCHOP", "trig")
    mp = trig.par._add(FakePar("trigger", 0, 0, style="Momentary", owner=trig))
    rp = br["_do_pulse_parameter"](trig.path, "trigger")
    assert rp["ok"] is True and rp["frames"] == 1 and mp.last_pulse_frames == 1

    rp2 = br["_do_pulse_parameter"](trig.path, "trigger", frames=3)
    assert rp2["ok"] is True and rp2["frames"] == 3 and mp.last_pulse_frames == 3

    # reset & unbind
    master = proj.create("constantCHOP", "m")
    master.add_sequence("const", {"name": "", "value": 0.0}, numBlocks=1, materialized=True, min_blocks=1)
    ch = proj.create("constantCHOP", "c")
    ch.add_sequence("const", {"name": "", "value": 0.0}, numBlocks=1, materialized=True, min_blocks=1)
    ch.par._add(FakePar("const", 1, 1, style="Sequence", owner=ch))
    ch.par.const0value.val = 9.0
    ch.par.const0value.expr = "2 + 3"
    r_rst = br["_do_set_parameters"](ch.path, {"const0value": {"reset": True}})
    assert r_rst["ok"] is True
    assert ch.par.const0value.mode == FakeParMode.CONSTANT and ch.par.const0value.eval() == 0.0

    ch.par.const0value.bindExpr = "op('m').par.const0value"
    ch.par.const0value.bindMaster = master.par.const0value
    master.par.const0value.val = 7.5
    r_unb = br["_do_set_parameters"](ch.path, {"const0value": {"unbind": True}})
    assert r_unb["ok"] is True
    assert ch.par.const0value.mode == FakeParMode.CONSTANT and ch.par.const0value.eval() == 7.5

    # Declarative sequence blocks (header par exists on node.par just like TD 2025.33550!)
    assert ch.par["const"] is not None
    r_seq = br["_do_set_parameters"](ch.path, {"const": [{"name": "a", "value": 0.5}, {"name": "b", "value": 1.5}]})
    assert r_seq["ok"] is True, r_seq
    assert ch.seq.const.numBlocks == 2
    assert ch.par.const0name.eval() == "a" and ch.par.const1value.eval() == 1.5

    # Newly created tuplet block on glslTOP
    g = proj.create("glslTOP", "g")
    g.add_sequence(
        "vec",
        {"name": "", "valuex": 0.0, "valuey": 0.0, "valuez": 0.0, "valuew": 0.0},
        numBlocks=1, materialized=True, min_blocks=1,
        tuplet_map={f"value{c}": ("value", "XYZW") for c in "xyzw"},
    )
    g.par._add(FakePar("vec", 1, 1, style="Sequence", owner=g))
    r_vec = br["_do_set_parameters"](g.path, {"vec": [{"name": "uA", "value": [1, 2, 3, 4]}, {"name": "uB", "value": [5, 6, 7, 8]}]})
    assert r_vec["ok"] is True, r_vec
    assert g.seq.vec.numBlocks == 2
    assert g.par.vec1valuex.eval() == 5 and g.par.vec1valuew.eval() == 8


def test_execute_python_captures_stdout_and_forwards(bridge, capsys):
    br, _td = bridge
    res = br["_do_execute_python"]("print('hello_wave20')\nresult = 42")
    assert res["ok"] is True and res["result"] == 42
    assert "hello_wave20" in res["stdout"]
    assert "hello_wave20" in capsys.readouterr().out


def test_read_dat_text_and_set_dat_lines_crlf_undo(bridge):
    br, _td = bridge
    proj = _td.root.op("/project1")
    d = proj.create("textDAT", "txt")
    d.text = "line1\r\nline2\r\nline3\r\n"

    rd = br["_do_read_dat"](d.path, start_line=2, end_line=3)
    assert rd["ok"] is True and rd["format"] == "text"
    assert rd["total_lines"] == 3 and rd["sha256"]
    assert [ln["line"] for ln in rd["lines"]] == [2, 3]
    assert rd["lines"][0]["text"] == "line2"

    wr = br["_run_tool"]("set_dat_text", {"path": d.path, "mode": "lines", "start_line": 2, "end_line": 2, "text": "REPLACED"})
    assert wr["ok"] is True
    assert d.text == "line1\r\nREPLACED\r\nline3\r\n"

    # Undo/redo via ui.undo callback
    assert br["_run_tool"]("undo", {"action": "undo"})["ok"] is True
    assert d.text == "line1\r\nline2\r\nline3\r\n"
    assert br["_run_tool"]("undo", {"action": "redo"})["ok"] is True
    assert d.text == "line1\r\nREPLACED\r\nline3\r\n"


def test_read_pop_unknown_counts_and_project_info_and_root_perf(bridge):
    br, td = bridge
    proj = td.root.op("/project1")
    p = proj.create("noisePOP", "pop1")
    p.numPoints = -1
    p.numPrims = -1
    rp = br["_do_read_pop"](p.path)
    assert rp["ok"] is True
    assert rp["numPoints"] is None and rp["numPoints_unknown"] is True
    assert rp["numPrims"] is None and rp["numPrims_unknown"] is True
    assert "values_skipped" in rp

    # project_info context fields
    info = br["_do_project_info"]()
    assert info["ok"] is True
    assert "project_folder" in info and "project_path" in info
    assert "active_network" in info
    if "root" in br and getattr(br["root"], "time", None) is not None:
        assert "playing" in info
    if "absTime" in br:
        assert "frame" in info

    # root get_performance excludes /sys, /ui, /local by default
    sys_comp = td.root.create("baseCOMP", "sys")
    sys_comp.create("noiseTOP", "sys_noise")
    proj.create("noiseTOP", "user_noise")
    perf_user = br["_do_get_performance"]("/")
    paths_user = [r["path"] for r in perf_user["cooks"]]
    assert any("user_noise" in x for x in paths_user)
    assert not any(x.startswith("/sys") for x in paths_user)

    perf_all = br["_do_get_performance"]("/", include_system=True)
    paths_all = [r["path"] for r in perf_all["cooks"]]
    assert any(x.startswith("/sys") for x in paths_all)


def test_edit_table_crud_and_cas(bridge):
    br, td = bridge
    proj = td.root.op("/project1")
    tbl = proj.create("tableDAT", "tbl")

    r1 = br["_run_tool"]("edit_table", {"path": tbl.path, "action": "set_rows", "values": [["k", "v"], ["a", "1"], ["b", "2"]]})
    assert r1["ok"] is True and r1["numRows"] == 3 and r1["numCols"] == 2
    r2 = br["_run_tool"]("edit_table", {"path": tbl.path, "action": "set_cell", "row": 1, "col": "v", "value": "99", "expected_sha256": r1["sha256"]})
    assert r2["ok"] is True and tbl[1, 1].val == "99"
    # stale CAS refused
    r_bad = br["_run_tool"]("edit_table", {"path": tbl.path, "action": "clear", "expected_sha256": r1["sha256"]})
    assert r_bad["ok"] is False and r_bad["error_code"] == "cas_conflict"
    r3 = br["_run_tool"]("edit_table", {"path": tbl.path, "action": "append_row", "values": ["c", "3"]})
    assert r3["ok"] is True and r3["numRows"] == 4
    r4 = br["_run_tool"]("edit_table", {"path": tbl.path, "action": "delete_row", "row": 1})
    assert r4["ok"] is True and r4["numRows"] == 3
    r5 = br["_run_tool"]("edit_table", {"path": tbl.path, "action": "clear"})
    assert r5["ok"] is True and r5["numRows"] == 0


def test_introspect_python_and_palette_load_tox(bridge, tmp_path):
    br, td = bridge
    proj = td.root.op("/project1")
    n = proj.create("noiseTOP", "n")

    r_op = br["_do_introspect_python"](n.path, pattern="save")
    assert r_op["ok"] is True and any(m["name"] == "save" for m in r_op["members"])

    r_bad = br["_do_introspect_python"]("os")
    assert r_bad["ok"] is False

    # Palette & load_tox
    pal_dir = tmp_path / "Samples" / "Palette" / "Generators"
    pal_dir.mkdir(parents=True)
    tox_file = pal_dir / "checker.tox"
    tox_file.write_bytes(b"TOX")
    td.app.samplesFolder = str(tmp_path / "Samples")

    lst = br["_do_list_palette"](query="check")
    assert lst["ok"] is True and lst["count"] == 1
    assert lst["items"][0]["palette"] == "Generators/checker"

    trav = br["_do_load_tox"](proj.path, palette="../secret")
    assert trav["ok"] is False

    loaded = br["_do_load_tox"](proj.path, palette="Generators/checker", name="my_checker", nodeX=120, nodeY=40)
    assert loaded["ok"] is True and loaded["name"] == "my_checker"
    assert loaded["source"] == "palette:Generators/checker"


def test_discover_pid_alive_prune_and_parallel_dedup(tmp_path, monkeypatch):
    monkeypatch.setenv("TD_MCP_HOME", str(tmp_path))
    assert discover.pid_alive(os.getpid()) is True
    assert discover.pid_alive(0) is False
    assert discover.pid_alive(-1) is False

    fp = tmp_path / "instances.json"
    fp.write_text(json.dumps({
        "127.0.0.1:9981": {"host": "127.0.0.1", "port": 9981, "pid": os.getpid()},
        "127.0.0.1:9982": {"host": "127.0.0.1", "port": 9982, "pid": 99999999},
    }), encoding="utf-8")
    removed = discover.prune_stale_registry(str(fp))
    assert removed == 1
    assert len(discover.read_registry(str(fp))) == 1

    # Duplicate localhost / 127.0.0.1 reporting same started_at+pid deduplicated
    found = discover.discover_instances(
        hosts=["127.0.0.1", "localhost"],
        ports=[9981],
        probe=lambda _h, p, _t: {"ok": True, "started_at": 123.0, "pid": 42} if p == 9981 else None,
    )
    assert len(found) == 1


def test_wiki_ingest_strips_navbox():
    html = (
        '<div id="mw-content-text"><div class="mw-parser-output">'
        '<h2><span class="mw-headline" id="Summary">Summary</span></h2>'
        '<p>Real operator documentation paragraph with enough length to survive minimum page filter checks.</p>'
        '<table><tr><th class="navBox">CHOPs</th></tr>'
        '<tr><td><span class="catList navigation-not-searchable">Ableton Link</span>'
        ' \u2022 <span class="catList navigation-not-searchable">Analyze</span></td></tr></table>'
        '</div></div>'
    )
    parsed = wiki_ingest.parse_page(html, "Test_CHOP.htm")
    assert parsed is not None
    joined = " ".join(s["text"] for s in parsed["sections"])
    assert "Real operator documentation" in joined
    assert "Ableton Link" not in joined


def test_retriever_cache_and_integrity_issues(tmp_path, monkeypatch):
    chunks_p = tmp_path / "chunks.jsonl"
    receipt_p = tmp_path / "receipt.json"
    embed_p = tmp_path / "embed.jsonl"
    chunks_p.write_text(json.dumps({"id": "c1", "title": "Blur TOP", "text": "blur top filter size"}) + "\n", encoding="utf-8")
    monkeypatch.setattr(retriever, "DEFAULT_RECEIPT", str(receipt_p))
    monkeypatch.setattr(retriever, "DEFAULT_EMBED", str(embed_p))
    retriever.clear_retriever_cache()

    # Without a receipt file at tmp_path/receipt.json, cache hits cleanly and integrity_issues is empty.
    monkeypatch.setattr(retriever, "load_receipt", lambda path=None: None)
    r1 = retriever.build_retriever(str(chunks_p))
    r2 = retriever.build_retriever(str(chunks_p))
    assert r1.index is r2.index
    assert r1.integrity_issues == []

    # Writing a mismatched receipt invalidates cache and exposes integrity_issues.
    receipt_p.write_text(json.dumps({"chunks": "0" * 64}), encoding="utf-8")
    monkeypatch.setattr(retriever, "load_receipt", lambda path=None: json.loads(receipt_p.read_text(encoding="utf-8")))
    r3 = retriever.build_retriever(str(chunks_p))
    assert r3.index.N == 0 and len(r3.integrity_issues) == 1
    retriever.clear_retriever_cache()
