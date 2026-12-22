"""Build the ultimate local TouchDesigner knowledge base.

This is the single source of truth that `chunks.jsonl` is generated from.
Every chunk is a self-contained, version-tagged fact (operator spec, Python
class, GLSL snippet, or workflow recipe) authored to be accurate and
hallucination-free. Re-runnable: regenerates `chunks.jsonl` deterministically.

Run:  python -m td_mcp.kb.build_kb
Then (optional, needs network + sentence-transformers):
      TD_MCP_DENSE=1 python -m td_mcp.kb.build_index
"""

import json
import os
import re

HERE = os.path.dirname(__file__)
OUT = os.path.join(HERE, "chunks.jsonl")

D_OC = "docs.derivative.ca/operators"
D_PY = "docs.derivative.ca/python"
D_GL = "docs.derivative.ca/glsl"
D_TU = "docs.derivative.ca/tutorials"


# ---------------------------------------------------------------------------
# Record helpers
# ---------------------------------------------------------------------------
def _clean(text):
    # collapse whitespace; keep one space between words
    return re.sub(r"\s+", " ", text.strip())


def _doc_url(title):
    """Construct a docs.derivative.ca permalink from a record title.

    TouchDesigner docs URL operators by name with spaces -> underscores
    (e.g. 'Blur TOP' -> 'https://docs.derivative.ca/Blur_TOP').
    """
    return "https://docs.derivative.ca/" + title.replace(" ", "_")


def _write_receipt(chunks_path):
    """Write a KB integrity receipt (TrueFiasco kb_receipt idea, MIT-safe).

    The receipt pins the SHA-256 of ``chunks.jsonl`` so ``build_retriever`` can
    refuse to load a silently-corrupted KB. Embeddings are not always present
    so they're pinned opportunistically.
    """
    import hashlib
    receipt = {}
    for name, path in (("chunks", chunks_path),
                       ("embeddings", os.path.join(HERE, "embeddings.jsonl"))):
        if os.path.exists(path):
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for block in iter(lambda: f.read(65536), b""):
                    h.update(block)
            receipt[name] = h.hexdigest()
    receipt["generated"] = True
    out_path = os.path.join(HERE, "kb_receipt.json")
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(receipt, fh, ensure_ascii=False, indent=2)
    return receipt


def op(family, title, text, tags, min_version="all", aliases=None, source=D_OC, url=None):
    return {
        "family": family,
        "title": title,
        "category": "operator",
        "source": source,
        "url": url or _doc_url(title),
        "min_version": min_version,
        "tags": tags,
        "aliases": aliases or [],
        "text": _clean(text),
    }


def py(title, text, tags, min_version="all", aliases=None, url=None):
    return {
        "family": None,
        "title": title,
        "category": "python",
        "source": D_PY,
        "url": url or _doc_url(title),
        "min_version": min_version,
        "tags": tags,
        "aliases": aliases or [],
        "text": _clean(text),
    }


def glsl(title, text, tags, min_version="all", aliases=None, url=None):
    return {
        "family": None,
        "title": title,
        "category": "glsl",
        "source": D_GL,
        "url": url or _doc_url(title),
        "min_version": min_version,
        "tags": tags,
        "aliases": aliases or [],
        "text": _clean(text),
    }


def tut(title, text, tags, min_version="all", aliases=None, source=D_TU, url=None):
    return {
        "family": None,
        "title": title,
        "category": "tutorial",
        "source": source,
        "url": url or _doc_url(title),
        "min_version": min_version,
        "tags": tags,
        "aliases": aliases or [],
        "text": _clean(text),
    }


RECORDS = []

