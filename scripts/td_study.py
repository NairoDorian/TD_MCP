#!/usr/bin/env python3
"""Read any downloaded .toe/.tox from inside TouchDesigner: every operator, every DAT.

A project or component someone else made is studied best from inside a running
TouchDesigner: evaluated parameters, cook times, errors, and every DAT's text
(where the craft usually lives). This script attaches TD_MCP's bridge to a copy
of each file and has TouchDesigner dump all of it, with no mouse involved:

  - a ``.toe``: copied with TEST-01's bridge files beside it; the bridge
    component (lifted once from TEST-01 with ``toe_writer.extract``) is
    inserted offline into the copy's top component (``/project1``, or the
    first other one) with ``toe_writer.edit``; TouchDesigner opens the copy
    through ``td_live``, the project cooks a few seconds, is dumped, and closes
    without saving;
  - a ``.tox``: one host (a copy of TEST-01) loads each file with
    ``loadTox``, dumps it, and destroys it.

    python scripts/td_study.py toe [--with-siblings] <out folder> <file.toe> [...]
    python scripts/td_study.py tox <out folder> <file.tox> [...]

Pass ``--with-siblings`` with ``toe`` when a project loads compiled C++
plugins (``__Plugins__/``), external scripts, or media relative to
``project.folder``: sibling directories are linked into the temporary work
folder via NTFS junctions (or symlinks on POSIX) and unlinked safely before
cleanup, so the original folder and ``.toe`` are never modified.

Each dump is ``<out>/<folder>__<file>/dump.json``: every operator with its type,
wires, and comment; its non-default parameters (evaluated value, expression,
bind); a DAT's text or table; errors and warnings; cook times (total, CPU, GPU);
a TOP's size and format; a CHOP's channels and samples; a SOP's or POP's points
and primitives; a COMP's custom pages and extensions. Up to twelve output TOPs
are saved beside it as PNG. Work happens on copies in ``TD_STUDY_WORK``
(default ``~/tdstudy``, kept short: toeexpand drops paths past 260 characters);
an original is never opened or changed.

What the first study met (2026-12-02, 79 files from Patreon creators):
  - opening a project runs its scripts: open only files you trust;
  - a compiled plugin (a C++ custom operator) is not inside the file: its node
    reports the plugin missing, and the network around it still reads;
  - ``execute_python`` forbids the ``open`` builtin: the dump writes with
    ``pathlib``;
  - ``loadTox`` returns None for a file it cannot find, and TouchDesigner
    resolves a relative path from its own project folder: paths are made
    absolute and stripped here (a list read in Git Bash from Windows Python
    keeps each line's carriage return);
  - a private or encrypted component refuses to load or loads as one operator.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
#: The port the study's own TouchDesigner serves its bridge on, apart from anyone's session on
#: 9980. td_live reuses whatever bridge answers on its port, so a study on 9980 once loaded a
#: downloaded component into another session's TouchDesigner (2026-12-02). Set before td_live is
#: imported, which reads the port then. The bridge component has a Port parameter of its own,
#: which it writes into the environment when it starts (bootstrap.py), so each copy the study
#: opens gets that parameter set too (`_bridge_on_study_port`).
STUDY_PORT = os.environ.get("TD_STUDY_PORT", "9987")
os.environ["TD_MCP_PORT"] = STUDY_PORT
import td_live  # noqa: E402
from td_mcp import toe_reader  # noqa: E402
from td_mcp import toe_writer  # noqa: E402

TEST01 = ROOT.parent / "TD_MCP_TESTS" / "TEST-01"
WORK = Path(os.environ.get("TD_STUDY_WORK") or Path.home() / "tdstudy")
BRIDGE_FILES = ["td_mcp_bridge.py", "td_mcp_agent.py", "chat_ui.html", "bootstrap.py"]

# Runs inside TouchDesigner through execute_python. `safe` calls what TouchDesigner
# exposes as a method (cpuCookTime, numPoints) and returns None where a member does
# not apply to an operator.
DUMP_CODE = r'''
import json, os, pathlib
root = op(%(root)r)
skip = %(skip)r
out_dir = %(out)r
os.makedirs(out_dir, exist_ok=True)
def safe(f, default=None):
    try:
        value = f()
        if callable(value):
            value = value()
        return value
    except Exception:
        return default
records, saved = [], []
for o in [root] + list(root.findChildren(depth=None)):
    if any(o.path == s or o.path.startswith(s + '/') for s in skip):
        continue
    r = {'path': o.path, 'type': o.OPType, 'family': o.family,
         'inputs': [i.path for i in o.inputs if i is not None],
         'outputs': [x.path for x in safe(lambda: o.outputs, []) if x is not None],
         'comment': safe(lambda: o.comment, '')}
    pars = []
    for p in o.pars():
        try:
            mode = str(p.mode).split('.')[-1]
            if p.isDefault and mode == 'CONSTANT' and not p.isCustom:
                continue
            rec = {'name': p.name, 'page': p.page.name if p.page else '', 'mode': mode,
                   'val': str(p.eval())[:2000]}
            if mode == 'EXPRESSION':
                rec['expr'] = p.expr
            if mode == 'BIND':
                rec['bind'] = p.bindExpr
            if p.isCustom:
                rec['custom'] = True
                rec['label'] = p.label
            pars.append(rec)
        except Exception as e:
            pars.append({'name': getattr(p, 'name', '?'), 'error': str(e)[:200]})
    r['pars'] = pars
    if o.family == 'DAT':
        if safe(lambda: o.isTable, False):
            r['table'] = [[c.val for c in row] for row in o.rows()[:400]]
            r['table_size'] = [o.numRows, o.numCols]
        else:
            r['text'] = safe(lambda: o.text, '')[:400000]
    r['errors'] = safe(lambda: o.errors(recurse=False), '')
    r['warnings'] = safe(lambda: o.warnings(recurse=False), '')
    r['cook_ms'] = safe(lambda: o.cookTime)
    r['cpu_ms'] = safe(lambda: o.cpuCookTime)
    r['gpu_ms'] = safe(lambda: o.gpuCookTime)
    if o.family == 'TOP':
        r['size'] = [safe(lambda: o.width), safe(lambda: o.height)]
        r['format'] = safe(lambda: str(o.pixelFormat))
    if o.family == 'CHOP':
        r['channels'] = safe(lambda: o.numChans)
        r['samples'] = safe(lambda: o.numSamples)
    if o.family in ('SOP', 'POP'):
        r['points'] = safe(lambda: o.numPoints)
        r['prims'] = safe(lambda: o.numPrims)
    if o.isCOMP:
        r['custom_pages'] = [pg.name for pg in safe(lambda: o.customPages, [])]
        r['extensions'] = [type(e).__name__ for e in safe(lambda: o.extensions, []) if e is not None]
        r['clone'] = safe(lambda: o.par.clone.eval().path if o.par.clone.eval() else None)
        r['externaltox'] = safe(lambda: o.par.externaltox.eval())
    records.append(r)
    if o.family == 'TOP' and len(saved) < 12 and not safe(lambda: o.outputs, [1]) and 'td_mcp' not in o.path:
        name = o.path.strip('/').replace('/', '__') + '.png'
        if safe(lambda: o.save(os.path.join(out_dir, name)), None) is not None:
            saved.append(name)
pathlib.Path(out_dir, 'dump.json').write_text(json.dumps({'root': root.path, 'project': project.name,
    'build': app.build, 'records': records, 'pictures': saved}, default=str), encoding='utf-8')
result = {'operators': len(records), 'dats': sum(1 for x in records if 'text' in x or 'table' in x),
          'errors': sum(1 for x in records if x.get('errors')), 'pictures': saved}
'''


def study_name(path: Path) -> str:
    """The dump folder's name: the file's folder two levels up, and its stem."""
    return f"{path.parent.parent.name}__{path.stem}"[:80]


def dump(root: str, skip: list, out: Path) -> dict:
    """Has TouchDesigner dump `root` and everything under it, except the paths in `skip`."""
    reply = td_live.call("execute_python", {"code": DUMP_CODE % {"root": root, "skip": skip, "out": str(out)}},
                         timeout=300)
    return reply.get("result") or reply


_SIBLING_SKIP = frozenset({
    ".git", "Backup", "Log", "TDImportCache", "__pycache__",
}) | frozenset(BRIDGE_FILES)


def _is_reparse_or_link(p: Path) -> bool:
    """True for symlinks and Windows NTFS directory junctions."""
    try:
        if p.is_symlink():
            return True
        st = os.lstat(p)
        attrs = getattr(st, "st_file_attributes", 0)
        return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    except OSError:
        return False


def _safe_rmtree(path: Path) -> None:
    """Remove a work directory, unlinking any junctions/symlinks first so targets stay untouched."""
    if not path.exists() and not _is_reparse_or_link(path):
        return
    if _is_reparse_or_link(path):
        try:
            os.rmdir(path) if path.is_dir() else os.unlink(path)
        except OSError:
            pass
        return
    try:
        for entry in list(path.iterdir()):
            if _is_reparse_or_link(entry):
                try:
                    os.rmdir(entry) if entry.is_dir() else os.unlink(entry)
                except OSError:
                    pass
    except OSError:
        pass
    shutil.rmtree(path, ignore_errors=True)


def _link_siblings(src_toe: Path, work_dir: Path) -> list[str]:
    """Link sibling dirs/files beside ``src_toe`` into ``work_dir`` (read-only study)."""
    linked: list[str] = []
    for entry in src_toe.parent.iterdir():
        nm = entry.name
        if nm in _SIBLING_SKIP or nm.lower().endswith((".toe", ".toe.bak")):
            continue
        dst = work_dir / nm
        if dst.exists() or _is_reparse_or_link(dst):
            continue
        try:
            if entry.is_dir():
                if os.name == "nt":
                    subprocess.run(
                        ["cmd", "/c", "mklink", "/J", str(dst), str(entry)],
                        capture_output=True, check=True,
                    )
                else:
                    os.symlink(entry, dst, target_is_directory=True)
                linked.append(nm)
            elif entry.is_file():
                try:
                    os.symlink(entry, dst)
                except OSError:
                    shutil.copy2(entry, dst)
                linked.append(nm)
        except (OSError, subprocess.CalledProcessError):
            pass
    return linked


def study_toe(path: Path, index: int, out: Path, with_siblings: bool = False) -> None:
    """Inserts the bridge into a copy of one .toe, opens it, dumps it, closes it unsaved."""
    name = study_name(path)
    folder = WORK / f"t{index}"
    _safe_rmtree(folder)
    folder.mkdir(parents=True)
    source = folder / "f.toe"
    shutil.copy2(path, source)
    for file in BRIDGE_FILES:
        if (TEST01 / file).exists():
            shutil.copy2(TEST01 / file, folder / file)
    if with_siblings:
        _link_siblings(path, folder)
    project = toe_reader.load(str(source))
    parent = "/project1" if project.node("/project1") is not None else next(
        (r for r in project.roots if project.nodes[r].is_comp and r not in ("/local", "/perform")), project.roots[0])
    made = toe_writer.edit(str(source), [{"op": "insert", "parent": parent, "file": str(WORK / "td_mcp.tox")},
                                         _bridge_on_study_port(parent + "/td_mcp")],
                           out=str(folder / "study.toe"))
    if not made.get("ok"):
        print(f"{name}: the bridge could not be inserted: {json.dumps(made, default=str)[:400]}")
        _safe_rmtree(folder)
        return
    os.environ["TD_MCP_TEST_TOE"] = str(folder / "study.toe")
    if _port_taken(name):
        _safe_rmtree(folder)
        return
    try:
        td_live.launch()
    except SystemExit as stop:
        print(f"{name}: TouchDesigner did not answer: {stop}")
        _safe_rmtree(folder)
        return
    time.sleep(6)  # a few hundred frames cook before the times are read
    result = dump("/", [parent + "/td_mcp", "/local"], out / name)
    print(f"{name}: {json.dumps(result)[:400]}")
    td_live.close(save=False)
    time.sleep(3)
    _safe_rmtree(folder)


def _bridge_on_study_port(bridge: str) -> dict:
    """The edit that sets the bridge component at `bridge` to serve on the study's port."""
    return {"op": "set_params", "path": bridge, "params": {"Port": int(STUDY_PORT)}}


