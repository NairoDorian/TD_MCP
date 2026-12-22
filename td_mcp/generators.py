"""Artist generators (tdmcp Layer 1 style) — opinionated network builders.

Each generator returns a list of operator specs compatible with `td_build_network`
and the live `build_and_verify` loop. They include:
  - create_feedback_network
  - create_audio_reactive
  - create_particle_system
  - create_3d_scene
  - create_glsl_shader
  - create_led_wall
  - create_dmx_fixture_pipeline
  - create_video_pipeline
  - create_midi_rig
  - create_kinect_skeleton
"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _op_spec(op_type: str, name: str, params=None, inputs=None, position=None, text=None):
    """Compact spec for td_build_network / TDN."""
    spec = {"type": op_type, "name": name}
    if params:
        spec["parameters"] = params
    if inputs:
        spec["inputs"] = inputs
    if position:
        spec["position"] = position
    if text is not None:
        spec["text"] = text
    return spec


def _grid_pos(index, cols=3, spacing=200):
    """Layout helper: arrange in grid rows."""
    row = index // cols
    col = index % cols
    return [col * spacing, row * spacing]


# ---------------------------------------------------------------------------
# Generators
# ---------------------------------------------------------------------------
def create_feedback_network(name="feedback1", decay=0.95, iterations=3, params=None):
    """Classic feedback loop: Noise -> (Feedback -> Level -> Composite) -> Threshold -> Out.

    Args:
        name: base name prefix
        decay: Level TOP opacity multiplier (0..1)
        iterations: number of feedback stages (1..4)
        params: optional dict of extra param overrides
    """
    specs = []
    base = name
    specs.append(_op_spec("Noise TOP", f"{base}_noise",
                          params={"type": "randomgpu", "amp": 1.0},
                          position=_grid_pos(0)))
    last = f"{base}_noise"

    for i in range(iterations):
        fb_name = f"{base}_fb{i}"
        lvl_name = f"{base}_lvl{i}"
        comp_name = f"{base}_comp{i}"
        specs.append(_op_spec("Feedback TOP", fb_name,
                              params={"top": comp_name},
                              inputs=[last],
                              position=_grid_pos(1 + i * 3)))
        specs.append(_op_spec("Level TOP", lvl_name,
                              params={"opacity": decay, "gamma1": 1.0},
                              inputs=[fb_name],
                              position=_grid_pos(2 + i * 3)))
        specs.append(_op_spec("Composite TOP", comp_name,
                              params={"operand": "over"},
                              inputs=[last, lvl_name],
                              position=_grid_pos(3 + i * 3)))
        last = comp_name

    thr = _op_spec("Threshold TOP", f"{base}_thr",
                   params={"threshold": 0.1},
                   inputs=[last],
                   position=_grid_pos(1 + iterations * 3))
    specs.append(thr)

    out = _op_spec("Out TOP", f"{base}_out",
                   inputs=[thr["name"]],
                   position=_grid_pos(2 + iterations * 3))
    specs.append(out)

    return specs


def create_audio_reactive(name="audio1", chop_source="Audio Device In CHOP",
                          freq_band=(0, 100), target_param="radius",
                          target_type="Circle TOP", params=None):
    """Audio-reactive: AudioDeviceIn -> Math (normalize) -> Filter -> Export to target param.

    Returns a spec list PLUS a CHOP export instruction (handled by build_and_verify).
    """
    specs = []
    base = name
    specs.append(_op_spec(chop_source, f"{base}_audio",
                          params={"active": True},
                          position=_grid_pos(0)))
    specs.append(_op_spec("Math CHOP", f"{base}_math",
                          params={"fromrange1": -1.0, "fromrange2": 1.0,
                                  "torange1": 0.0, "torange2": 1.0},
                          inputs=[f"{base}_audio"],
                          position=_grid_pos(1)))
    specs.append(_op_spec("Filter CHOP", f"{base}_filter",
                          params={"type": "gauss", "width": 0.1},
                          inputs=[f"{base}_math"],
                          position=_grid_pos(2)))

    if target_type == "Circle TOP" and target_param == "radius":
        target_params = {"radiusx": 0.5, "radiusy": 0.5}
    elif target_type == "Circle TOP":
        target_params = {target_param: 0.5}
    else:
        target_params = {}
    specs.append(_op_spec(target_type, f"{base}_vis",
                          params=target_params,
                          position=_grid_pos(3)))

    export_note = {
        "export": True,
        "from": f"{base}_filter:chan0",
        "to": f"{base}_vis.{target_param}",
        "note": "Export CHOP channel to visual parameter",
    }
    return {"specs": specs, "exports": [export_note]}


def create_particle_system(name="particles1", count=1000, use_pops=True, params=None):
    """Particle system: POP network (2023.10000+) or Particle SOP -> Point Sprite MAT -> Render.

    Args:
        use_pops: True = POP network (2023.10000+), False = classic Particle SOP
    """
    specs = []
    base = name

    if use_pops:
        specs.append(_op_spec("Point Generator POP", f"{base}_gen",
                              params={"shape": "sphere", "numpoints": count},
                              position=_grid_pos(0)))
        specs.append(_op_spec("Force Radial POP", f"{base}_force",
                              inputs=[f"{base}_gen"],
                              position=_grid_pos(1)))
        specs.append(_op_spec("Particle POP", f"{base}_part",
                              params={"life": 10.0, "maxparticles": count},
                              inputs=[f"{base}_force"],
                              position=_grid_pos(2)))
        geo_in = f"{base}_part"
    else:
        specs.append(_op_spec("Sphere SOP", f"{base}_src",
                              position=_grid_pos(0)))
        specs.append(_op_spec("Particle SOP", f"{base}_part",
                              params={"life": 10.0},
                              inputs=[f"{base}_src"],
                              position=_grid_pos(1)))
        geo_in = f"{base}_part"

    specs.append(_op_spec("Point Sprite MAT", f"{base}_mat",
                          params={"pointsize": 4.0},
                          position=_grid_pos(3)))
    specs.append(_op_spec("Geometry COMP", f"{base}_geo",
                          params={"material": f"{base}_mat"},
                          position=_grid_pos(4)))
    specs.append(_op_spec("Camera COMP", f"{base}_cam",
                          params={"tz": 10.0},
                          position=_grid_pos(5)))
    specs.append(_op_spec("Light COMP", f"{base}_light",
                          params={"lighttype": "point", "cr": 1.0, "cg": 1.0, "cb": 1.0},
                          position=_grid_pos(6)))
    specs.append(_op_spec("Render TOP", f"{base}_render",
                          params={"camera": f"{base}_cam",
                                  "lights": f"{base}_light",
                                  "geometry": f"{base}_geo"},
                          position=_grid_pos(7)))
    specs.append(_op_spec("Out TOP", f"{base}_out",
                          inputs=[f"{base}_render"],
                          position=_grid_pos(8)))

    return specs


def create_3d_scene(name="scene1", complexity="simple", params=None):
    """Basic 3D scene: Geometry -> Material -> Render with Camera/Light.

    complexity: 'simple' (Box+Phong) | 'pbr' (PBR MAT + Env Light) | 'instanced' (instancing)
    """
    specs = []
    base = name

    if complexity == "instanced":
        specs.append(_op_spec("Box SOP", f"{base}_box", position=_grid_pos(0)))
        specs.append(_op_spec("Noise CHOP", f"{base}_noise",
                              params={"type": "random", "amp": 0.5},
                              position=_grid_pos(1)))
        specs.append(_op_spec("CHOP to TOP", f"{base}_c2t",
                              params={"chop": f"{base}_noise", "dataformat": "rgb"},
                              position=_grid_pos(2)))
        specs.append(_op_spec("Geometry COMP", f"{base}_geo",
                              params={"instancing": True, "instancetop": f"{base}_c2t"},
                              position=_grid_pos(3)))
    else:
        sop_type = "Box SOP" if complexity != "pbr" else "Torus SOP"
        specs.append(_op_spec(sop_type, f"{base}_sop", position=_grid_pos(0)))

        mat_type = "PBR MAT" if complexity == "pbr" else "Phong MAT"
        if mat_type == "Phong MAT":
            mat_params = {"diffr": 1.0, "diffg": 0.8, "diffb": 0.2}
        else:
            mat_params = {"basecolorr": 1.0, "basecolorg": 0.8, "basecolorb": 0.2,
                          "metallic": 0.5, "roughness": 0.3}
        specs.append(_op_spec(mat_type, f"{base}_mat",
                              params=mat_params,
                              position=_grid_pos(1)))

        specs.append(_op_spec("Geometry COMP", f"{base}_geo",
                              params={"material": f"{base}_mat"},
                              position=_grid_pos(2)))

    specs.append(_op_spec("Camera COMP", f"{base}_cam",
                          params={"tz": 10.0},
                          position=_grid_pos(3)))
    if complexity == "pbr":
        light_name = f"{base}_envlight"
        specs.append(_op_spec("Environment Light COMP", light_name,
                              params={"dimmer": 1.0},
                              position=_grid_pos(4)))
    else:
        light_name = f"{base}_light"
        specs.append(_op_spec("Light COMP", light_name,
                              params={"lighttype": "point", "cr": 1.0, "cg": 1.0, "cb": 1.0},
                              position=_grid_pos(4)))

    specs.append(_op_spec("Render TOP", f"{base}_render",
                          params={"camera": f"{base}_cam",
                                  "lights": light_name,
                                  "geometry": f"{base}_geo"},
                          position=_grid_pos(5)))
    specs.append(_op_spec("Out TOP", f"{base}_out",
                          inputs=[f"{base}_render"],
                          position=_grid_pos(6)))

    return specs


def create_glsl_shader(name="glsl1", template="basic", params=None):
    """GLSL TOP with a companion Text DAT shader template.

    TouchDesigner pre-declares ``sTD2DInputs[]`` and ``uTD2DInfos[]``; none of
    these shaders redeclare them. Custom runtime uniforms are bound on the
    Vectors page (``vec0name`` / ``vec0valuex``).
    """
    templates = {
        "basic": (
            """out vec4 fragColor;