# ===========================================================================
# TOP FAMILY
# ===========================================================================
RECORDS += [
    op("TOP", "Noise TOP",
       "Noise TOP generates images with noise patterns. Parameters: type menu (perlin2d, perlin3d, perlin4d, simplex2d, simplex3d, simplex4d, randomgpu, sparse, hermite, harmonic, random, alligator), amp (amplitude), period (inverse of frequency), seed, mono (monochrome), offset, rough (roughness), harmon (harmonics), exp (exponent). Connect its output into a Displace TOP or a Feedback/Level loop.",
       ["noise", "pattern", "random", "fractal"], aliases=["noise", "noise top"]),
    op("TOP", "Movie File In TOP",
       "Movie File In TOP reads a movie or image file into TOPs. Parameters: File (par.file, NOT filename), Play, Speed, Audio Rate, Cue, Trim Start/End, Caching, Preload. Python class is moviefileinTOP_Class. Common mistake: the parameter identifier is 'file' not 'filename'. Set in Python with op('moviein1').par.file = 'path'. Use 'Caching' = Automatic / Always / RAM / GPU to control memory.",
       ["video", "file", "image", "movie"], aliases=["movie", "moviefilein", "movie file in"]),
    op("TOP", "Blur TOP",
       "Blur TOP blurs an image (1 input). Parameters: size (filter size in pixels), type menu (catmull, gaussian, box, bartlette, sinc, hanning), preshrink (integer downscale before blur), extend (hold, repeat, mirror). Use before a Threshold TOP for a glow. Combine with a Level TOP for bloom.",
       ["blur", "filter", "glow"], aliases=["blur", "blur top", "gaussian"]),
    op("TOP", "Level TOP",
       "Level TOP adjusts brightness, contrast and gamma of an image (1 input). Parameters: opacity, brightness1, contrast, gamma1, blacklevel, clampinput (automatic, clamp, unclamped). Essential in feedback loops to decay/offset the previous frame for trails before feeding back via a Feedback TOP.",
       ["level", "contrast", "feedback", "gamma"], aliases=["level", "level top"]),
    op("TOP", "Feedback TOP",
       "Feedback TOP outputs the previous cooked frame of another TOP to create trails and feedback loops. It has 1 input (the initial/reset image) and a 'top' parameter pointing at the downstream TOP (typically a Composite TOP or Level TOP) whose output feeds back each frame. Reset with par.reset or pulse resetpulse.",
       ["feedback", "loop", "trails"], aliases=["feedback", "feedback top"]),
    op("TOP", "Render TOP",
       "Render TOP renders a 3D scene (0 direct inputs). Set its path parameters: 'camera' (Camera COMP), 'lights' (Light COMP pattern, default '*'), 'geometry' (Geometry COMP pattern, default '*'), and resolutionw/resolutionh. Output is a 2D TOP. Do not wire COMPs into Render TOP inputs.",
       ["render", "camera", "3d", "scene"], aliases=["render", "render top", "render3d"]),
    op("TOP", "Select TOP",
       "Select TOP references another TOP without cooking it directly (a 'pass-through' reference). Set the 'TOP' parameter to the source operator path. Useful to expose a TOP at a stable path while the source changes. Python: op('select1').par.top = 'source'.",
       ["select", "reference", "pass-through"], aliases=["select top", "selectop"]),
    op("TOP", "Transform TOP",
       "Transform TOP transforms an image with Translate, Rotate, Scale, Tile and Extend modes. It is a screen-space (2D) transform, unlike Transform SOP which is geometric. Use for UV offset / rotation of textures.",
       ["transform", "translate", "rotate", "uv"], aliases=["transform top", "transformtop"]),
    op("TOP", "Composite TOP",
       "Composite TOP combines two or more TOPs using the 'operand' menu (default 'multiply'; also add, over, under, inside, subtract, screen, difference, etc.). Use the 'size' parameter (input1/input2) to choose which input sets the output resolution.",
       ["composite", "over", "blend", "add"], aliases=["composite", "composite top"]),
    op("TOP", "Over TOP",
       "Over TOP composites one image over another with alpha. Input 0 is the foreground, input 1 the background. Faster and simpler than Composite TOP when only an 'over' is needed.",
       ["over", "composite", "alpha"], aliases=["over top"]),
    op("TOP", "Channel Mix TOP",
       "Channel Mix TOP remixes RGBA channels across an image using per-channel weights and constants. Useful for color channel swapping, masks, and isolating RGB channels.",
       ["channel", "mix", "rgba", "swap"], aliases=["channel mix", "channel mix top"]),
    op("TOP", "Threshold TOP",
       "Threshold TOP converts an image to black/white (or a chosen color) based on a luminance threshold. Parameters: threshold, soften, comp. Great after Noise/Blur for glows and masks.",
       ["threshold", "mask", "binary"], aliases=["threshold top"]),
    op("TOP", "Ramp TOP",
       "Ramp TOP generates a gradient ramp. Parameters: Type (Horizontal, Vertical, Radial, Circular), Color 1/Color 2, Softness. Use as a mask or gradient source.",
       ["ramp", "gradient", "mask"], aliases=["ramp top", "ramp"]),
    op("TOP", "Slope TOP",
       "Slope TOP computes per-pixel derivatives (gradients/slope) across an input TOP image. Useful for edge detection, flow cues, and normal-map style effects.",
       ["slope", "gradient", "edge", "derivative"], aliases=["slope top", "gradient top", "derivative"]),
    op("TOP", "Constant TOP",
       "Constant TOP outputs a solid color. Parameters: Color, Alpha. Use as a background or color source. Python: op('constant1').par.colorr/g/b/a.",
       ["constant", "color", "background"], aliases=["constant top"]),
    op("TOP", "Circle TOP",
       "Circle TOP draws a circle (or ring) with Center, Radius, Color, Antialias. Inputs can define a mask via the 'Texture' input. Useful as a shape/particle base.",
       ["circle", "shape", "disk"], aliases=["circle top"]),
    op("TOP", "Rectangle TOP",
       "Rectangle TOP draws a rectangle with Center, Size, Color, Antialias. Use for bars, borders and UI elements.",
       ["rectangle", "shape", "box"], aliases=["rectangle top"]),
    op("TOP", "Text TOP",
       "Text TOP renders text to a texture. Parameters: Text, Font, Font Size, Align, Color, Background Color. Set the 'text' parameter in Python. Resolution parameter controls the output size. Use for labels, captions and HUDs.",
       ["text", "font", "label", "hud"], aliases=["text top", "textrender"]),
    op("TOP", "Video Device In TOP",
       "Video Device In TOP captures from a video input device (SDI, webcam, capture card). Parameters: Device, Signal, Resolution, Deinterlace. Requires a configured device in the Video Device In dialog. Common for live camera feeds.",
       ["video", "capture", "camera", "sdi"], aliases=["video device in", "videodevicein"]),
    op("TOP", "GLSL TOP",
       "GLSL TOP runs a custom GLSL shader on up to 3 direct input TOPs (0..3). Point 'pixeldat' (or 'computedat') to a Text DAT holding the GLSL source, and select 'glslversion' (default glsl430). TouchDesigner pre-declares sTD2DInputs[] and uTD2DInfos[]; do not redeclare them. Bind runtime custom uniforms on the Vectors page (vec0name, vec0valuex/y/z/w).",
       ["glsl", "shader", "fragment", "custom"], aliases=["glsl top", "glslshader"]),
    op("TOP", "CHOP to TOP",
       "CHOP to TOP converts CHOP channels into a TOP texture (0 direct inputs). Set the 'chop' parameter to the source CHOP, 'dataformat' (r, rg, rgb, rgba, a, legacy), and 'layout' (rowscropped, rowswrapped, square). Use to visualize audio/data or feed shaders and instancing.",
       ["chop to top", "visualize", "convert"], aliases=["chop to top", "choptotop"]),
    op("TOP", "Depth TOP",
       "Depth TOP extracts the depth buffer from a Render TOP. Set the 'Render' parameter to the Render TOP. Output is grayscale depth, useful for fog, depth-of-field or post effects.",
       ["depth", "render", "zbuffer"], aliases=["depth top"]),
    op("TOP", "Edge TOP",
       "Edge TOP detects edges in an image using Sobel/Prewitt-style operators. Parameters: Method, Strength, Color. Use for outlines and stylized looks.",
       ["edge", "outline", "detect"], aliases=["edge top"]),
    op("TOP", "Mirror TOP",
       "Mirror TOP mirrors an image horizontally/vertically. Parameters: Mirror X, Mirror Y. Use for kaleidoscope effects combined with Transform TOP.",
       ["mirror", "flip", "symmetry"], aliases=["mirror top"]),
    op("TOP", "Lookup TOP",
       "Lookup TOP remaps an image's colors through a lookup table (LUT). Input 0 is the source, input 1 is the LUT. Use for color grading / palette mapping.",
       ["lookup", "lut", "grade", "remap"], aliases=["lookup top"]),
    op("TOP", "Displace TOP",
       "Displace TOP displaces an image using a second image as the displacement map. Parameters: Displace (the map input), Horizontal/Vertical Strength. Great for water / heat-haze using a Noise TOP as the map.",
       ["displace", "warp", "distort"], aliases=["displace top"]),
    op("TOP", "Crop TOP",
       "Crop TOP crops (or extends) an image using pixel or fraction Coordinates (Left/Right/Top/Bottom). Use to isolate regions or build grids.",
       ["crop", "region", "trim"], aliases=["crop top"]),
    op("TOP", "Fit TOP",
       "Fit TOP fits an image to a target resolution using a Fit parameter (Fill, Fit, Stretto/Cover, Horizontal, Vertical). Output resolution is set independently. Essential for aspect-ratio-correct layout.",
       ["fit", "aspect", "resize"], aliases=["fit top"]),
    op("TOP", "Flip TOP",
       "Flip TOP flips an image on X and/or Y. Parameters: Flip X, Flip Y. Simpler than Mirror when only a flip is needed.",
       ["flip", "mirror"], aliases=["flip top"]),
    op("TOP", "HSV Adjust TOP",
       "HSV Adjust TOP shifts Hue, Saturation and Value of an image. Parameters: Hue Adjust, Saturation Adjust, Value Adjust, with per-channel ranges. Use for color grading.",
       ["hsv", "color", "grade", "hue"], aliases=["hsv top", "hsvadjust"]),
    op("TOP", "Cache TOP",
       "Cache TOP stores the last cooked frame and can replay it. Parameters: Cache Size, Index. Useful to hold a still frame while the source updates, or step through a buffer.",
       ["cache", "hold", "buffer"], aliases=["cache top"]),
    op("TOP", "Null TOP",
       "Null TOP is a pass-through TOP used to anchor a stable output path and force a cook. It holds the last input frame. Commonly the final node before an Out TOP or a Select TOP reference.",
       ["null", "passthrough", "output"], aliases=["null top"]),
    op("TOP", "Out TOP",
       "Out TOP marks the final output of a TOP network. There can be multiple Out TOPs (out1..) referenced by parents. It is the boundary that exposed operators read.",
       ["out", "output", "terminal"], aliases=["out top", "outtop"]),
    op("TOP", "Touch In TOP",
       "Touch In TOP receives a TOP over the network from a Touch Out TOP (or another TouchDesigner instance). Parameters: Touch In (sync), Active. Use for multi-machine pipelines.",
       ["touch in", "network", "stream"], aliases=["touch in top"]),
    op("TOP", "Touch Out TOP",
       "Touch Out TOP sends a TOP over the network to a Touch In TOP. Set Active to broadcast. Pair with Touch In TOP for node-to-node streaming.",
        ["touch out", "network", "stream"], aliases=["touch out top"]),
    op("TOP", "Spectrum TOP",
       "Spectrum TOP computes a 2D FFT spectrum from an input TOP image. For audio signal FFT analysis, use Audio Spectrum CHOP (optionally converted via CHOP to TOP).",
       ["spectrum", "fft", "frequency", "visualizer"], aliases=["spectrum top", "audio spectrum top"]),
    op("TOP", "Luma Level TOP",
       "Luma Level TOP adjusts brightness, gamma, and opacity weighted by pixel luminance without shifting hue as aggressively as Level TOP. Good for luminance keying prep and contrast grading.",
       ["luma", "level", "luminance", "grade"], aliases=["luma top", "luma level top"]),
    op("TOP", "Luma Blur TOP",
       "Luma Blur TOP blurs input 0 using the luminance of input 1 as a per-pixel blur amount map (2 inputs). Useful for depth-of-field and soft masks.",
       ["luma", "blur", "depth", "mask"], aliases=["luma blur top"]),
    op("TOP", "Matte TOP",
       "Matte TOP composites input 0 and input 1 using input 2 as a matte/alpha channel (3 inputs). Classic keying and masking node.",
       ["matte", "alpha", "key", "mask"], aliases=["matte top"]),
    op("TOP", "Monochrome TOP",
       "Monochrome TOP converts a color image to grayscale using per-channel weights. Parameters: Red/Green/Blue Weight. Use for B&W looks.",
       ["monochrome", "grayscale", "bw"], aliases=["monochrome top"]),
    op("TOP", "Chroma Key TOP",
       "Chroma Key TOP removes a chosen HSV color range (green/blue screen) from an image. Parameters: huemin/huemax, hsoftlow/hsofthigh, satmin/satmax, valmin/valmax, invert.",
       ["chroma", "key", "greenscreen", "spill"], aliases=["chroma key top", "chromakey"]),
    op("TOP", "Switch TOP",
       "Switch TOP selects one of several input TOPs based on the Index parameter (0..n). Use to swap sources programmatically or via CHOP export.",
       ["switch", "select", "index"], aliases=["switch top"]),
    op("TOP", "Cross TOP",
       "Cross TOP cross-fades between 2 input TOPs using the Cross Fade parameter. Useful for smooth transitions and mixing two video sources.",
       ["cross", "mix", "blend", "fade", "crossfade"], aliases=["cross top", "mix", "mix top", "xfade"]),
    op("TOP", "Cache Select TOP",
       "Cache Select TOP pulls a single cached frame by index from a Cache TOP (0 direct inputs; set its 'cachetop' reference). Use for flipbooks, frame delays, and slit-scan effects.",
       ["cache", "select", "sequence", "frames", "flipbook"], aliases=["cache select top", "sequence top"]),
    op("TOP", "Reorder TOP",
       "Reorder TOP remaps output R/G/B/A channels from up to 4 input TOPs (1..4 inputs). Essential for packing masks, displacement maps, and GPU data textures.",
       ["reorder", "channel", "pack", "rgba"], aliases=["reorder top"]),
    op("TOP", "Blob Track TOP",
       "Blob Track TOP performs GPU blob tracking on an input TOP (1..2 inputs), highlighting tracked regions and feeding blob coordinates to Blob Track CHOP / Info DAT.",
       ["blob", "track", "camera", "interactive"], aliases=["blob track top", "blob track"]),
    op("TOP", "Web Render TOP",
       "Web Render TOP embeds a Chromium browser rendering directly to a TOP texture (0 direct inputs). Use to display web UIs and live HTML/JS inside TouchDesigner.",
       ["web", "render", "browser", "chromium"], aliases=["web render top", "web render", "webrender"], min_version="2021.10000"),
    op("TOP", "Video Device Out TOP",
       "Video Device Out TOP sends a TOP to an output device (SDI/display). Parameters: Device, Signal, Output Resolution. Use for live show output / broadcast.",
       ["video out", "output", "sdi", "broadcast"], aliases=["video device out top"]),
]

# ===========================================================================
# MAT FAMILY
# ===========================================================================
RECORDS += [
    op("MAT", "Phong MAT",
       "Phong MAT is a material using the Phong lighting model (diffuse + specular). Parameters: diffr/diffg/diffb, specr/specg/specb, shininess, environment map, and texture maps. Apply to a Geometry COMP's 'material' parameter.",
       ["phong", "material", "lighting", "specular"], aliases=["phong mat", "phong"]),
    op("MAT", "PBR MAT",
       "PBR MAT is a physically-based material for modern rendering. Parameters: basecolorr/g/b, metallic, roughness, emissive, normal map, and Environment Light COMP reflections.",
       ["pbr", "material", "physically", "lighting"], aliases=["pbr mat", "pbr", "pbrmaterial"], min_version="2022.20000"),
    op("MAT", "Constant MAT",
       "Constant MAT renders geometry as a flat unlit color (no lighting). Parameters: colorr/colorg/colorb, alpha. Good for overlays, lines, or mattes.",
       ["constant mat", "material", "flat"], aliases=["constant mat", "constantmat"]),
    op("MAT", "Point Sprite MAT",
       "Point Sprite MAT renders SOP/POP points as camera-facing point sprites with optional color map and size attenuation. Parameters: colorr/g/b, alpha, colormap, pointsize, pointscaleattrib.",
       ["point sprite", "particles", "sprite", "billboard", "material"], aliases=["point sprite mat", "point sprite", "billboard"]),
]