def _port_taken(name: str) -> bool:
    """Whether a bridge already answers on the study's port: then the study does not run, rather
    than load a file into a TouchDesigner it did not start."""
    if td_live.status() is None:
        return False
    print(f"{name}: a TouchDesigner bridge already answers on :{STUDY_PORT}; the study did not run. "
          f"Close it, or set TD_STUDY_PORT to a free port.")
    return True


def study_toxes(paths: list, out: Path) -> None:
    """Loads each .tox into one host project in turn, dumps it, and destroys it."""
    if _port_taken("the components"):
        return
    # A folder of its own per port: a TouchDesigner left open on an older one keeps its files.
    host = WORK / f"host-{STUDY_PORT}"
    _safe_rmtree(host)
    shutil.copytree(TEST01, host, ignore=shutil.ignore_patterns("Backup", "Log", "TDImportCache", "__pycache__",
                                                                 "*.[0-9]*.toe"))
    made = toe_writer.edit(str(host / "NewProject.toe"), [_bridge_on_study_port("/project1/td_mcp")],
                           out=str(host / "study.toe"))
    if not made.get("ok"):
        print(f"the host's bridge could not be moved to :{STUDY_PORT}: {json.dumps(made, default=str)[:400]}")
        return
    os.environ["TD_MCP_TEST_TOE"] = str(host / "study.toe")
    td_live.launch()
    try:
        for i, path in enumerate(paths):
            name = study_name(path)
            loaded = td_live.call("execute_python", {"code": (
                "c = op('/project1').loadTox(%r)\n"
                "if c is not None:\n"
                "    c.name = 'study_%d'\n"
                "result = c.path if c is not None else None" % (str(path), i))}, timeout=180)
            where = loaded.get("result")
            if not where:
                print(f"{name}: not loaded: {json.dumps(loaded)[:300]}")
                continue
            time.sleep(5)
            result = dump(where, [], out / name)
            print(f"{name}: {json.dumps(result)[:400]}")
            td_live.call("execute_python", {"code": "op(%r).destroy()\nresult = True" % where}, timeout=60)
            time.sleep(1)
    finally:
        td_live.close(save=False)


def main(argv: list) -> int:
    with_siblings = False
    args = []
    for a in argv:
        if a == "--with-siblings":
            with_siblings = True
        else:
            args.append(a)
    if len(args) < 3 or args[0] not in ("toe", "tox"):
        print(__doc__)
        return 2
    kind, out = args[0], Path(args[1]).resolve()
    files = [Path(p.strip()).resolve() for p in args[2:]]
    WORK.mkdir(exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    if not (WORK / "td_mcp.tox").exists():
        lifted = toe_writer.extract(str(TEST01 / "NewProject.toe"), "/project1/td_mcp", out=str(WORK / "td_mcp.tox"))
        print("bridge component:", lifted.get("out") or lifted)
    if kind == "toe":
        for i, f in enumerate(files):
            study_toe(f, i, out, with_siblings=with_siblings)
    else:
        study_toxes(files, out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