void main() {
    vec2 uv = vUV.st;
    vec4 c = texture(sTD2DInputs[0], uv);
    fragColor = TDOutputSwizzle(vec4(c.rgb * 1.2, c.a));
}
""",
            None,
        ),
        "sdf": (
            """uniform float uTime;
out vec4 fragColor;
float sdCircle(vec2 p, float r) { return length(p) - r; }
void main() {
    vec2 uv = (vUV.st - 0.5) * 2.0;
    float d = sdCircle(uv, 0.45 + 0.15 * sin(uTime));
    float a = smoothstep(0.02, 0.0, d);
    fragColor = TDOutputSwizzle(vec4(vec3(a), 1.0));
}
""",
            "uTime",
        ),
        "feedback": (
            """uniform float uFeedback;
out vec4 fragColor;
void main() {
    vec2 uv = vUV.st;
    vec4 prev = texture(sTD2DInputs[0], uv);
    vec4 curr = texture(sTD2DInputs[1], uv);
    fragColor = TDOutputSwizzle(mix(curr, prev, uFeedback));
}
""",
            "uFeedback",
        ),
    }

    specs = []
    base = name
    shader, uniform_name = templates.get(template, templates["basic"])

    dat_name = f"{base}_pixel"
    specs.append(_op_spec("Text DAT", dat_name, text=shader, position=_grid_pos(0)))

    glsl_params = {"pixeldat": dat_name}
    if uniform_name:
        glsl_params["vec0name"] = uniform_name
        glsl_params["vec0valuex"] = 0.85 if uniform_name == "uFeedback" else 0.0
    specs.append(_op_spec("GLSL TOP", f"{base}_glsl",
                          params=glsl_params,
                          position=_grid_pos(1)))

    specs.append(_op_spec("Out TOP", f"{base}_out",
                          inputs=[f"{base}_glsl"],
                          position=_grid_pos(2)))

    return specs


def create_led_wall(name="ledwall1", width=16, height=16, protocol="art-net", params=None):
    """Create a pixel-mapping pipeline for an LED wall.

    Noise TOP -> Resolution TOP -> TOP to CHOP (path par) -> DMX Out CHOP.
    """
    specs = []
    base = name

    specs.append(_op_spec("Noise TOP", f"{base}_source",
                          params={"type": "randomgpu", "amp": 1.0},
                          position=_grid_pos(0)))
    specs.append(_op_spec("Resolution TOP", f"{base}_scale",
                          params={"outputresolution": "custom",
                                  "resolutionw": width, "resolutionh": height},
                          inputs=[f"{base}_source"],
                          position=_grid_pos(1)))
    specs.append(_op_spec("TOP to CHOP", f"{base}_topto",
                          params={"top": f"{base}_scale", "crop": "full"},
                          position=_grid_pos(2)))
    dmx_interface = "artnet" if protocol.lower() == "art-net" else "sacn"
    specs.append(_op_spec("DMX Out CHOP", f"{base}_dmx",
                          params={"interface": dmx_interface, "universe": 1},
                          inputs=[f"{base}_topto"],
                          position=_grid_pos(3)))

    return specs


def create_dmx_fixture_pipeline(name="dmx_fixture1", channels="chan1 chan2 chan3", protocol="sacn", params=None):
    """Create a DMX input pipeline to receive sACN/Art-Net control channels.

    DMX In CHOP -> Select CHOP -> Math CHOP (0..255 -> 0..1) -> Out CHOP.
    """
    specs = []
    base = name

    dmx_interface = "sacn" if protocol.lower() == "sacn" else "artnet"
    specs.append(_op_spec("DMX In CHOP", f"{base}_in",
                          params={"interface": dmx_interface, "universe": 1},
                          position=_grid_pos(0)))
    specs.append(_op_spec("Select CHOP", f"{base}_select",
                          params={"channames": channels},
                          inputs=[f"{base}_in"],
                          position=_grid_pos(1)))
    specs.append(_op_spec("Math CHOP", f"{base}_math",
                          params={"fromrange1": 0.0, "fromrange2": 255.0,
                                  "torange1": 0.0, "torange2": 1.0},
                          inputs=[f"{base}_select"],
                          position=_grid_pos(2)))
    specs.append(_op_spec("Out CHOP", f"{base}_out",
                          inputs=[f"{base}_math"],
                          position=_grid_pos(3)))

    return specs


def create_video_pipeline(name="vidpipe1", source_file="", apply_lut=True, apply_chromakey=False, params=None):
    """Create a video playback and processing pipeline.

    MovieFileIn -> (optional) Chroma Key TOP -> (optional) Lookup TOP -> Level TOP -> Out TOP.
    """
    specs = []
    base = name
    last = f"{base}_src"

    specs.append(_op_spec("Movie File In TOP", f"{base}_src",
                          params={"file": source_file, "play": True, "textendright": "cycle"},
                          position=_grid_pos(0)))

    if apply_chromakey:
        specs.append(_op_spec("Chroma Key TOP", f"{base}_ckey",
                              params={"huemin": 90.0, "huemax": 150.0,
                                      "hsoftlow": 15.0, "hsofthigh": 15.0},
                              inputs=[last],
                              position=_grid_pos(1)))
        last = f"{base}_ckey"

    if apply_lut:
        specs.append(_op_spec("Lookup TOP", f"{base}_lut",
                              inputs=[last],
                              position=_grid_pos(2 if apply_chromakey else 1)))
        last = f"{base}_lut"

    specs.append(_op_spec("Level TOP", f"{base}_lvl",
                          params={"contrast": 1.05, "brightness1": 0.0},
                          inputs=[last],
                          position=_grid_pos(3 if apply_lut else 1)))
    last = f"{base}_lvl"

    specs.append(_op_spec("Out TOP", f"{base}_out",
                          inputs=[last],
                          position=_grid_pos(4 if apply_lut else 2)))
    return specs


def create_midi_rig(name="midi1", device_id=0, params=None):
    """Create a MIDI input rig: MIDI In -> Select -> Math -> Filter -> Out CHOP."""
    specs = []
    base = name

    specs.append(_op_spec("MIDI In CHOP", f"{base}_in",
                          params={"id": str(device_id)},
                          position=_grid_pos(0)))
    specs.append(_op_spec("Select CHOP", f"{base}_sel",
                          params={"channames": "*"},
                          inputs=[f"{base}_in"],
                          position=_grid_pos(1)))
    specs.append(_op_spec("Math CHOP", f"{base}_norm",
                          params={"fromrange1": 0.0, "fromrange2": 127.0,
                                  "torange1": 0.0, "torange2": 1.0},
                          inputs=[f"{base}_sel"],
                          position=_grid_pos(2)))
    specs.append(_op_spec("Filter CHOP", f"{base}_filt",
                          params={"type": "gauss", "width": 0.15},
                          inputs=[f"{base}_norm"],
                          position=_grid_pos(3)))
    specs.append(_op_spec("Out CHOP", f"{base}_out",
                          inputs=[f"{base}_filt"],
                          position=_grid_pos(4)))
    return specs


def create_kinect_skeleton(name="kinect1", tracked_joints=None, visualize=True, params=None):
    """Create a Kinect Azure skeleton tracking rig.

    Kinect Azure CHOP -> Select CHOP -> Math CHOP -> (optional) CHOP to TOP -> Out.
    """
    specs = []
    base = name
    joints = tracked_joints or ["head", "shoulderleft", "shoulderright",
                                  "handleft", "handright", "hipleft", "hipright"]

    specs.append(_op_spec("Kinect Azure CHOP", f"{base}_joints",
                          params={"active": True},
                          position=_grid_pos(0)))
    specs.append(_op_spec("Select CHOP", f"{base}_sel",
                          params={"channames": " ".join(joints)},
                          inputs=[f"{base}_joints"],
                          position=_grid_pos(1)))
    specs.append(_op_spec("Math CHOP", f"{base}_remap",
                          params={"fromrange1": -1.0, "fromrange2": 1.0,
                                  "torange1": 0.0, "torange2": 1.0},
                          inputs=[f"{base}_sel"],
                          position=_grid_pos(2)))

    if visualize:
        specs.append(_op_spec("CHOP to TOP", f"{base}_c2t",
                              params={"chop": f"{base}_remap", "dataformat": "rgb"},
                              position=_grid_pos(3)))
        specs.append(_op_spec("Out TOP", f"{base}_out",
                              inputs=[f"{base}_c2t"],
                              position=_grid_pos(4)))
    else:
        specs.append(_op_spec("Out CHOP", f"{base}_out",
                              inputs=[f"{base}_remap"],
                              position=_grid_pos(3)))

    return specs


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------
GENERATORS = {
    "feedback": create_feedback_network,
    "audio_reactive": create_audio_reactive,
    "particles": create_particle_system,
    "3d_scene": create_3d_scene,
    "glsl": create_glsl_shader,
    "led_wall": create_led_wall,
    "dmx_fixture": create_dmx_fixture_pipeline,
    "video_pipeline": create_video_pipeline,
    "midi_rig": create_midi_rig,
    "kinect_skeleton": create_kinect_skeleton,
}


def list_generators():
    return list(GENERATORS.keys())


def generate(name, **kwargs):
    fn = GENERATORS.get(name)
    if not fn:
        raise ValueError(f"Unknown generator: {name}. Available: {list(GENERATORS.keys())}")
    return fn(**kwargs)