# ===========================================================================
# CHOP FAMILY
# ===========================================================================
RECORDS += [
    op("CHOP", "LFO CHOP",
       "LFO CHOP generates oscillating channel values (sine, triangle, square, ramp, random). Parameters: Type, Frequency, Amplitude, Phase, Offset, Reset. Output is a channel you can export to a parameter with exportOPar. Use the 'Type' menu for waveform shape.",
       ["lfo", "oscillator", "animation", "wave"], aliases=["lfo", "lfocop"]),
    op("CHOP", "Constant CHOP",
       "Constant CHOP holds a static channel value you can animate or export. Parameters: Value (per-channel), Export. Commonly exported onto TOP/COMP parameters to drive motion. Set in Python: op('constant1').par.value0 = 0.5.",
       ["constant", "value", "export"], aliases=["constant chop"]),
    op("CHOP", "Audio Device In CHOP",
       "Audio Device In CHOP captures audio from an input device into CHOP channels (L/R etc.). Parameters: Device, Channels, Rate. Feed into Audio Spectrum CHOP or Math/Filter for audio-reactive visuals.",
       ["audio", "input", "sound", "mic"], aliases=["audio device in", "audioin"]),
    op("CHOP", "Audio Spectrum CHOP",
       "Audio Spectrum CHOP computes the FFT of an audio CHOP into frequency channels. Input is an audio CHOP (e.g. Audio Device In). Parameters: FFT Size, Frequency Bins, Window. Use for audio analysis.",
       ["audio", "spectrum", "fft", "analysis"], aliases=["audio spectrum chop"]),
    op("CHOP", "Math CHOP",
       "Math CHOP performs per-channel math: Channel Pre-Op (sqrt, abs, etc.), Multiply, Add, Combine Channels, Range mapping. Use to normalize audio (range 0..1) before export or to remap values.",
       ["math", "normalize", "range", "scale"], aliases=["math chop", "mathcop"]),
    op("CHOP", "Filter CHOP",
       "Filter CHOP smooths/filters channel data (1..2 inputs). Parameters: type (gauss, halfgauss, box, halfbox, edge, sharpen), width (seconds/frames), filterpersample. Use after audio or sensor input to smooth envelopes.",
       ["filter", "smooth", "lowpass"], aliases=["filter chop"]),
    op("CHOP", "Audio Oscillator CHOP",
       "Audio Oscillator CHOP generates sample-rate-accurate audio waveforms (0..3 inputs). Parameters: frequency, amp, waveform type. Use for audio synthesis and modulation.",
       ["oscillator", "wave", "audio", "synth"], aliases=["audio oscillator chop", "oscillator chop", "oscillator"]),
    op("CHOP", "Audio File In CHOP",
       "Audio File In CHOP plays an audio file from disk into CHOP channels (0 direct inputs). Parameters: file, play, speed. Feed into Audio Spectrum CHOP or Audio Device Out CHOP.",
       ["audio", "file", "music", "wav"], aliases=["audio file in chop", "audio file in"]),
    op("CHOP", "Noise CHOP",
       "Noise CHOP generates 1D/3D noise over time per channel. Parameters: Type (Random, Turbulence, etc.), Amplitude, Frequency, Seed, Animate. Use to drive organic motion.",
       ["noise", "random", "organic"], aliases=["noise chop"]),
    op("CHOP", "Trail CHOP",
       "Trail CHOP records the recent history of a channel into a buffer of N samples, useful for oscilloscope-style displays or motion trails. Parameters: Length, Clear. Export the output to a TOP via a CHOP to TOP conversion.",
       ["trail", "history", "buffer", "oscilloscope"], aliases=["trail chop"]),
    op("CHOP", "Speed CHOP",
       "Speed CHOP integrates a channel over time (or derivative with the Mode), producing a moving value from a rate. Parameters: Speed, Reset. Use to convert velocity into position.",
       ["speed", "integrate", "position"], aliases=["speed chop"]),
    op("CHOP", "Trigger CHOP",
       "Trigger CHOP generates a timed envelope (attack/hold/decay) when its input crosses a threshold. Parameters: Threshold, Attack, Hold, Decay. Great for beat/event pulses.",
       ["trigger", "envelope", "pulse", "beat"], aliases=["trigger chop"]),
    op("CHOP", "Count CHOP",
       "Count CHOP counts events: increments/decrements on rising edges or by step. Parameters: Count Mode, Step, Reset. Use for counters and sequencers.",
       ["count", "counter", "increment"], aliases=["count chop"]),
    op("CHOP", "Logic CHOP",
       "Logic CHOP performs boolean/comparison logic across channels: combine with AND/OR/XOR, or convert to On/Off with a Threshold. Parameters: Channel Pre-Op, Combine Channels, Convert. Use for state machines.",
       ["logic", "boolean", "compare"], aliases=["logic chop"]),
    op("CHOP", "Switch CHOP",
       "Switch CHOP selects one of several input CHOPs by the Index parameter. Use to route signal sources programmatically.",
       ["switch", "select", "route"], aliases=["switch chop"]),
    op("CHOP", "Merge CHOP",
       "Merge CHOP combines multiple CHOPs' channels. Parameters: Merge (Append, Replace, etc.), Channel Names. Use to assemble a multi-channel signal.",
       ["merge", "combine", "channels"], aliases=["merge chop"]),
    op("CHOP", "Select CHOP",
       "Select CHOP extracts a subset of channels from another CHOP. Parameters: CHOP, Channel Names. Use to isolate the channels you need.",
       ["select", "extract", "subset"], aliases=["select chop"]),
    op("CHOP", "Analyze CHOP",
       "Analyze CHOP computes statistics over channels: average, maximum, minimum, RMS, slope. Parameters: Function, Window. Use for level meters and beat detection helpers.",
       ["analyze", "average", "rms", "stats"], aliases=["analyze chop"]),
    op("CHOP", "Resample CHOP",
       "Resample CHOP changes the sample rate / frame mode of a CHOP. Parameters: Method, Sample Rate, Extend. Use to align audio-rate and animation-rate data.",
       ["resample", "sample", "rate"], aliases=["resample chop"]),
    op("CHOP", "Splice CHOP",
       "Splice CHOP inserts/replaces a section of one CHOP with another. Parameters: Trim, Insert. Useful for editing recorded performance data.",
       ["splice", "insert", "edit"], aliases=["splice chop"]),
    op("CHOP", "Envelope CHOP",
       "Envelope CHOP creates an ADSR-style envelope driven by trigger events. Parameters: Attack, Decay, Sustain, Release. Use for animation envelopes.",
       ["envelope", "adsr", "animation"], aliases=["envelope chop"]),
    op("CHOP", "Pattern CHOP",
       "Pattern CHOP generates repeating patterns (linear ramp, sine, square, etc.) across a defined length. Parameters: Type, Length, Speed. Use for stepping sequences.",
       ["pattern", "sequence", "ramp"], aliases=["pattern chop"]),
    op("CHOP", "Keyboard In CHOP",
       "Keyboard In CHOP reports key states (down/up) and values from the keyboard. Parameters: Key, Channel Names. Use for interactive control.",
       ["keyboard", "key", "input", "interactive"], aliases=["keyboard in", "keyboardin"]),
    op("CHOP", "Mouse In CHOP",
       "Mouse In CHOP reports mouse position (u,v) and buttons. Use for cursor-driven interaction on a perform window.",
       ["mouse", "input", "cursor", "interactive"], aliases=["mouse in", "mousein"]),
    op("CHOP", "OSC In CHOP",
       "OSC In CHOP receives Open Sound Control messages over UDP. Parameters: Network Address, Port, Message Direction. Each OSC address becomes a channel. Use for phone/tablet controllers.",
       ["osc", "open sound control", "udp", "network"], aliases=["osc in", "oscin"]),
    op("CHOP", "OSC Out CHOP",
       "OSC Out CHOP sends CHOP channels as OSC messages over UDP. Parameters: Network Address, Port. Pair with OSC In CHOP or external OSC apps.",
       ["osc", "out", "network", "udp"], aliases=["osc out", "oscout"]),
    op("CHOP", "MIDI In CHOP",
       "MIDI In CHOP receives MIDI notes/CC from a device. Parameters: Device, MIDI Port, Channel. Output channels represent note velocity, pitch, CC values. Use for instrument control.",
       ["midi", "in", "notes", "cc"], aliases=["midi in", "midiin"]),
    op("CHOP", "Timer CHOP",
       "Timer CHOP is a full-featured timing/sequencing engine: segments, cues, speed, go/stop. Parameters: Length, Speed, Play, Cue. The 'timer' callback drives show-control sequences. Very powerful for timelines.",
       ["timer", "sequence", "cue", "timeline", "show"], aliases=["timer chop"]),
    op("CHOP", "Beat CHOP",
       "Beat CHOP detects the beat/tempo from an audio input and outputs beats and BPM. Parameters: Sensitivity, Min/Max BPM. Use the 'beat' channel to trigger visuals.",
       ["beat", "bpm", "tempo", "audio"], aliases=["beat chop"]),
    op("CHOP", "Pulse CHOP",
       "Pulse CHOP outputs a single-sample pulse (0/1) at intervals or on events. Parameters: Pulse Rate, Pulse Width. Use to trigger actions on a schedule.",
       ["pulse", "trigger", "clock"], aliases=["pulse chop"]),
    op("CHOP", "SOP to CHOP",
       "SOP to CHOP extracts SOP attributes (positions, normals, colors) into CHOP channels for further processing. Parameters: SOP, Attributes. Use for geometry-driven data.",
       ["sop to chop", "extract", "attributes"], aliases=["sop to chop", "soptochop"]),
    op("CHOP", "DAT to CHOP",
       "DAT to CHOP converts table/cell data from a DAT into CHOP channels (0 direct inputs). Set the 'dat' parameter, 'firstcolumn' (ignored, names, values; default names), and 'firstrow' (default values).",
       ["dat to chop", "convert", "table"], aliases=["dat to chop", "dattochop"]),
    op("CHOP", "Expression CHOP",
       "Expression CHOP computes Python expressions per sample across input CHOP channels (1..9999 inputs). Use for custom math and conditionals on signals.",
       ["expression", "evaluate", "math"], aliases=["expression chop", "evaluate chop"]),
    op("CHOP", "Lookup CHOP",
       "Lookup CHOP remaps an input index channel through a lookup table (another CHOP) — like a 1D sampler. Parameters: Index, Lookup CHOP. Use for wavetable/animation retiming.",
       ["lookup", "remap", "index", "wavetable"], aliases=["lookup chop"]),
    op("CHOP", "Wave CHOP",
       "Wave CHOP generates an audio-rate waveform (sine/square/saw/triangle) with frequency modulation. Used for synthesis and audio-rate modulation sources.",
       ["wave", "oscillator", "audio", "synth"], aliases=["wave chop"]),
]

