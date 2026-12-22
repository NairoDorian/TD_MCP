"""Validate every generator, variant, network template, and GLSL pattern."""

import pytest

from td_mcp import generators, glsl_patterns, param_resolver, validation

GENERATOR_CASES = [
    ("feedback", {}),
    ("audio_reactive", {}),
    ("particles", {"use_pops": True}),
    ("particles", {"use_pops": False}),
    ("3d_scene", {"complexity": "simple"}),
    ("3d_scene", {"complexity": "pbr"}),
    ("3d_scene", {"complexity": "instanced"}),
    ("glsl", {"template": "basic"}),
    ("glsl", {"template": "sdf"}),
    ("glsl", {"template": "feedback"}),
    ("led_wall", {"protocol": "art-net"}),
    ("led_wall", {"protocol": "sacn"}),
    ("dmx_fixture", {"protocol": "sacn"}),
    ("dmx_fixture", {"protocol": "art-net"}),
    ("video_pipeline", {"apply_lut": True, "apply_chromakey": False}),
    ("video_pipeline", {"apply_lut": True, "apply_chromakey": True}),
    ("midi_rig", {}),
    ("kinect_skeleton", {"visualize": True}),
    ("kinect_skeleton", {"visualize": False}),
]


@pytest.mark.parametrize("name,kwargs", GENERATOR_CASES)
def test_generator_passes_strict_validation(name, kwargs):
    res = generators.generate(name, **kwargs)
    ops = res["specs"] if isinstance(res, dict) else res
    report = validation.validate_build({"operators": ops}, strict=True)
    assert report["ok"] is True, f"{name}({kwargs}) failed: {report['findings']}"
    assert report["error_count"] == 0
    assert not [f for f in report["findings"] if f["code"] == "UNKNOWN_TYPE"]
    for op in ops:
        if "text" in op:
            assert "sTD2DInputs[" not in op["text"] or "uniform sampler2D sTD2DInputs" not in op["text"]


@pytest.mark.parametrize("name", sorted(glsl_patterns.NETWORK_TEMPLATES))
def test_network_template_passes_strict_validation(name):
    tpl = glsl_patterns.get_network_template(name)
    report = validation.validate_build({"operators": tpl["operators"]}, strict=True)
    assert report["ok"] is True, f"template {name} failed: {report['findings']}"
    assert report["error_count"] == 0
    assert not [f for f in report["findings"] if f["code"] == "UNKNOWN_TYPE"]


def test_glsl_patterns_never_redeclare_builtin_samplers():
    for name, pat in glsl_patterns.GLSL_PATTERNS.items():
        frag = pat["fragment"]
        assert "uniform sampler2D sTD2DInputs" not in frag, f"{name} redeclares sTD2DInputs"


def test_validation_rejects_input_out_of_range():
    desc = {
        "operators": [
            {"name": "geo", "type": "Geometry COMP", "inputs": []},
            {"name": "render", "type": "Render TOP", "inputs": ["geo"]},
        ]
    }
    r = validation.validate_build(desc, strict=True)
    codes = {f["code"] for f in r["findings"]}
    assert "INPUT_OUT_OF_RANGE" in codes


def test_validation_checks_params_key_too():
    desc = {"operators": [{"name": "n", "type": "Noise TOP", "params": {"nonexistent_xyz": 1}}]}
    r = validation.validate_build(desc, strict=True)
    codes = {f["code"] for f in r["findings"]}
    assert "PARAM_UNKNOWN" in codes


def test_resolver_aliases_color_position_and_filter():
    r1, _, ok1 = param_resolver.resolve_parameters("lightCOMP", {"color": [1.0, 0.5, 0.0]})
    assert ok1 and r1 == {"cr": 1.0, "cg": 0.5, "cb": 0.0}
    r2, _, ok2 = param_resolver.resolve_parameters("cameraCOMP", {"position": [1.0, 2.0, 3.0]})
    assert ok2 and r2 == {"tx": 1.0, "ty": 2.0, "tz": 3.0}
    r3, _, ok3 = param_resolver.resolve_parameters("filterCHOP", {"filter": "gauss"})
    assert ok3 and r3 == {"type": "gauss"}
