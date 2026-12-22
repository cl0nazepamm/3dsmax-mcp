"""render_setup: the one command for lights, sun, environment, camera, render settings and renders."""

from __future__ import annotations

from typing import Any

from ...server import mcp
from . import _render_setup as engine


@mcp.tool()
def render_setup(
    renderer: str = "",
    quality: str = "",
    settings: dict[str, Any] | None = None,
    lights: list[dict[str, Any]] | None = None,
    sun: dict[str, Any] | None = None,
    environment: dict[str, Any] | None = None,
    camera: dict[str, Any] | None = None,
    render: dict[str, Any] | bool | None = None,
    distance_unit: str = "scene",
    job: str = "",
) -> dict:
    """Light, frame and render the scene: the same call on every renderer.

    The script names what it wants in neutral terms; the active renderer's preset turns
    that into its own classes and parameters (Octane, Arnold, FStorm, V-Ray, Corona, ART). Any other
    renderer, Scanline included, gets the generic preset: 3ds Max photometric lights and the
    Physical camera, without sun, hdri or settings.
    Never write renderer-specific light classes by hand. Every argument is optional and
    only what is given changes, in one undo step, verified by readback (the reply's `undo`
    says when a camera's exposure control took a second step):

      render_setup()                              what this renderer offers and what the
                                                  scene has: kinds with their fields and
                                                  units, notes, lights, cameras, settings
      renderer="octane"                           make it the production renderer (a preset
                                                  id or a renderer name; not undoable, and
                                                  the renderer it replaces loses its
                                                  settings). A call that fails keeps the
                                                  renderer the scene had.
      quality="draft"|"preview"|"final"           the preset's sampling level
      settings={"samples": 600, "denoise": True}  neutral names, or the renderer's own
                                                  parameter names for anything else.
                                                  "device": "gpu"|"cpu" on Arnold.
                                                  "tone_mapping": "aces"|"none" puts 3ds Max's
                                                  ACES view on the pictures it saves
      lights=[{"name": "Lamp", "kind": "sphere", "radius": 4, "position": [0, 0, 150],
               "intensity": 800, "unit": "lm", "kelvin": 2700}]
          kind: rectangle (width, height), disk (radius), sphere (radius), cylinder (radius,
          length), point. position, and aim_at or direction for the flat and tube shapes.
          Color is kelvin or rgb ([r, g, b] linear, or "#rrggbb"). Optional preset="led_bulb"|
          "incandescent"|"halogen"|"studio_key"|"cinema_hmi"|"candle"|"monitor"|... sets real
          lumens/nits and Kelvin. Also enabled, cast_shadows, visible, double_sided where supported.
          kind "emitter" makes existing geometry glow: {"kind": "emitter", "name": "Bulbs", "objects":
          ["Globe_*"], "intensity": 800, "unit": "lm", "kelvin": 2700} gives those objects the
          renderer's emissive material. nits is their luminance; lm is what each object emits (its
          luminance over its own surface area). Calling it again replaces the material. "path": a picture
          makes a screen or a lit sign of it, its white at that luminance (Arnold, ART, photometric).
      sun={"elevation": 40, "azimuth": 220}       degrees above the horizon, and clockwise
                                                  from +Y (north) toward +X (180, south,
                                                  when omitted); or direction. One of the
                                                  two given alone keeps the other.
                                                  intensity is a multiplier (1 = physical sun).
      environment={"path": "C:/hdri/sky.exr", "intensity": 1, "rotation": 90}
                                                  an EXR or HDR lighting the scene;
                                                  replace=True to replace another one
      environment={"kind": "none"}                a black environment: nothing but the lights
                                                  lights the scene (an interior, a studio)
      camera={"name": "Cam", "position": [300, -400, 150], "aim_at": [0, 0, 100], "fov": 55,
              "ev": 14.7, "white_balance": 5600}
          roll: degrees, positive clockwise; a camera aimed elsewhere keeps the roll it has.
          ev (EV100): number, "auto", or named preset ("sunny", "overcast", "studio", "office",
          "interior", "dusk"); or give iso, f_number and shutter (s) / shutter_speed (1/s), plus
          optional exposure_comp (stops). All renderers share the same EV100 sensor calibration
          (pixel = L / (1.2 * 2^EV100)). Creating a camera without ev auto-exposes for the sun
          and lights of the call and of the scene, so frames do not blow out. Where the EV100
          needs the scene's exposure control or the renderer's tone mapping to follow, they are
          set with it (undoable), and the camera's notes name what was replaced.
      render={"camera": "Cam", "size": [1280, 720]}
                                                  renders through that camera (with its EV100,
                                                  white balance and framing; active viewport when
                                                  omitted) to a JPG and auto-shows the image in
                                                  run_python. output= sets the file. "time_limit": 60
                                                  stops it after 60 seconds and keeps the picture so
                                                  far (status "stopped"); in a script, the script's
                                                  timeout_s stops it too. Use this for
                                                  camera exposure checks, final stills, or FStorm/ART;
                                                  for interactive perspective look-dev on Octane,
                                                  Arnold, V-Ray or Corona, use agent_viewport(action="render").

    A name that already exists is updated, with only the fields given: run the same script
    again to adjust, e.g. lights=[{"name": "Lamp", "intensity": 400}] (an existing light keeps its kind).
    Lights without a name are always created. Delete with mx.delete.
    A sun, camera or environment without a name goes by its kind (Sun, Camera). Where
    another renderer's object holds that name, it is left alone and this renderer's own
    is Sun_<preset> (Sun_octane); the reply's name and notes say so.

    intensity: give unit (lm, cd, nits, W, or renderer for the renderer's own number); it
    defaults to 1500 lm on all area/point lights (converted through the emitter's shape and
    measured per-renderer calibration). For one script with explicit per-renderer overrides:
    intensity={"fstorm": 30, "lm": 800} uses the first entry the active renderer takes; a
    renderer's own id is its own number, never converted.
    native={"parameter": value} writes any other parameter of the object by its own name.
    Distances are scene units unless distance_unit is mm, cm, m, in or ft.

    A render that outlives its wait returns {"status": "running", "job": ...}: call
    render_setup(job=...) to wait again and never start it twice. Render only when the
    user asked for one. Presets are JSON files, and one dropped into
    %LOCALAPPDATA%/3dsmax-mcp/renderers adds or replaces a renderer without code.
    """
    asked = any(value is not None for value in (settings, lights, sun, environment, camera))
    if job:
        return {"render": _show(engine.render(None, job))}
    if not (renderer or quality or asked or render):
        return engine.describe()
    out: dict[str, Any] = {}
    if renderer or quality or asked:
        out = engine.apply(renderer=renderer, quality=quality, settings=settings, lights=lights, sun=sun,
                           environment=environment, camera=camera, distance_unit=distance_unit)
    if render:
        out["render"] = _show(engine.render(render))
    return out


def _show(result: dict[str, Any]) -> dict[str, Any]:
    """Attach a finished render to the run_python reply, so the image arrives with the result."""
    from ...mx import _runtime

    stopped = result.get("status") == "stopped"
    if stopped:
        _runtime.warn(result["warning"])  # now: the script may have no time left to report it
    if result.get("file") and (stopped or "warning" not in result) and result.get("status") != "running":
        if _runtime.show(result["file"]):
            result["shown"] = True
    return result