# ===========================================================================
# SOP FAMILY
# ===========================================================================
RECORDS += [
    op("SOP", "Box SOP",
       "Box SOP creates a box primitive. Parameters: Size (sx,sy,sz), Center, Divisions (sx,sy,sz), Type (Polygon/Bezier/NURBS). The base primitive for most 3D scenes.",
       ["box", "cube", "primitive", "geometry"], aliases=["box sop"]),
    op("SOP", "Sphere SOP",
       "Sphere SOP creates a sphere. Parameters: Primitive Type (Polygon/Bezier/NURBS), Radius, Frequency/Rows, Orbit. Use as planets, balls, particles base.",
       ["sphere", "ball", "primitive"], aliases=["sphere sop"]),
    op("SOP", "Grid SOP",
       "Grid SOP creates a planar grid of points/primitives. Parameters: Size, Rows, Cols, Center. Use for terrain, displacement surfaces, and point clouds.",
       ["grid", "plane", "terrain", "points"], aliases=["grid sop"]),
    op("SOP", "Tube SOP",
       "Tube SOP creates a tube (cylinder with caps or open). Parameters: Radius, Height, Rows, Caps. Use for columns, pipes and procedural shapes.",
       ["tube", "cylinder", "pipe"], aliases=["tube sop"]),
    op("SOP", "Torus SOP",
       "Torus SOP creates a donut/torus. Parameters: Radius (major/minor), Rows, Columns. Use for rings and Orbit-style visuals.",
       ["torus", "donut", "ring"], aliases=["torus sop"]),
    op("SOP", "Circle SOP",
       "Circle SOP creates a circle/disk. Parameters: Radius, Center, Rows, Type. Use as a 2D primitive or particle disk.",
       ["circle", "disk", "2d"], aliases=["circle sop"]),
    op("SOP", "Rectangle SOP",
       "Rectangle SOP creates a rectangle in the XY plane. Parameters: Size, Center, Rows/Cols. Use for panels and flat geometry.",
       ["rectangle", "plane", "flat"], aliases=["rectangle sop"]),
    op("SOP", "Line SOP",
       "Line SOP creates a line of N points between two endpoints. Parameters: Begin/End, Points. Use for paths and connecting geometry.",
       ["line", "path", "points"], aliases=["line sop"]),
    op("SOP", "Null SOP",
       "Null SOP is a pass-through SOP used to anchor a stable output path and control cooking. Standard terminal before an Out SOP or a Geometry COMP's 'Geometry' parameter.",
       ["null", "passthrough", "output"], aliases=["null sop"]),
    op("SOP", "Merge SOP",
       "Merge SOP combines multiple SOP streams into one. Parameters: Merge, Consolidate. Use to assemble complex geometry from primitives.",
       ["merge", "combine", "join"], aliases=["merge sop"]),
    op("SOP", "Switch SOP",
       "Switch SOP selects one of several input SOPs by the Index parameter. Use to swap geometry programmatically.",
       ["switch", "select", "index"], aliases=["switch sop"]),
    op("SOP", "Transform SOP",
       "Transform SOP moves, rotates and scales geometry. Parameters: Translate, Rotate, Scale, Pivot. Input is a SOP; output is the transformed geometry. Chain multiple for compound transforms.",
       ["transform", "translate", "rotate", "scale"], aliases=["transform sop"]),
    op("SOP", "Copy SOP",
       "Copy SOP replicates a source SOP many times, driven by a template (points of another SOP). Parameters: Number of Copies (or use template points), Transform. The classic instancing primitive before the instancing system.",
       ["copy", "instance", "replicate", "duplicate"], aliases=["copy sop"]),
    op("SOP", "Metaball SOP",
       "Metaball SOP creates smooth blobby surfaces from metaball points. Parameters: Radius, Exponent, Threshold. Use for organic/liquid looks.",
       ["metaball", "blob", "organic"], aliases=["metaball sop"]),
    op("SOP", "Particle SOP",
       "Particle SOP simulates CPU particles from an input source SOP (1..4 inputs: source, force, collision, attractor). Parameter 'life' controls particle lifetime. Render with a Geometry COMP and Point Sprite MAT.",
       ["particle", "simulation", "sop", "points"], aliases=["particle sop"]),
    op("SOP", "Text SOP",
       "Text SOP creates 2D/3D text geometry (0 direct inputs). Parameters: text, font, fontsize, spacing, and extrude options for 3D lettering (often rendered with Phong/PBR/Constant MAT).",
       ["text", "font", "label", "3d", "title"], aliases=["text sop", "font sop"]),
    op("SOP", "Extrude SOP",
       "Extrude SOP extrudes a 2D profile (e.g. from a Font/Text SOP) into 3D along a path. Parameters: Depth, Cap, Divisions. Use for 3D letters and shapes.",
       ["extrude", "3d", "depth"], aliases=["extrude sop"]),
    op("SOP", "Revolve SOP",
       "Revolve SOP revolves a 2D profile around an axis to create lathe-style geometry. Parameters: Axis, Start/End Angle, Divisions. Use for vases, bottles, rings.",
       ["revolve", "lathe", "surface"], aliases=["revolve sop"]),
    op("SOP", "Skin SOP",
       "Skin SOP binds geometry to a skeleton for skeletal deformation. Parameters: Capture, Deform. Used in character/object deformation pipelines.",
       ["skin", "skeleton", "deform"], aliases=["skin sop"]),
    op("SOP", "Noise SOP",
       "Noise SOP displaces geometry points using 3D noise. Parameters: Transform (amp per axis), Noise Type, Frequency, Seed. Create organic deformed surfaces.",
       ["noise", "displace", "deform", "organic"], aliases=["noise sop"]),
    op("SOP", "Point SOP",
       "Point SOP edits per-point attributes (position, color, normals, scale) via expressions or parameters. Parameters: Position, Color, Scale. Core node for procedural geometry.",
       ["point", "attribute", "position", "color"], aliases=["point sop"]),
    op("SOP", "Facet SOP",
       "Facet SOP controls face smoothness / consolidation and computes normals. Parameters: Cusp Polygons, Faceting, Compute Normals. Use to smooth or harden shading.",
       ["facet", "normals", "smooth", "cusp"], aliases=["facet sop"]),
    op("SOP", "Join SOP",
       "Join SOP connects/bridges multiple SOP surfaces into one continuous surface. Parameters: Tolerance, Consolidate. Use to weld separate primitives.",
       ["join", "weld", "bridge"], aliases=["join sop"]),
    op("SOP", "Divide SOP",
       "Divide SOP subdivides/retessellates polygons into triangles or smaller polygons. Parameters: Triangulate, Maximum Edges. Use to clean up geometry for deformation.",
       ["divide", "triangulate", "tessellate"], aliases=["divide sop"]),
    op("SOP", "Group SOP",
       "Group SOP defines a named subset of primitives/points for later operations. Parameters: Group Name, Entity, Pattern. Use to target specific parts of geometry.",
       ["group", "subset", "selection"], aliases=["group sop"]),
    op("SOP", "Delete SOP",
       "Delete SOP removes primitives/points by pattern or group. Parameters: Entity, Operation, Pattern. Use to carve geometry.",
       ["delete", "remove", "prune"], aliases=["delete sop"]),
    op("SOP", "Attribute Create SOP",
       "Attribute Create SOP adds or modifies geometry attributes (color, uv, custom). Parameters: Attribute Name, Type, Value. Essential for feeding shaders and instances.",
       ["attribute", "create", "color", "uv"], aliases=["attribute create sop"]),
    op("SOP", "Magnet SOP",
       "Magnet SOP deforms input geometry points using metaball force fields (2 inputs: geometry and metaballs). Use for smooth local push/pull deformations.",
       ["magnet", "metaball", "deform", "force"], aliases=["magnet sop"]),
    op("SOP", "Carve SOP",
       "Carve SOP slices a primitive at a parameter position (like extracting a cross-section). Parameters: First/Second U/V, Extract. Use for reveals and section cuts.",
       ["carve", "slice", "section"], aliases=["carve sop"]),
    op("SOP", "Blend SOP",
       "Blend SOP interpolates/morphs between multiple input SOPs with matching topology using blend weights. Use for geometric transitions.",
       ["blend", "morph", "transition", "dissolve"], aliases=["blend sop", "dissolve sop"]),
    op("SOP", "Wireframe SOP",
       "Wireframe SOP renders only the edges of geometry as lines. Parameters: Wire Frame, Use Corner. Use for holographic/blueprint looks.",
       ["wireframe", "edges", "lines"], aliases=["wireframe sop"]),
    op("SOP", "Sort SOP",
       "Sort SOP reorders primitives/points by criteria (position, random, attribute). Parameters: Sort By, Random Seed. Use for procedural organization and animation order.",
       ["sort", "order", "random"], aliases=["sort sop"]),
]

