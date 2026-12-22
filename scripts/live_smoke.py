#!/usr/bin/env python3
"""Use TD_MCP the way an agent does, and check that it works.

TD_MCP exists to be driven by an AI agent, so "it works" means: an MCP client
can start the servers, read the instructions and tools, and get correct
results back -- not that the handlers pass unit tests. This script is that
client. It speaks MCP over stdio to

  * ``td-mcp-offline --mcp``   (no TouchDesigner needed), and
  * ``td-mcp-live``            -> bridge -> the running TEST-01 project,

and builds, inspects, captures and cleans up a small network through the same
tools an agent calls. Start TouchDesigner first:

    python scripts/td_live.py launch      # or: deploy, after changing bridge/
    python scripts/live_smoke.py          # add --offline-only without TD

Exit status is non-zero when any check fails. Everything it creates lives in
/project1/zz_live_smoke and is deleted at the end.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import td_live  # noqa: E402  (token + bridge version helpers)

RESULTS: list[tuple[str, bool]] = []
SCRATCH = "/project1/zz_live_smoke"


def check(label: str, cond, detail=None) -> None:
    RESULTS.append((label, bool(cond)))
    extra = "" if cond or detail is None else "\n      -> " + json.dumps(detail, default=str)[:500]
    print(f"[{'PASS' if cond else 'FAIL'}] {label}{extra}")


def _text(result) -> dict:
    """The JSON payload of a tool result (first text block)."""
    for block in result.content:
        if getattr(block, "type", None) == "text":
            try:
                return json.loads(block.text)
            except ValueError:
                return {"_text": block.text}
    return {}


def _server(module: str, *args: str) -> StdioServerParameters:
    env = dict(os.environ, TD_MCP_AUTH_TOKEN=td_live.token(), PYTHONIOENCODING="utf-8")
    return StdioServerParameters(command=sys.executable, args=["-m", module, *args],
                                 env=env, cwd=str(ROOT))


async def offline() -> None:
    async with stdio_client(_server("td_mcp.server_offline", "--mcp")) as (r, w):
        async with ClientSession(r, w) as s:
            init = await s.initialize()
            check("offline: instructions sent at initialize",
                  "describe_op_type" in (getattr(init, "instructions", "") or ""))
            names = {t.name for t in (await s.list_tools()).tools}
            check("offline: td_describe_op_type advertised", "td_describe_op_type" in names)
            out = _text(await s.call_tool("td_describe_op_type",
                                          {"op_type": "blurTOP", "pattern": "filter size"}))
            check("offline: Blur TOP 'Filter Size' is `size`",
                  [p["name"] for p in out.get("parameters", [])] == ["size"], out)
            spec = {"operators": [{"name": "l", "type": "levelTOP",
                                   "parameters": {"clampinput": "bogus", "brightness": 1.2}}]}
            res = await s.call_tool("td_validate_build", {"spec": json.dumps(spec)})
            text = json.dumps(_text(res))
            check("offline: validator catches a bad menu value and a friendly name",
                  "MENU_INVALID" in text and "PARAM_RENAMED" in text, text[:400])
            # Saved project files, read with TouchDesigner's own toeexpand.
            toe = ROOT.parent / "TD_MCP_TESTS" / "TEST-01" / "NewProject.toe"
            if toe.exists():
                info = _text(await s.call_tool("td_project_read", {"file": str(toe)}))
                check("offline: td_project_read summarises a saved .toe",
                      info.get("ok") and any(r["path"] == "/project1" for r in info.get("roots", [])),
                      {k: info.get(k) for k in ("ok", "error", "roots")})
                net = _text(await s.call_tool("td_project_read", {
                    "file": str(toe), "path": "/project1/feedback_trails"}))
                by = {o["path"].rsplit("/", 1)[-1]: o for o in net.get("operators", [])}
                check("offline: ...lists a network with real opTypes, wires and expressions",
                      by.get("composite_trails", {}).get("type") == "compositeTOP"
                      and by.get("noise_field", {}).get("params", {}).get("tz", {}).get("expr"),
                      {k: net.get(k) for k in ("ok", "error", "count")})
                hit = _text(await s.call_tool("td_project_grep", {"file": str(toe),
                                                                  "pattern": "null_ctrl"}))
                check("offline: td_project_grep finds an expression inside the file",
                      hit.get("count", 0) >= 1, hit)
                # Editing: the result is a NEW file, re-read, the source untouched.
                import tempfile
                before = toe.read_bytes()
                with tempfile.TemporaryDirectory(prefix="td_mcp_smoke_") as tmp:
                    out_toe = Path(tmp) / "edited.toe"
                    res = _text(await s.call_tool("td_project_edit", {
                        "file": str(toe), "out": str(out_toe), "edits": [
                            {"op": "set_params", "path": "/project1/feedback_trails/noise_field",
                             "params": {"period": 6.5}},
                            {"op": "add", "parent": "/project1", "name": "zz_smoke_level",
                             "type": "levelTOP", "params": {"opacity": 0.5}}]}))
                    check("offline: td_project_edit writes a verified new .toe",
                          res.get("ok") and out_toe.is_file() and "verified" in res,
                          {k: res.get(k) for k in ("ok", "error", "out")})
                    again = _text(await s.call_tool("td_project_read", {
                        "file": str(out_toe), "path": "/project1/feedback_trails"}))
                    by2 = {o["path"].rsplit("/", 1)[-1]: o for o in again.get("operators", [])}
                    check("offline: ...and td_project_read sees the edit in it",
                          by2.get("noise_field", {}).get("params", {}).get("period") == 6.5,
                          by2.get("noise_field", {}).get("params"))
                    bad = _text(await s.call_tool("td_project_edit", {
                        "file": str(toe), "out": str(Path(tmp) / "bad.toe"), "edits": [
                            {"op": "set_params", "path": "/project1/feedback_trails/noise_field",
                             "params": {"perod": 2}}]}))
                    check("offline: ...a bad edit writes nothing and names the parameter",
                          bad.get("ok") is False and "period" in (bad.get("did_you_mean") or [])
                          and not (Path(tmp) / "bad.toe").exists(), bad)
                    ext = _text(await s.call_tool("td_project_extract", {
                        "file": str(toe), "path": "/project1/feedback_trails",
                        "out": str(Path(tmp) / "trails.tox")}))
                    check("offline: td_project_extract saves one COMP as a .tox",
                          ext.get("ok") and (Path(tmp) / "trails.tox").is_file(), ext)
                check("offline: the source .toe is byte-for-byte untouched", toe.read_bytes() == before)
            else:
                print("[SKIP] offline: no TEST-01 project file for the .toe reader")


async def live() -> None:
    async with stdio_client(_server("td_mcp.server_live", "--mcp")) as (r, w):
        async with ClientSession(r, w) as s:
            init = await s.initialize()
            check("live: instructions sent at initialize",
                  "describe_op_type" in (getattr(init, "instructions", "") or ""))
            tools = {t.name: t for t in (await s.list_tools()).tools}
            schema = (getattr(tools.get("set_parameters"), "input_schema", None)  # SDK 2.x
                      or getattr(tools.get("set_parameters"), "inputSchema", None) or {})
            from td_mcp.server_live import _TOOL_META
            check(f"live: all {len(_TOOL_META)} tools listed, schemas declare required args",
                  len(tools) == len(_TOOL_META) and schema.get("required") == ["path", "params"],
                  {"count": len(tools), "required": schema.get("required")})
            info = _text(await s.call_tool("project_info", {}))
            want = td_live._repo_bridge_version()
            check(f"live: bridge in TouchDesigner is this repo's ({want})",
                  info.get("bridge_version") == want and "warning" not in info, info)
            d = _text(await s.call_tool("describe_op_type", {"op_type": "lfoCHOP", "pattern": "freq"}))
            check("live: describe_op_type lfoCHOP freq -> frequency",
                  [p["name"] for p in d.get("parameters", [])] == ["frequency"], d)

            await s.call_tool("delete_node", {"path": SCRATCH})  # leftovers from a crashed run
            r0 = _text(await s.call_tool("create_node", {"path": "/project1", "type": "baseCOMP",
                                                         "name": "zz_live_smoke", "nodeX": -1200,
                                                         "nodeY": -1200}))
            check("live: create scratch COMP", r0.get("ok"), r0)
            try:
                for t, n, x in (("noiseTOP", "noise1", 0), ("levelTOP", "level1", 200),
                                ("lfoCHOP", "lfo1", 0)):
                    await s.call_tool("create_node", {"path": SCRATCH, "type": t, "name": n,
                                                      "nodeX": x, "nodeY": -200 if t == "lfoCHOP" else 0})
                c = _text(await s.call_tool("connect_nodes", {"from_path": SCRATCH + "/noise1",
                                                              "to_path": SCRATCH + "/level1"}))
                check("live: connect noise -> level", c.get("ok"), c)
                sp = _text(await s.call_tool("set_parameters", {
                    "path": SCRATCH + "/noise1",
                    "params": {"resolution": [640, 360], "period": {"expr": "2 + 2"}}}))
                gp = _text(await s.call_tool("get_parameters", {
                    "path": SCRATCH + "/noise1", "names": "resolution*,period"}))
                check("live: tuplet write + expression read back as eval()",
                      sp.get("ok") and gp.get("params", {}).get("resolutionw") == 640
                      and gp.get("params", {}).get("period") == 4.0
                      and gp.get("modes", {}).get("period", {}).get("mode") == "EXPRESSION",
                      {"set": sp, "get": gp})
                bad = _text(await s.call_tool("set_parameters", {
                    "path": SCRATCH + "/level1", "params": {"clampinput": "bogus"}}))
                check("live: invalid menu token is reported, not silently kept",
                      bad.get("ok") is False and "valid:" in bad.get("error", ""), bad)
                cap = await s.call_tool("capture_viewport", {"path": SCRATCH + "/lfo1"})
                images = [b for b in cap.content if getattr(b, "type", None) == "image"]
                meta = _text(cap)
                check("live: capturing a CHOP returns an image block the agent can see",
                      images and meta.get("captured_via") == "opviewerTOP"
                      and meta.get("verdict", {}).get("is_black") is False, meta)
                perf = _text(await s.call_tool("get_performance", {"path": SCRATCH}))
                check("live: get_performance in ms with stale marking",
                      perf.get("units") == "ms" and "stale_count" in perf, perf)
                guard = _text(await s.call_tool("delete_node", {"path": "/project1/td_mcp"}))
                check("live: deleting the bridge is refused",
                      guard.get("ok") is False and guard.get("error_code") == "self_path", guard)
                spec = json.loads((ROOT / "examples" / "feedback_trails.json").read_text(encoding="utf-8"))
                await s.call_tool("create_node", {"path": SCRATCH, "type": "baseCOMP", "name": "built",
                                                  "nodeX": 400, "nodeY": 0})
                built = _text(await s.call_tool("build_network", {"spec": spec,
                                                                  "target_parent": SCRATCH + "/built"}))
                check("live: build_network builds the example in one call",
                      built.get("ok") and built.get("created") == len(spec["operators"])
                      and not built.get("cook_errors"), built.get("issues") or built)
                ui = _text(await s.call_tool("ui_state", {}))
                check("live: the editor followed build_network into the built COMP",
                      (built.get("view") or {}).get("network") == SCRATCH + "/built"
                      and (ui.get("panes") or [{}])[0].get("network") == SCRATCH + "/built",
                      {"view": built.get("view"), "pane": (ui.get("panes") or [{}])[0]})
                check("live: ui_state reports the editor pane and window",
                      ui.get("ok") and ui.get("panes") and ui.get("window"), ui)
                shown = _text(await s.call_tool("show_in_editor", {
                    "path": SCRATCH + "/built/out1", "message": "live_smoke was here"}))
                after = _text(await s.call_tool("ui_state", {}))
                check("live: show_in_editor moves the editor and selects the operator",
                      shown.get("ok") and after["panes"][0].get("current") == SCRATCH + "/built/out1",
                      {"shown": shown, "pane": after.get("panes")})
                shot = await s.call_tool("screenshot", {"path": SCRATCH + "/built/out1"})
                smeta = _text(shot)
                check("live: screenshot of a viewer window returns an image block",
                      any(getattr(b, "type", None) == "image" for b in shot.content)
                      and (smeta.get("window") or "").startswith(SCRATCH + "/built/out1"),
                      {k: smeta.get(k) for k in ("ok", "window", "error")})
                denied = _text(await s.call_tool("screenshot", {"target": "td"}))
                check("live: a whole-window screenshot needs allow_other_apps",
                      denied.get("error_code") == "consent_needed", denied)
                errs = _text(await s.call_tool("get_errors", {"path": SCRATCH, "recurse": True}))
                check("live: get_errors recurse answers", errs.get("ok"), errs)
                wild = _text(await s.call_tool("delete_node", {"path": SCRATCH + "/noise*"}))
                check("live: a wildcard path is refused, not resolved to one match",
                      wild.get("error_code") == "wildcard_path", wild)
                await s.call_tool("set_parameters", {"path": SCRATCH + "/level1",
                                                     "params": {"opacity": {"expr": "op('nope').par.x"}}})
                health = _text(await s.call_tool("health", {"path": SCRATCH}))
                kinds = {f["kind"] for f in health.get("findings", [])}
                check("live: health reports a dead expression get_errors cannot see yet",
                      health.get("ok") and "dead-expression" in kinds, health)
                note = _text(await s.call_tool("annotate", {
                    "action": "create", "path": SCRATCH, "title": "smoke",
                    "around": ["noise1", "level1"]}))
                listed = _text(await s.call_tool("annotate", {"action": "list", "path": SCRATCH}))
                check("live: annotate creates a box and lists it",
                      note.get("ok") and listed.get("count") == 1, {"note": note, "list": listed})
                seq = _text(await s.call_tool("describe_op_type", {"op_type": "primitivePOP",
                                                                   "pattern": "pt0pos*"}))
                check("live: describe_op_type lists sequence blocks a fresh instance hides",
                      [p["name"] for p in seq.get("parameters", [])] == ["pt0posx", "pt0posy", "pt0posz"],
                      seq)
                # Wave 18 / v1.21.0 checks
                cp_add = _text(await s.call_tool("edit_custom_parameters", {
                    "path": SCRATCH, "action": "add", "page": "Smoke",
                    "name": "Gain", "style": "Float", "default": 0.75, "min": 0.0, "max": 2.0}))
                cp_list = _text(await s.call_tool("edit_custom_parameters", {
                    "path": SCRATCH, "action": "list"}))
                cp_upd = _text(await s.call_tool("edit_custom_parameters", {
                    "path": SCRATCH, "action": "update", "name": "Gain", "val": 1.5}))
                cp_rm = _text(await s.call_tool("edit_custom_parameters", {
                    "path": SCRATCH, "action": "remove", "name": "Gain"}))
                cp_rmp = _text(await s.call_tool("edit_custom_parameters", {
                    "path": SCRATCH, "action": "remove_page", "page": "Smoke"}))
                check("live: edit_custom_parameters full lifecycle",
                      cp_add.get("ok") and cp_list.get("ok") and cp_upd.get("ok")
                      and cp_rm.get("ok") and cp_rmp.get("ok"),
                      {"add": cp_add, "upd": cp_upd, "rm": cp_rm, "rmp": cp_rmp})
                await s.call_tool("create_node", {"path": SCRATCH, "type": "textDAT", "name": "smoke_dat"})
                dat_rep = _text(await s.call_tool("set_dat_text", {
                    "path": SCRATCH + "/smoke_dat", "text": "alpha beta gamma", "mode": "replace"}))
                dat_pat = _text(await s.call_tool("set_dat_text", {
                    "path": SCRATCH + "/smoke_dat", "text": "", "mode": "patch",
                    "find": "beta", "replace": "delta_needle"}))
                check("live: set_dat_text mode=patch works",
                      dat_rep.get("ok") and dat_pat.get("ok") and dat_pat.get("mode") == "patch",
                      {"rep": dat_rep, "pat": dat_pat})
                sn = _text(await s.call_tool("search_network", {
                    "path": SCRATCH, "pattern": "delta_needle", "scope": "dat"}))
                check("live: search_network finds patched DAT text",
                      sn.get("ok") and sn.get("count", 0) >= 1, sn)
                await s.call_tool("create_node", {"path": SCRATCH, "type": "baseCOMP", "name": "ext_host"})
                reinit = _text(await s.call_tool("reinit_extensions", {"path": SCRATCH + "/ext_host"}))
                check("live: reinit_extensions succeeds on clean COMP",
                      reinit.get("ok") is True and not reinit.get("errors"), reinit)
                dlgs = _text(await s.call_tool("list_dialogs", {}))
                check("live: list_dialogs runs cleanly on HTTP thread",
                      dlgs.get("ok") is True and isinstance(dlgs.get("dialogs"), list), dlgs)
                top_cap = await s.call_tool("capture_viewport", {
                    "path": SCRATCH + "/noise1", "width": 320})
                tmeta = _text(top_cap)
                check("live: TOP capture_viewport uses td_mcp_captures with width=320",
                      tmeta.get("ok") and "td_mcp_captures" in (tmeta.get("file") or ""), tmeta)
                res_proj = await s.read_resource("td://project/")
                res_txt = res_proj.contents[0].text if res_proj.contents else "{}"
                res_data = json.loads(res_txt)
                check("live: td://project/ resource reads project metadata",
                      isinstance(res_data, dict) and res_data.get("ok") is not False, res_data)
                # Wave 19 / v1.22.0 checks
                tp_clear = _text(await s.call_tool("clear_textport", {}))
                await s.call_tool("execute_python", {"code": "print('v122_textport_smoke'); result = True"})
                tp_read = _text(await s.call_tool("read_textport", {"pattern": "v122_textport_smoke"}))
                check("live: read_textport captures stdout and clear_textport clears it",
                      tp_clear.get("ok") and tp_read.get("ok") and tp_read.get("count", 0) >= 1,
                      {"clear": tp_clear, "read": tp_read})
                u_st = _text(await s.call_tool("undo", {"action": "status"}))
                check("live: undo status reads live undo/redo stacks",
                      u_st.get("ok") and isinstance(u_st.get("undo_stack"), list), u_st)
                dep = _text(await s.call_tool("get_dependencies", {
                    "path": SCRATCH + "/noise1", "direction": "both", "scope": SCRATCH}))
                check("live: get_dependencies reports downstream wire",
                      dep.get("ok") and any(SCRATCH + "/level1" in d.get("path", "") for d in dep.get("downstream", [])),
                      dep)
                wi = _text(await s.call_tool("wire_insert", {
                    "from_path": SCRATCH + "/noise1", "to_path": SCRATCH + "/level1",
                    "op_type": "nullTOP", "name": "spliced_null"}))
                check("live: wire_insert splices operator between connected siblings",
                      wi.get("ok") and wi.get("path") == SCRATCH + "/spliced_null", wi)
                grid = await s.call_tool("capture_grid", {
                    "paths": [SCRATCH + "/noise1", SCRATCH + "/level1", SCRATCH + "/lfo1"],
                    "tile_width": 200})
                gmeta = _text(grid)
                g_imgs = [b for b in grid.content if getattr(b, "type", None) == "image"]
                check("live: capture_grid stitches multi-family operators into image block",
                      gmeta.get("ok") and gmeta.get("count") == 3 and bool(g_imgs), gmeta)
                strip = await s.call_tool("observe", {
                    "path": SCRATCH + "/built/out1", "frames": 3, "strip": True})
                stmeta = _text(strip)
                s_imgs = [b for b in strip.content if getattr(b, "type", None) == "image"]
                check("live: observe(strip=true) returns horizontal filmstrip PNG",
                      stmeta.get("ok") and stmeta.get("strip") is True and bool(s_imgs), stmeta)
                # Undo/redo round-trip on a harmless node creation
                await s.call_tool("create_node", {"path": SCRATCH, "type": "nullTOP", "name": "undo_probe"})
                u_do = _text(await s.call_tool("undo", {"action": "undo", "steps": 1}))
                u_re = _text(await s.call_tool("undo", {"action": "redo", "steps": 1}))
                check("live: undo/redo steps outside startBlock cleanly",
                      u_do.get("ok") and u_do.get("performed") == 1
                      and u_re.get("ok") and u_re.get("performed") == 1,
                      {"undo": u_do, "redo": u_re})
                # Save project to a temp .toe, then restore session pointer back to TEST-01
                import tempfile as _tf
                orig = _text(await s.call_tool("execute_python", {
                    "code": "result = {'folder': project.folder, 'name': project.name}"}))
                orig_info = orig.get("result") or {}
                orig_folder = orig_info.get("folder")
                orig_name = orig_info.get("name")
                tmp_toe = str(Path(_tf.gettempdir()) / "td_mcp_v122_smoke.toe")
                sp_res = _text(await s.call_tool("save_project", {"path": tmp_toe, "overwrite": True}))
                sp_ok = bool(sp_res.get("ok")) and Path(tmp_toe).exists()
                if orig_folder and orig_name:
                    orig_full = str(Path(orig_folder) / orig_name)
                    await s.call_tool("save_project", {"path": orig_full, "overwrite": True})
                for cand in Path(_tf.gettempdir()).glob("td_mcp_v122_smoke*.toe"):
                    try:
                        cand.unlink()
                    except OSError:
                        pass
                check("live: save_project writes a verified .toe file", sp_ok, sp_res)
                from td_mcp import discover as _disc
                found_inst = _disc.discover_instances(
                    hosts=["127.0.0.1"], ports=[td_live.PORT],
                    probe=_disc.http_probe, include_registry=True)
                check("live: discover finds running bridge via registry + HTTP probe",
                      any(i["port"] == td_live.PORT for i in found_inst), found_inst)
                # Wave 20 / v1.23.0 checks
                pi_v = _text(await s.call_tool("project_info", {}))
                check("live: project_info exposes project_folder and project_path",
                      pi_v.get("ok") and bool(pi_v.get("project_folder")) and bool(pi_v.get("project_path")), pi_v)
                ep_out = _text(await s.call_tool("execute_python", {
                    "code": "print('hello_v123')\nresult = 123"}))
                check("live: execute_python captures stdout",
                      ep_out.get("ok") and ep_out.get("result") == 123 and "hello_v123" in (ep_out.get("stdout") or ""), ep_out)
                # Text DAT read_dat + set_dat_text(mode='lines') + ui.undo callback
                await s.call_tool("create_node", {"path": SCRATCH, "type": "textDAT", "name": "txt_v123"})
                await s.call_tool("set_dat_text", {"path": SCRATCH + "/txt_v123", "text": "a\nb\nc\n"})
                rd_t = _text(await s.call_tool("read_dat", {"path": SCRATCH + "/txt_v123", "start_line": 2, "end_line": 2}))
                await s.call_tool("set_dat_text", {
                    "path": SCRATCH + "/txt_v123", "mode": "lines", "start_line": 2, "end_line": 2, "text": "B_EDIT"})
                rd_after = _text(await s.call_tool("read_dat", {"path": SCRATCH + "/txt_v123"}))
                await s.call_tool("undo", {"action": "undo", "steps": 1})
                rd_undone = _text(await s.call_tool("read_dat", {"path": SCRATCH + "/txt_v123"}))
                check("live: read_dat text slice, set_dat_text lines, and undo callback",
                      rd_t.get("format") == "text" and rd_t.get("text") == "b"
                      and "B_EDIT" in (rd_after.get("text") or "")
                      and "B_EDIT" not in (rd_undone.get("text") or "")
                      and "b" in (rd_undone.get("text") or ""),
                      {"slice": rd_t, "after": rd_after, "undone": rd_undone})
                # Table DAT edit_table
                await s.call_tool("create_node", {"path": SCRATCH, "type": "tableDAT", "name": "tbl_v123"})
                et1 = _text(await s.call_tool("edit_table", {
                    "path": SCRATCH + "/tbl_v123", "action": "set_rows", "values": [["k", "v"], ["x", "1"]]}))
                et2 = _text(await s.call_tool("edit_table", {
                    "path": SCRATCH + "/tbl_v123", "action": "set_cell", "row": 1, "col": "v", "value": "99"}))
                et3 = _text(await s.call_tool("edit_table", {
                    "path": SCRATCH + "/tbl_v123", "action": "append_row", "values": ["y", "2"]}))
                et4 = _text(await s.call_tool("edit_table", {
                    "path": SCRATCH + "/tbl_v123", "action": "delete_row", "row": 1}))
                tbl_rows = _text(await s.call_tool("read_dat", {"path": SCRATCH + "/tbl_v123", "format": "rows"}))
                check("live: edit_table CRUD verified via read_dat(rows)",
                      et1.get("ok") and et2.get("ok") and et3.get("ok") and et4.get("ok")
                      and tbl_rows.get("rows") == [["k", "v"], ["y", "2"]],
                      {"rows": tbl_rows, "et4": et4})
                # reset, unbind, and sequence blocks
                await s.call_tool("create_node", {"path": SCRATCH, "type": "constantCHOP", "name": "seq_c"})
                await s.call_tool("set_parameters", {
                    "path": SCRATCH + "/seq_c",
                    "params": {"const": [{"name": "a", "value": 0.5}, {"name": "b", "value": 1.5}]}})
                gp_seq = _text(await s.call_tool("get_parameters", {
                    "path": SCRATCH + "/seq_c", "names": "const0name,const1value"}))
                await s.call_tool("create_node", {"path": SCRATCH, "type": "glslTOP", "name": "seq_g"})
                sv_g = _text(await s.call_tool("set_parameters", {
                    "path": SCRATCH + "/seq_g",
                    "params": {"vec": [{"name": "uA", "value": [1, 2, 3, 4]}]}}))
                gp_rst = _text(await s.call_tool("set_parameters", {
                    "path": SCRATCH + "/seq_c", "params": {"const1value": {"reset": True}}}))
                check("live: set_parameters sequence blocks (constantCHOP + glslTOP) and reset",
                      gp_seq.get("params", {}).get("const0name") == "a"
                      and float(gp_seq.get("params", {}).get("const1value", 0)) == 1.5
                      and sv_g.get("ok") is True and gp_rst.get("ok") is True,
                      {"seq": gp_seq, "glsl": sv_g, "rst": gp_rst})
                # Momentary pulse_parameter
                await s.call_tool("create_node", {"path": SCRATCH, "type": "triggerCHOP", "name": "trig_v123"})
                mp_res = _text(await s.call_tool("pulse_parameter", {
                    "path": SCRATCH + "/trig_v123", "param": "trigger"}))
                check("live: pulse_parameter auto-holds Momentary parameter for 1 frame",
                      mp_res.get("ok") and mp_res.get("frames") == 1, mp_res)
                # introspect_python
                ip_cls = _text(await s.call_tool("introspect_python", {"target": "TOP", "pattern": "save"}))
                ip_op = _text(await s.call_tool("introspect_python", {"target": SCRATCH + "/noise1", "pattern": "save"}))
                check("live: introspect_python inspects TD class and live op",
                      ip_cls.get("ok") and any(m["name"] == "save" for m in ip_cls.get("members", []))
                      and ip_op.get("ok") and any(m["name"] == "save" for m in ip_op.get("members", [])),
                      {"cls": ip_cls.get("count"), "op": ip_op.get("count")})
                # list_palette + load_tox
                lp = _text(await s.call_tool("list_palette", {"query": "checker"}))
                lt = _text(await s.call_tool("load_tox", {
                    "parent_path": SCRATCH, "palette": "Generators/checker", "name": "pal_checker"}))
                check("live: list_palette and load_tox load built-in Palette .tox",
                      lp.get("ok") and lp.get("count", 0) >= 1 and lt.get("ok") and lt.get("name") == "pal_checker",
                      {"lp": lp.get("count"), "lt": lt})
                # root get_performance excludes /sys and /ui
                pf_root = _text(await s.call_tool("get_performance", {"path": "/", "limit": 50}))
                pf_paths = [c.get("path", "") for c in pf_root.get("cooks", [])]
                check("live: get_performance('/') excludes /sys and /ui by default",
                      pf_root.get("ok") and not any(p.startswith(("/sys", "/ui", "/local")) for p in pf_paths),
                      {"count": pf_root.get("count"), "sample": pf_paths[:5]})
                # Missing node returns stable error_code + MCP is_error=True (SDK v2 snake_case)
                miss_res = await s.call_tool("get_node", {"path": SCRATCH + "/definitely_missing"})
                miss_json = _text(miss_res)
                is_err = bool(getattr(miss_res, "is_error", False) or getattr(miss_res, "isError", False))
                check("live: failed tool returns error_code='not_found' and MCP is_error=True",
                      is_err and miss_json.get("error_code") == "not_found",
                      {"is_error": getattr(miss_res, "is_error", None),
                       "isError": getattr(miss_res, "isError", None),
                       "payload": miss_json})
            finally:
                done = _text(await s.call_tool("delete_node", {"path": SCRATCH}))
                check("live: cleanup", done.get("ok"), done)


def main() -> int:
    asyncio.run(offline())
    if "--offline-only" not in sys.argv:
        if td_live.status() is None:
            print("[SKIP] live: no bridge on port %d -- run `python scripts/td_live.py launch`"
                  % td_live.PORT)
            RESULTS.append(("live: bridge reachable", False))
        else:
            asyncio.run(live())
    passed = sum(ok for _, ok in RESULTS)
    print(f"\n{passed}/{len(RESULTS)} agent-path checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
