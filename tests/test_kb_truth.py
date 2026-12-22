"""Verify every curated operator record in build_kb resolves in param_catalog."""

import pytest

from td_mcp.kb import build_kb, param_catalog as pc

pytestmark = pytest.mark.skipif(not pc.available(), reason="param catalog not present")


def test_every_curated_operator_exists_with_matching_family():
    bad = []
    for rec in build_kb.RECORDS:
        if rec.get("category") != "operator":
            continue
        title = rec["title"]
        expected_family = rec["family"]
        op_type = pc.resolve_op_type(title)
        if not op_type:
            bad.append(("MISSING", expected_family, title, None))
            continue
        info = pc.op_info(op_type) or {}
        actual_family = info.get("family")
        if actual_family != expected_family:
            bad.append(("WRONG_FAMILY", expected_family, title, f"{op_type} ({actual_family})"))
    assert not bad, f"Curated KB operator mismatches: {bad}"


def test_no_duplicate_curated_operator_titles():
    seen = set()
    dups = []
    for rec in build_kb.RECORDS:
        if rec.get("category") != "operator":
            continue
        t = rec["title"]
        if t in seen:
            dups.append(t)
        seen.add(t)
    assert not dups, f"Duplicate curated operator titles: {dups}"


def test_chunks_jsonl_has_unique_ids():
    import collections
    import json
    import os

    path = os.path.join(os.path.dirname(build_kb.__file__), "chunks.jsonl")
    with open(path, encoding="utf-8") as fh:
        ids = [json.loads(line)["id"] for line in fh if line.strip()]
    dups = {k: v for k, v in collections.Counter(ids).items() if v > 1}
    assert not dups, f"Duplicate chunk IDs in chunks.jsonl: {list(dups.items())[:10]}"