# ===========================================================================
# DAT FAMILY
# ===========================================================================
RECORDS += [
    op("DAT", "Table DAT",
       "Table DAT stores a 2D grid of text cells (spreadsheet). Access cells: op('table1')['r1','c1'].value or .val. Edit via .setCell() / .setRow(). Common data store for scripts.",
       ["table", "spreadsheet", "cells", "data"], aliases=["table", "table dat"]),
    op("DAT", "Text DAT",
       "Text DAT stores free-form multi-line text and can execute as a script (Python) or hold GLSL/JSON. Members: .text, .run(), .storage. Set the 'lang' parameter to 'python' to run it. The classic place to put a TouchDesigner script.",
       ["text", "script", "python", "dat"], aliases=["text dat", "script"]),
    op("DAT", "Script DAT",
       "Script DAT runs Python each frame or on demand via the run() callback. Members: .text, .run(), .storage. Python class scriptDAT_Class. For periodic execution set the Execute parameter (On Start, On Frame Start, On Frame End, etc.).",
       ["script", "python", "dat", "callback"], aliases=["script dat"]),
    op("DAT", "Web Client DAT",
       "Web Client DAT performs HTTP requests from inside TouchDesigner. Use op('web1').fetch(url, method) and handle responses in the onResponse callback. Set callbacks: onResponse, onError. Useful for talking to REST APIs, OSC bridges, or local MCP endpoints.",
       ["http", "api", "request", "rest", "web"], aliases=["web client", "webclient", "http dat"]),
    op("DAT", "OSC In DAT",
       "OSC In DAT receives OSC messages and formats them as table rows. Parameters: Network Address, Port, Address Scope. Each message becomes a row with address + arguments. Use for custom OSC parsing.",
       ["osc", "in", "network", "dat"], aliases=["osc in dat", "oscin dat"]),
    op("DAT", "OSC Out DAT",
       "OSC Out DAT sends OSC messages from table rows. Parameters: Network Address, Port. Pair with OSC In DAT or external OSC apps.",
       ["osc", "out", "network", "dat"], aliases=["osc out dat"]),
    op("DAT", "MIDI In DAT",
       "MIDI In DAT receives raw MIDI events as table rows (note on/off, CC, pitch). Parameters: Device, Channel. Use for fine-grained MIDI handling beyond MIDI In CHOP.",
       ["midi", "in", "events", "dat"], aliases=["midi in dat"]),
    op("DAT", "UDP In DAT",
       "UDP In DAT receives raw UDP packets as text rows. Parameters: Network Address, Port, Protocol. Use for custom network protocols and sensors.",
       ["udp", "in", "network", "dat"], aliases=["udp in dat"]),
    op("DAT", "UDP Out DAT",
       "UDP Out DAT sends raw UDP packets (text) to an address. Parameters: Network Address, Port. Use for sending data to external systems.",
       ["udp", "out", "network", "dat"], aliases=["udp out dat"]),
    op("DAT", "TCP/IP DAT",
       "TCP/IP DAT maintains a TCP client connection, sending/receiving text packets. Parameters: Address, Port, Connect. Use for robust socket communication.",
       ["tcp", "network", "socket", "dat"], aliases=["tcp dat", "tcpip dat"]),
    op("DAT", "Serial DAT",
       "Serial DAT reads/writes a serial port. Parameters: Port, Baud Rate. Use for Arduino and other serial hardware.",
       ["serial", "arduino", "hardware", "dat"], aliases=["serial dat"]),
    op("DAT", "File In DAT",
       "File In DAT reads a text/table file from disk and updates on change. Parameters: File, Rows. Use to load CSV/JSON configuration.",
       ["file", "in", "read", "csv", "dat"], aliases=["file in dat"]),
    op("DAT", "File Out DAT",
       "File Out DAT writes its contents to a file on disk. Parameters: File, Write. Use for logging and exporting data.",
       ["file", "out", "write", "dat"], aliases=["file out dat"]),
    op("DAT", "Execute DAT",
       "Execute DAT runs Python on project events: On Start, On Exit, On Frame Start/End, On Movie Start/End. Use for global lifecycle hooks.",
       ["execute", "events", "lifecycle", "python"], aliases=["execute dat"]),
    op("DAT", "Panel Execute DAT",
       "Panel Execute DAT runs Python on UI panel events (value change, click, rollover) of a specified panel component. Parameters: Panel, Events. Use for custom widget behavior.",
       ["panel", "execute", "ui", "events"], aliases=["panel execute dat"]),
    op("DAT", "CHOP Execute DAT",
       "CHOP Execute DAT runs Python when CHOP channels cross thresholds (On Value Change, On CHOP Start/End). Parameters: CHOP, Channels. Use for event triggers.",
       ["chop", "execute", "trigger", "events"], aliases=["chop execute dat"]),
    op("DAT", "Parameter Execute DAT",
       "Parameter Execute DAT runs Python when parameters change (On Value Change, On Pulse). Parameters: Ops, Parameters. Use to react to UI/parameter edits.",
       ["parameter", "execute", "change", "events"], aliases=["parameter execute dat"]),
    op("DAT", "Select DAT",
       "Select DAT references rows/columns of another DAT without copying. Parameters: DAT, Select Rows/Columns. Use to expose a stable subset.",
       ["select", "reference", "subset"], aliases=["select dat"]),
    op("DAT", "Folder DAT",
       "Folder DAT lists files/folders in a directory as rows. Parameters: Folder, File Mask, Recursive. Use to build media playlists and asset browsers.",
       ["folder", "files", "list", "browser"], aliases=["folder dat"]),
    op("DAT", "Multi Touch In DAT",
       "Multi Touch In DAT receives tuio/multitouch events as rows. Parameters: Port. Use for touch walls and interactive surfaces.",
       ["multitouch", "touch", "tuio", "interactive"], aliases=["multi touch in dat"]),
    op("DAT", "Error DAT",
       "Error DAT logs operator errors and warnings across a scope as table rows. Essential for automated monitoring, health checks, and debugging TouchDesigner networks.",
       ["error", "warning", "debug", "log", "dat"], aliases=["error dat"]),
    op("DAT", "OP Find DAT",
       "OP Find DAT searches operators by path, name, family, tags, or type and lists matching paths and metadata as table rows.",
       ["find", "search", "query", "operators", "dat"], aliases=["op find dat", "opfind"]),
    op("DAT", "FIFO DAT",
       "FIFO DAT is a first-in-first-out queue of rows with a maximum length. Use to buffer event logs and sensor streams.",
       ["fifo", "queue", "buffer"], aliases=["fifo dat"]),
    op("DAT", "Evaluate DAT",
       "Evaluate DAT runs Python expressions or formulas across cells of an input Table DAT, producing a transformed table.",
       ["evaluate", "expression", "formula", "table", "dat"], aliases=["evaluate dat"]),
    op("DAT", "Web Server DAT",
       "Web Server DAT hosts an embedded HTTP/WebSocket server inside TouchDesigner (with callbacks for onHTTPRequest and WebSocket events). Useful for REST bridges and local MCP endpoints.",
       ["http", "server", "websocket", "api", "dat"], aliases=["web server dat", "webserver"]),
]

# ===========================================================================
# COMP FAMILY
# ===========================================================================
RECORDS += [
    op("COMP", "Container COMP",
       "Container COMP is a panel/UI container that holds children and can be a 2D UI panel or a 3D object. Parameters: Background, Borders, Panel (width/height/align). The backbone of UI and nested networks.",
       ["container", "panel", "ui", "network"], aliases=["container", "container comp"]),
    op("COMP", "Base COMP",
       "Base COMP is a generic organization/extension container with no rendering or UI of its own. Use it to group logic, store extensions, and create custom components. The default choice for a custom COMP.",
       ["base", "component", "organize", "extension"], aliases=["base", "base comp"]),
    op("COMP", "Geometry COMP",
       "Geometry COMP holds SOP geometry and a material for rendering. Set the 'Material' parameter to a MAT, and 'Geometry' to a SOP. Connect it to a Render TOP via a Camera COMP and Light COMP.",
       ["geometry", "render", "3d", "material"], aliases=["geo", "geometry comp"]),
    op("COMP", "Camera COMP",
       "Camera COMP defines a viewpoint for rendering. Parameters: Position, Look At, FOV, Near/Far. Reference its path in a Render TOP's Camera parameter.",
       ["camera", "render", "viewpoint", "fov"], aliases=["camera", "camera comp"]),
    op("COMP", "Light COMP",
       "Light COMP defines a light source for rendering (point, distant, cone, etc.). Parameters: Light Type, Color, Intensity, Cone. Reference it in a Render TOP's Light parameter.",
       ["light", "render", "illumination"], aliases=["light", "light comp"]),
    op("COMP", "Environment Light COMP",
       "Environment Light COMP lights a scene using an environment map (a TOP). Parameters: Env Map, Intensity. Use with PBR MAT for realistic reflections.",
       ["environment", "light", "pbr", "reflection"], aliases=["environment light comp"], min_version="2022.20000"),
    op("COMP", "Null COMP",
       "Null COMP is a pass-through COMP anchor (no transform change). Use it to expose a stable path and a clean input/output boundary in COMP networks.",
       ["null", "passthrough", "anchor"], aliases=["null comp"]),
    op("COMP", "Animation COMP",
       "Animation COMP stores keyframe animation curves inside a component and outputs them as CHOP channels for timeline-driven motion.",
       ["animation", "keyframe", "curves", "timeline"], aliases=["animation comp"]),
    op("COMP", "Select COMP",
       "Select COMP references another COMP (or its output) without copying. Parameters: COMP, Select. Use to pull in geometry/UI from elsewhere at a stable path.",
       ["select", "reference"], aliases=["select comp"]),
    op("COMP", "Window COMP",
       "Window COMP opens a separate OS window for a render/UI network or acts as the target for Perform Mode. Parameters: Window Operator (the COMP to display), Borders, Always On Top.",
       ["window", "output", "display", "perform"], aliases=["window comp", "perform"]),
    op("COMP", "Time COMP",
       "Time COMP defines a local component timeline (frame, rate, range, play) independent of or synced to root.time.",
       ["time", "timeline", "rate", "play", "comp"], aliases=["time comp"]),
    op("COMP", "Widget COMP",
       "Widget COMP is the base container for TouchDesigner's modern parameter-driven UI widgets (sliders, knobs, buttons, toggles).",
       ["widget", "ui", "panel", "control"], aliases=["widget comp", "panel comp"]),
    op("COMP", "Button COMP",
       "Button COMP is a clickable UI button. Parameters: Button State, Momentary/Toggle, Label. Read .panel.state or .par.value0 in scripts. Use for controls.",
       ["button", "ui", "click", "control"], aliases=["button comp"]),
    op("COMP", "Slider COMP",
       "Slider COMP is a draggable value slider (horizontal/vertical). Parameters: Slider Min/Max, Value. Export its value to drive parameters.",
       ["slider", "ui", "value", "control"], aliases=["slider comp"]),
    op("COMP", "Text COMP",
       "Text COMP displays editable/static text in the UI. Parameters: Text, Font, Align, Editable. Use for readouts and inputs.",
       ["text", "ui", "label", "display"], aliases=["text comp"]),
    op("COMP", "Replicator COMP",
       "Replicator COMP dynamically creates and updates sibling operator clones from rows of a template Table DAT via callbacks.",
       ["replicator", "clone", "dynamic", "table"], aliases=["replicator comp"]),
    op("COMP", "Field COMP",
       "Field COMP provides an interactive single-line text input UI panel widget for forms, search bars, and labels.",
       ["field", "text", "input", "ui"], aliases=["field comp"]),
    op("COMP", "Geo Text COMP",
       "Geo Text COMP renders fast GPU 2D/3D text directly inside a Geometry/Render TOP pipeline with minimal overhead.",
       ["geo text", "text", "3d", "render", "font"], aliases=["geo text comp", "geotext"]),
    op("COMP", "List COMP",
       "List COMP renders high-performance custom tables, trees, and scrollable lists via Python callbacks.",
       ["list", "table", "ui", "scroll"], aliases=["list comp"]),
    op("COMP", "Annotate COMP",
       "Annotate COMP creates colored documentation boxes, headers, and comments inside a TouchDesigner network to organize graphs cleanly.",
       ["annotate", "comment", "docs", "layout", "network"], aliases=["annotate comp", "annotate"]),
    op("COMP", "Engine COMP",
       "Engine COMP runs a separate TouchDesigner process/file as a sub-engine for parallel processing/isolation. Parameters: File, Parameters. Advanced scaling tool.",
       ["engine", "process", "parallel"], aliases=["engine comp"]),
]

# ===========================================================================
# POP FAMILY (GPU Point Operators) -- version gated
# ===========================================================================
RECORDS += [
    op("POP", "Particle POP",
       "Particle POP simulates GPU particles from an input POP emitter (1 input). Parameters: targetpop, life, birthattr, birthrate, maxparticles. Render inside a Geometry COMP with a Point Sprite MAT or Render TOP.",
       ["pop", "particle", "solver", "simulate"], aliases=["particle pop", "pop solver"], min_version="2023.10000"),
    op("POP", "Point Generator POP",
       "Point Generator POP generates GPU point clouds with shapes (sphere, box, torus, tube, rectangle, circle) and numpoints (0 inputs). Common emitter before Particle POP or Noise POP.",
       ["pop", "points", "generate", "emitter", "particles"], aliases=["point generator pop", "pop location"], min_version="2023.10000"),
    op("POP", "Force Radial POP",
       "Force Radial POP applies radial attraction/repulsion force attributes to POP points (1 input). Combine with Particle POP for vortex and gravity-like motion.",
       ["pop", "force", "radial", "particles"], aliases=["force radial pop", "pop force"], min_version="2023.10000"),
    op("POP", "Field POP",
       "Field POP computes scalar/vector weight fields over POP points (1 input). Parameters: attrclass, mode, sizex/y/z, radx/y/z. Useful for falloffs and masked deformations.",
       ["pop", "field", "weight", "falloff", "particles"], aliases=["field pop"], min_version="2023.10000"),
    op("POP", "Noise POP",
       "Noise POP displaces POP point positions or attributes using GPU 3D/4D noise (1 input). Great for organic particle clouds and turbulence.",
       ["pop", "noise", "turbulence", "displace"], aliases=["noise pop"], min_version="2023.10000"),
    op("POP", "Transform POP",
       "Transform POP translates, rotates, and scales POP points on the GPU (1..2 inputs).",
       ["pop", "transform", "translate", "rotate"], aliases=["transform pop"], min_version="2023.10000"),
    op("POP", "Attribute POP",
       "Attribute POP creates, renames, or deletes per-point/primitive/vertex attributes on a POP stream (1 input).",
       ["pop", "attribute", "point", "color"], aliases=["attribute pop"], min_version="2023.10000"),
    op("POP", "GLSL POP",
       "GLSL POP executes custom GLSL compute shaders directly on POP point/vertex/primitive buffers (0..9999 inputs).",
       ["pop", "glsl", "compute", "shader"], aliases=["glsl pop"], min_version="2023.10000"),
    op("POP", "SOP to POP",
       "SOP to POP converts CPU SOP geometry into GPU POP buffers (0 direct inputs; set the 'sop' parameter).",
       ["pop", "sop", "convert", "import"], aliases=["sop to pop", "pop convert"], min_version="2023.10000"),
    op("POP", "TOP to POP",
       "TOP to POP reads TOP image pixels into GPU POP points and attributes (0 direct inputs; set the 'top' parameter).",
       ["pop", "top", "convert", "pointcloud"], aliases=["top to pop"], min_version="2023.10000"),
    op("POP", "CHOP to POP",
       "CHOP to POP reads CHOP channels into GPU POP points and attributes (0 direct inputs; set the 'chop' parameter).",
       ["pop", "chop", "convert", "channels"], aliases=["chop to pop"], min_version="2023.10000"),
    op("POP", "Math POP",
       "Math POP applies arithmetic and range-remapping operations to POP attributes on the GPU (1 input).",
       ["pop", "math", "remap", "attribute"], aliases=["math pop"], min_version="2023.10000"),
    op("POP", "Merge POP",
       "Merge POP combines multiple POP streams into one GPU geometry buffer (0..9999 inputs).",
       ["pop", "merge", "combine"], aliases=["merge pop"], min_version="2023.10000"),
    op("POP", "Feedback POP",
       "Feedback POP loops a downstream POP back to its previous frame on the GPU for trails and iterative simulations (1 input).",
       ["pop", "feedback", "loop", "trails"], aliases=["feedback pop"], min_version="2023.10000"),
    op("POP", "Convert POP",
       "Convert POP converts primitive types (points, lines, polygons) within a POP stream (1 input).",
       ["pop", "convert", "primitives"], aliases=["convert pop"], min_version="2023.10000"),
    op("POP", "Color Mix POP",
       "Color Mix POP blends colors across multiple POP inputs on the GPU (added in 2025.33550).",
       ["pop", "color", "mix", "blend"], aliases=["color mix pop"], min_version="2023.10000"),
    op("POP", "Delaunay POP",
       "Delaunay POP generates Delaunay triangulation over input POP points on the GPU (1 input; added in 2025.33550).",
       ["pop", "delaunay", "triangulate", "mesh"], aliases=["delaunay pop"], min_version="2023.10000"),
    tut("POPs family overview",
        "POPs are TouchDesigner's GPU Point Operators family (2023.10000+ / 2025.33550 ships 104 POPs). Common nodes include Point Generator POP, Particle POP, Force Radial POP, Field POP, Noise POP, Transform POP, Attribute POP, GLSL POP, SOP to POP, TOP to POP, CHOP to POP, Math POP, Merge POP, Feedback POP, Convert POP, Color Mix POP, and Delaunay POP. Note: Houdini-style names like POP Solver, POP Location, POP Force, POP Surface, and forcePOP do not exist in TouchDesigner.",
        ["particle", "pops", "2023", "overview"], aliases=["pops", "particle operators"], min_version="2023.10000"),
]

# ===========================================================================
# PYTHON API
# ===========================================================================
RECORDS += [
    py("OP_Class",
       "OP_Class is the base class for all operators in the TouchDesigner Python API. Key members: .par (parameters), .name, .path, .parent(), .children, .create(opType, name) to make a child operator (e.g. parent().create(noiseTOP, 'n1')), .copy(op) to duplicate, .destroy() to delete, .cook(force=True) to force a cook. Fetch operators with op('name') or parent().op('name').",
       ["python", "base", "api", "op"], aliases=["op", "op class", "op_class"]),
    py("COMP_Class",
       "COMP_Class is the Python class for Container/COMP operators. Members inherit OP_Class and add: .create(), .children (COMP children), .extensions, .panel (panel members for UI), .par for COMP parameters. Access via op('container1').",
       ["python", "comp", "component", "class"], aliases=["comp", "comp class", "comp_class"]),
    py("TOP_Class",
       "TOP_Class is the Python class for TOP operators. Members: .width, .height (cooked resolution), .aspect, .gpuMemory, .par for parameters. Access via op('top1'). Some TOPs (moviefileinTOP_Class) add clip-specific members.",
       ["python", "top", "class"], aliases=["top", "top class", "top_class"]),
    py("CHOP_Class",
       "CHOP_Class is the Python class for CHOP operators. Members: .numChannels, .numSamples, .sampleRate, .channel[index] / .chan(name), .vals, .par. Access channels with op('chop1')['channame'].",
       ["python", "chop", "class", "channel"], aliases=["chop", "chop class", "chop_class"]),
    py("SOP_Class",
       "SOP_Class is the Python class for SOP operators. Members: .numPoints, .numPrims, .points, .prims, .par. Geometry iteration uses .points and .prims with .P (position), .N (normal), .Cd (color) attributes.",
       ["python", "sop", "class", "geometry"], aliases=["sop", "sop class", "sop_class"]),
    py("DAT_Class",
       "DAT_Class is the Python class for DAT operators. Members: .text, .rows, .cols, .cell(row,col), .setCell(), .appendRow(), .clear(). Access cell value: op('table1')[0,'col'].value. Use .text for plain text.",
       ["python", "dat", "class", "table"], aliases=["dat", "dat class", "dat_class"]),
    py("Par_Class",
       "Par_Class represents a single parameter object. Members: .val/.value (current value), .name, .expr (expression string), .mode (constant/expression/binding/export), .enable, .pulse(). Set value: op('top1').par.rotatez = 0.5. Set expression: op('x').par.scale.expr = 'me.time.frame*0.01'.",
       ["python", "par", "parameter", "class"], aliases=["par", "par class", "parameter", "par_class"]),
    py("Cell_Class",
       "Cell_Class represents one cell of a Table DAT. Members: .val (string), .value (typed: number if numeric), .row, .col, .owner. Set: op('t')[0,0].val = 'hello'.",
       ["python", "cell", "dat", "table"], aliases=["cell", "cell class", "cell_class"]),
    py("Channel_Class",
       "Channel_Class represents one CHOP channel. Members: .val/.value (current sample), .name, .samples (all samples), .evalFrame(f), .min/.max. Access: op('chop1')['chan'].value.",
       ["python", "channel", "chop", "class"], aliases=["channel", "channel class", "channel_class"]),
    py("TDStoreTools / storage",
       "storage is a per-operator dictionary for persisting data across cooks and frames: op('x').store('key', value) and op('x').fetch('key'). It survives cook passes and is the recommended way to cache state (vs globals). Also see the `extension` mechanism on Base/COMP for object-oriented state.",
       ["python", "storage", "state", "persist"], aliases=["storage", "store", "tdstoretools", "fetch"]),
    py("ui module",
       "The `ui` module controls the TouchDesigner UI/runtime. Members: ui.message(text), ui.status, ui.panes, ui.viewers, ui.undo (the undo context manager), ui.performMode. Example: with ui.undo: op('x').par.value0 = 1  — wraps mutations in a single Ctrl+Z-able undo block.",
       ["python", "ui", "undo", "runtime"], aliases=["ui", "undo", "ui module"]),
    py("project module",
       "The `project` object is the open project. Members: project.name, project.folder, project.cookRate (frames per second), project.realTime, project.save(path), project.load(path). The timeline lives on the root COMP's time component: root.time.play toggles playback, root.time.rate is its rate, root.time.frame the current frame of the (looping) timeline; project.cook does not exist. absTime.seconds / absTime.frame count from TouchDesigner's start and do not loop with the timeline.",
       ["python", "project", "cook", "timeline"], aliases=["project", "cook", "project module"]),
    py("me object",
       "The `me` object refers to the operator whose script is executing (the 'current' OP). Members: me.time (the time of the current cook), me.parent(), me.var. In a Text DAT script, `me` is that DAT. In parameter expressions, `me` is the operator owning the parameter.",
       ["python", "me", "current", "operator"], aliases=["me", "me object"]),
    py("op() and find() functions",
       "Global lookup functions: op('path') returns an operator by absolute/relative path; op.WToggle not needed. parent() returns the parent COMP; parent(2) the grandparent. root returns the root. findChildren() / findCell() search by name pattern and tags. Use op.TDResources for shared modules. For remote/path lookups use op('opname') and op('/project1/x').",
       ["python", "op", "find", "lookup", "path"], aliases=["op()", "find", "parent()", "root", "findchildren"]),
    py("App_Class",
       "App_Class is the application-level object accessible as `app`. Members: app.samples (sample rate), app.help, app.config, app.updateAll(). Represents the running TouchDesigner application instance.",
       ["python", "app", "application", "class"], aliases=["app", "app class", "app_class"]),
    py("timeClass (me.time)",
       "timeClass represents a cook's time context, accessed as me.time. Members: .frame (current frame), .seconds, .rate (fps), .play. Use in expressions/scripts to drive animation: me.time.frame.",
       ["python", "time", "frame", "seconds"], aliases=["timeclass", "me.time", "time class"]),
    py("dependencies / Par bindings",
       "Parameters can be linked with Bindings (TD 2022+): set a parameter's mode to 'Bind' and bind it to op('other').par.value. Dependencies (td.Par / tdu.Dependency) propagate updates reactively. Custom parameters are added via the 'Custom' parameter page of an operator (Edit Parameter Dialog).",
       ["python", "binding", "dependency", "custom parameter"], aliases=["binding", "dependency", "tdu.dependency", "custom parameter"], min_version="2022.20000"),
    py("tdu module",
       "The `tdu` module holds utilities: tdu.Dependency(val), tdu.FileTypes, tdu.splitString, tdu.radians()/tdu.degrees(), tdu.clamp(x,lo,hi), tdu.remap(). Useful helpers for Python scripting.",
       ["python", "tdu", "util", "helper"], aliases=["tdu", "tdu module"]),
    py("scriptDAT_Class",
       "scriptDAT_Class is the Python class for a Script DAT. Members: .text (script source), .run() (execute), .storage, .module (the executed module). Set Execute parameter for when it runs (On Start, On Frame Start, etc.).",
       ["python", "scriptdat", "class", "dat"], aliases=["scriptdat", "script dat class"]),
    py("moviefileinTOP_Class",
       "moviefileinTOP_Class is the Python class for a Movie File In TOP. Members: .par.file, .par.play, .par.speed, .width, .height (cooked resolution), .numFrames, .cueFrame. Access via op('moviein1'). Read .width/.height to get actual loaded video pixel size.",
       ["python", "moviefilein", "class", "top"], aliases=["moviefilein", "moviefilein class"]),
    py("Keyboard / Mouse panels (panel members)",
       "UI panel components expose a `panel` member: op('button1').panel.state (0/1), .u/.v (cursor in panel), .inside, .focus. Use these in Panel Execute DATs and Python to build responsive UI.",
       ["python", "panel", "ui", "state"], aliases=["panel member", "panel state"]),
    py("extension classes",
       "Custom COMP behavior is added via Extensions: a Text DAT with a Python class is attached in the COMP's 'Extension' parameter. Access via op('comp').MyExt or op('comp').extensions. Extensions hold persistent methods/state for reusable components.",
       ["python", "extension", "component", "class"], aliases=["extension", "extension class"]),
]

# ===========================================================================
# GLSL
# ===========================================================================
RECORDS += [
    glsl("GLSL fragment template",
         "GLSL TOP fragment shader template (do NOT redeclare sTD2DInputs — TouchDesigner pre-declares sTD2DInputs[] and uTD2DInfos[]): out vec4 fragColor; void main() { vec2 uv = vUV.st; vec4 c = texture(sTD2DInputs[0], uv); fragColor = TDOutputSwizzle(vec4(c.rgb * 1.2, c.a)); }. Attach the Text DAT via pixeldat and wire a TOP into input 0.",
         ["glsl", "shader", "fragment", "template"], aliases=["glsl fragment", "fragment template"]),
    glsl("GLSL vertex shader",
         "GLSL TOP vertex shader: use 'in vec3 P;' and 'out vec2 vUV;' to pass UVs to the fragment shader. The default pipeline provides P (position) and UV attributes. Modify gl_Position for vertex displacement. Declare 'uniform float uTime;' and set it from the GLSL TOP's Vectors parameter page (vec0name/vec0valuex).",
         ["glsl", "vertex", "shader", "displace"], aliases=["glsl vertex", "vertex shader"]),
    glsl("GLSL multiple inputs",
         "A GLSL TOP can read up to 3 direct input TOPs: sTD2DInputs[0..2] (do not redeclare sTD2DInputs). Sample each with texture(sTD2DInputs[i], uv). uTD2DInfos[i] holds per-input {res, depth}. Use GLSL Multi TOP for more than 3 inputs.",
         ["glsl", "inputs", "multi", "sampler"], aliases=["glsl inputs", "multiple inputs"]),
    glsl("GLSL custom uniforms",
         "Runtime custom uniforms in a GLSL TOP are declared in the shader (uniform float uAmount;) and bound via the GLSL TOP's 'Vectors' parameter page (vec0name='uAmount', vec0valuex=value or CHOP export). Do NOT use the Constants page (compile-time only) and there is no 'Custom' page.",
         ["glsl", "uniform", "custom", "parameter"], aliases=["glsl uniform", "custom uniform"]),
    glsl("GLSL PBR / lighting",
         "For lit custom shaders use the PBR/Phong MAT's 'Lighting' via GLSL MAT, or compute lighting manually in a GLSL TOP. Phong-style: diffuse = max(dot(N, L), 0.0). A GLSL MAT lets a Geometry COMP use a fully custom shader with scene lighting and shadows.",
         ["glsl", "pbr", "phong", "lighting", "mat"], aliases=["glsl lighting", "glsl pbr"]),
    glsl("GLSL MAT",
         "GLSL MAT is a material that uses a custom vertex+fragment shader for rendering geometry (like a GLSL TOP but in the 3D pipeline). Wire into a Geometry COMP's Material parameter. Provides world/view/projection matrices and attribute varyings.",
         ["glsl", "mat", "material", "shader"], aliases=["glsl mat", "glsl material"]),
]

# ===========================================================================
# TUTORIALS / RECIPES
# ===========================================================================
RECORDS += [
    tut("CHOP Export to Parameters",
        "Export CHOP channels onto operator parameters so data drives visuals. Right-click a CHOP channel and choose Export, or in Python: op('chan1').exportOPar('null1', 'tx'). Exported parameters show a blue 'x' overlay. Clear with op('null1').unExport('tx'). Great for audio-reactive motion.",
        ["export", "chop", "parameter", "drive"], aliases=["export chop", "exportopar"]),
    tut("Connecting operators in Python",
        "Wire operators in Python: set op('null1').inputs[0] = op('noise1'), or use op('null1').inputConnectors[0].connect(op('noise1')). For outputs, op('null1').outputs[0].connect(op('out1')). Check valid connections with .validConnectors. Duplicate with .copy() before wiring to avoid breaking existing graphs.",
        ["wire", "connect", "python", "graph"], aliases=["wire", "connect operators", "inputconnectors"]),
    tut("Audio-reactive recipe",
        "Audio-reactive setup: Audio Device In CHOP -> Math CHOP (normalize) -> Filter CHOP. Export the filtered channel onto a TOP or COMP parameter with exportOPar, e.g. op('audi1').exportOPar('circle1', 'radius'). Use a Level TOP driven by the beat for a pulse effect.",
        ["audio", "reactive", "recipe", "beat"], aliases=["audio reactive", "audio recipe"]),
    tut("Feedback trails recipe",
        "Feedback trails: Noise TOP -> Composite TOP input 0; Feedback TOP (with input 0 = Noise TOP) -> Level TOP (opacity/brightness1 decay) -> Composite TOP input 1. Set Feedback TOP's 'top' parameter to the Composite TOP (Feedback TOP has only 1 input). Output Composite TOP -> Threshold/Null TOP.",
        ["feedback", "recipe", "trails", "loop"], aliases=["feedback recipe", "trails"]),
    tut("Render pipeline recipe",
        "Basic 3D render: Geometry COMP (with Material = Phong MAT, Geometry = a SOP) + Camera COMP + Light COMP -> Render TOP. Add a Null TOP after Render TOP as the stable output. Set the Render TOP's Camera and Light parameters to the COMP paths.",
        ["render", "pipeline", "recipe", "3d"], aliases=["render recipe", "render pipeline"]),
    tut("Instancing recipe",
        "GPU instancing: create a single SOP (e.g. Box SOP) in a Geo COMP, set the Geo's 'Instance' parameter to a CHOP or DAT providing per-instance transforms (tx,ty,tz,rx,ry,rz,sx,sy,sz). Thousands of copies render in one draw call. Drive the instance data from a CHOP to Table DAT or a SOP to CHOP.",
        ["instancing", "recipe", "gpu", "copies"], aliases=["instancing", "instance recipe"], min_version="2020.20000"),
    tut("OSC receive recipe",
        "Receive OSC: OSC In CHOP (set Port, e.g. 8000) -> channels appear per OSC address. Or OSC In DAT for raw messages. Map channels onto parameters via Export. Use a phone app (TouchOSC) sending to the machine's IP and that port.",
        ["osc", "receive", "recipe", "network"], aliases=["osc receive", "osc recipe"]),
    tut("Web API request recipe",
        "Call a REST API: Web Client DAT. Set op('web1').par.url and call op('web1').fetch(url, method='GET'). Handle the result in the onResponse callback, parse JSON with the stdlib json module, and write to a Table DAT. Use for live data feeds.",
        ["web", "api", "rest", "recipe", "json"], aliases=["web api", "rest recipe", "webclient recipe"]),
    tut("Particle render recipe (POPs)",
        "POPs particle system (2023.10000+): Point Generator POP -> Force Radial POP / Field POP / Noise POP -> Particle POP -> Geometry COMP (material = Point Sprite MAT). Add Camera COMP + Light COMP and reference them on Render TOP ('camera', 'lights', 'geometry' path parameters).",
        ["particle", "recipe", "pop", "render"], aliases=["particle recipe", "pop recipe"], min_version="2023.10000"),
    tut("Particle render recipe (GPU TOP)",
        "Particles without POPs: use Particle SOP -> Geometry COMP (material = Point Sprite MAT) -> Render TOP, or implement GPU particles using GLSL TOP feedback buffers. Built-in 'Particle GPU TOP', 'Point Sprite TOP', and 'Billboard TOP' operators do not exist in TouchDesigner.",
        ["particle", "gpu", "recipe", "sop"], aliases=["gpu particle recipe"], min_version="2021.10000"),
    tut("Projection mapping basics",
        "Projection mapping: render content with a Render TOP using a Camera COMP placed at the projector; feed the Render TOP into a Projector COMP or directly to a Video Device Out TOP. Calibrate the camera's FO/position to the physical projector. Use Null TOPs as stable outputs.",
        ["projection", "mapping", "recipe", "projector"], aliases=["projection mapping", "projection recipe"]),
    tut("Data-driven UI recipe",
        "Build a data-driven UI: load a CSV with File In DAT / parse JSON from Web Client DAT into a Table DAT; use it to populate Button/Slider COMPs in a Container COMP. Read cell values with op('table1')[r,c].value in callbacks.",
        ["data", "ui", "recipe", "table"], aliases=["data driven ui", "ui recipe"]),
    tut("Undo-safe mutation pattern",
        "Wrap any Python mutation in an undo block so one Ctrl+Z reverts the whole batch: 'from td import *' not needed; use 'with ui.undo: op(\"x\").par.value0 = 1; op(\"y\").par.tx = 2'. This matches the safe-by-default bridge design and lets agents recover from mistakes.",
        ["undo", "safe", "mutation", "pattern"], aliases=["undo pattern", "undo safe"]),
    tut("Version-aware docs note",
        "TouchDesigner features are build-gated: POPs require >= 2023.10000; PBR MAT / Environment Light / Bindings >= 2022.20000; Web Render TOP >= 2021.10000. Always check min_version when applying a recipe to an older project to avoid referencing operators that don't exist there.",
        ["version", "build", "compat", "note"], aliases=["version note", "build compat"]),
    tut("Timeline control",
        "The TouchDesigner timeline lives on root.time: root.time.play = True/False toggles playback, root.time.rate sets fps, root.time.frame is the current frame (project.cookRate sets global cook fps). Use Timer CHOP for show-control sequences; project.cook and Run TOP do not exist.",
        ["timeline", "frame", "fps", "play"], aliases=["timeline", "timeline control"]),
    tut("Custom parameter creation",
        "Add custom parameters to any operator via the parameter dialog (click the + on the 'Custom' page) or in Python via the Edit Parameter Dialog. Custom params appear on .par like built-ins and can be exported/bound. Use them to expose component controls cleanly.",
        ["custom", "parameter", "recipe", "ui"], aliases=["custom parameter", "custom par recipe"], min_version="2022.20000"),
    tut("CHOP to TOP visualization",
        "Visualize data: CHOP to TOP converts channels into an image (set its 'chop' parameter; 0 direct inputs). Point it at Audio Spectrum CHOP for a live spectrum display, or Trail CHOP for an oscilloscope, then display via a Container COMP or Window COMP.",
        ["chop to top", "visualize", "recipe", "spectrum"], aliases=["chop to top recipe", "visualize data"]),
    tut("Multi-instance / remote control",
        "Control a remote TouchDesigner: run a Touch Out TOP/CHOP to stream data, and a Touch In TOP/CHOP on the receiver. For command control, use a Web Server DAT or OSC In CHOP receiving from another instance. Single base URL + port routing handles multiple instances (see bridge design).",
        ["remote", "multi", "instance", "network"], aliases=["remote control", "multi instance"]),
    tut("Perform Mode / Windowing",
        "For shows: point a Window COMP at your root UI Container COMP, set it as the Perform target in Project Settings (or window.par.perform), and enter Perform Mode (F1; Esc exits). Use additional Window COMPs for secondary displays and Video Device Out TOP for broadcast outputs.",
        ["perform", "window", "show", "output"], aliases=["perform mode", "perform recipe"]),
]


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Build chunks.jsonl from curated + corpus + wiki sources.")
    ap.add_argument("--wiki-root", help="local wiki mirror root (overrides TD_MCP_WIKI_ROOT / auto-detect)")
    ap.add_argument("--no-wiki", action="store_true", help="skip local wiki ingestion even if a root exists")
    ap.add_argument("--wiki-limit", type=int, help="cap wiki pages (debugging)")
    args = ap.parse_args(argv)

    # Merge the merged MIT operator/Python corpus into the curated seeds so the
    # retriever benefits from 900+ operators + classes with version stamps.
    try:
        from td_mcp.kb.corpus import corpus_chunks
        RECORDS.extend(corpus_chunks())
    except Exception:  # noqa: BLE001
        pass

    # Structured local-wiki ingestion (full official docs, section-level with
    # citations). Runs whenever a mirror is found: TD_MCP_WIKI_ROOT, the TD
    # install's OfflineHelp tree, or a sibling "TD HELP" dump. The wiki chunks
    # are part of the deterministic build so the integrity receipt stays valid.
    if not args.no_wiki:
        try:
            from td_mcp.kb import wiki_ingest
            wiki_chunks = wiki_ingest.ingest(args.wiki_root, limit=args.wiki_limit, verbose=True)
            RECORDS.extend(wiki_chunks)
        except Exception as exc:  # noqa: BLE001
            print(f"  wiki ingest skipped: {exc}")

    # Version reconciliation: curated seeds are the authority on build gates
    # (PBR MAT >= 2022.20000, POPs >= 2023.10000, ...). Propagate their
    # min_version onto imported corpus/wiki chunks of the same title that
    # still say "all", so version-filtered queries can't leak gated operators
    # through an unstamped twin chunk.
    gates = {}
    for r in RECORDS:
        mv = r.get("min_version")
        if mv and mv != "all":
            key = re.sub(r"[^a-z0-9]+", "_", (r.get("title") or "").lower()).strip("_")
            prev = gates.get(key)
            if not prev or prev == mv:
                gates[key] = mv
    for r in RECORDS:
        if (r.get("min_version") or "all") == "all":
            key = re.sub(r"[^a-z0-9]+", "_", (r.get("title") or "").lower()).strip("_")
            mv = gates.get(key)
            if mv:
                r["min_version"] = mv

    # assign stable ids (records may already carry an explicit 'id')
    seen = {}
    out = []
    for r in RECORDS:
        if r.get("id"):
            cid = base = r["id"]
        else:
            base = re.sub(r"[^a-z0-9]+", "_", r["title"].lower()).strip("_")
            cid = base
        i = 1
        while cid in seen:
            i += 1
            cid = f"{base}_{i}"
        seen[cid] = True
        rec = dict(r)
        rec["id"] = cid
        out.append(rec)

    with open(OUT, "w", encoding="utf-8") as fh:
        for rec in out:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    _write_receipt(OUT)

    from collections import Counter
    fam = Counter((r["family"] or r["category"]) for r in out)
    print(f"Wrote {len(out)} chunks -> {OUT}")
    for k, v in sorted(fam.items(), key=lambda x: -x[1]):
        print(f"  {k:10s} {v}")


if __name__ == "__main__":
    main()
