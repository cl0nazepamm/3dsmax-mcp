"""MaterialX surfaces in USD files -> OpenPBR_Material, for sdk.smart_import.

3ds Max's USD importer converts UsdPreviewSurface and the MaterialX documents a USD file
references, not MaterialX networks authored in the USD itself (KitBash3D kits, Houdini and
other exports), so those meshes arrive without materials. register() adds a shader reader for
ND_standard_surface_surfaceshader and ND_open_pbr_surface_surfaceshader that builds an
OpenPBR_Material. It runs only under the mxOpenPBR import job context, which import_file()
sets: other USD imports are untouched, UsdPreviewSurface keeps the importer's own reader, and a
surface from a referenced .mtlx document stays the MaterialXMat that reader makes.

standard_surface follows MaterialX's standard_surface_to_open_pbr_surface translation graph,
except transmission_dispersion: Standard Surface gives it as an Abbe number, so it becomes
transmission_dispersion_abbe_number at full dispersion_scale. Colour images load as sRGB and
data images raw, as smart_import loads them; normal maps go through a Normal_Bump in bump_map.
Under material_class 'MaterialX' images are MaterialX tiledimage OSL nodes and normals a
normalmap OSL node in geometry_normal_map.
Lengths in stage units (transmission depth, subsurface radius) become scene units. REPORT
lists, per material, what had no translation.

_mx embeds this file (CMake writes it into mx_usd_materials.inc): keep it ASCII and Python 3.9.
"""
import os
import traceback

from pymxs import runtime as rt

CONTEXT = "mxOpenPBR"
SHADER_IDS = ("ND_standard_surface_surfaceshader", "ND_open_pbr_surface_surfaceshader")
REPORT = {}
UNAVAILABLE = None

_reader = None
_bitmaps = {}
_osl = None  # the MaterialX OSL folder while an import builds MaterialX nodes
_UNIT_M = {"inches": 0.0254, "feet": 0.3048, "miles": 1609.344, "millimeters": 0.001,
           "centimeters": 0.01, "meters": 1.0, "kilometers": 1000.0}

# The lobe weight each input belongs to: a map under a constant zero weight changes nothing
# and is not loaded.
_STANDARD_LOBES = {
    "subsurface_color": "subsurface", "subsurface_radius": "subsurface", "sheen_color": "sheen",
    "sheen_roughness": "sheen", "coat_color": "coat", "coat_roughness": "coat", "coat_normal": "coat",
    "coat_IOR": "coat", "emission_color": "emission", "transmission_color": "transmission",
    "transmission_scatter": "transmission",
}
_OPENPBR_LOBES = {
    "subsurface_color": "subsurface_weight", "subsurface_radius_scale": "subsurface_weight",
    "fuzz_color": "fuzz_weight", "fuzz_roughness": "fuzz_weight", "coat_color": "coat_weight",
    "coat_roughness": "coat_weight", "geometry_coat_normal": "coat_weight", "coat_ior": "coat_weight",
    "emission_color": "emission_luminance", "transmission_color": "transmission_weight",
    "transmission_scatter": "transmission_weight", "thin_film_thickness": "thin_film_weight",
}
# standard_surface inputs that carry straight over (value and map).
_STANDARD_DIRECT = {
    "base": "base_weight", "diffuse_roughness": "base_diffuse_roughness", "metalness": "base_metalness",
    "specular_roughness": "specular_roughness", "specular_IOR": "specular_ior",
    "specular_anisotropy": "specular_roughness_anisotropy",
    "transmission": "transmission_weight", "transmission_color": "transmission_color",
    "transmission_scatter": "transmission_scatter",
    "transmission_scatter_anisotropy": "transmission_scatter_anisotropy",
    "subsurface": "subsurface_weight", "subsurface_color": "subsurface_color",
    "subsurface_radius": "subsurface_radius_scale", "subsurface_anisotropy": "subsurface_scatter_anisotropy",
    "sheen": "fuzz_weight", "sheen_color": "fuzz_color",
    "coat_color": "coat_color", "coat_roughness": "coat_roughness", "coat_anisotropy": "coat_roughness_anisotropy",
    "coat_IOR": "coat_ior", "coat_affect_color": "coat_darkening",
    "thin_film_IOR": "thin_film_ior", "emission_color": "emission_color",
}
# standard_surface inputs with no OpenPBR counterpart, and the value that means "off".
_STANDARD_DROPPED = {"coat_affect_roughness": 0.0, "transmission_extra_roughness": 0.0,
                     "specular_rotation": 0.0, "coat_rotation": 0.0}
_LENGTHS = ("transmission_depth", "subsurface_radius")  # OpenPBR names, in stage units


class _Surface(object):
    """What drives each input of a surface shader; images load on first use."""

    def __init__(self, shader, name, lobes):
        self.name = name
        self.notes = []
        self.sources = {}
        self._lobes = lobes
        self._loaded = {}
        for inp in shader.GetInputs():
            attrs = inp.GetValueProducingAttributes()
            if not attrs:
                continue
            attr = attrs[0]
            if attr.GetName().startswith("outputs:") and attr.GetPrim().GetTypeName() == "Shader":
                from pxr import UsdShade
                self.sources[inp.GetBaseName()] = ("shader", UsdShade.Shader(attr.GetPrim()))
            else:
                value = attr.Get()
                if value is not None:
                    self.sources[inp.GetBaseName()] = ("value", value)

    def value(self, name, default=None):
        kind, src = self.sources.get(name, (None, None))
        return src if kind == "value" else default

    def mapped(self, name):
        return self.sources.get(name, (None,))[0] == "shader"

    def texmap(self, name, force_raw=False):
        """The input's map, loaded once; None when it has none or its lobe is off."""
        if not self.mapped(name):
            return None
        lobe = self._lobes.get(name)
        if lobe and not self.mapped(lobe) and self.value(lobe, 1.0) == 0:
            return None
        key = (name, bool(force_raw))
        if key not in self._loaded:
            self._loaded[key] = _node_texmap(self.sources[name][1], self, name, force_raw=force_raw)
        return self._loaded[key]


def _node_texmap(shader, surface, name, force_raw=False):
    sid = shader.GetIdAttr().Get() or ""
    if sid.startswith("ND_normalmap"):
        inp = shader.GetInput("in")
        attrs = inp.GetValueProducingAttributes() if inp else []
        if not attrs or not attrs[0].GetName().startswith("outputs:"):
            surface.notes.append(name + ": normal map without an image")
            return None
        from pxr import UsdShade
        image = _image(UsdShade.Shader(attrs[0].GetPrim()), surface, name, force_raw=True, force_kind="vector3")
        if image is None:
            return None
        scale = shader.GetInput("scale")
        scale = float(scale.Get()) if scale and scale.Get() is not None else 1.0  # an absent input is falsy
        if _osl:  # MaterialX's own node: a world-space normal, for geometry_normal_map
            node = _osl_node("normalmap_float.osl", surface.name + "_" + name)
            node.In_map = image
            node.scale = scale
            return node
        node = rt.Normal_Bump(name=surface.name + "_" + name)
        node.normal_map = image
        if scale != 1.0:
            node.mult_spin = scale
        return node
    return _image(shader, surface, name, force_raw=force_raw)


def _image(shader, surface, name, force_raw=False, force_kind=None):
    sid = shader.GetIdAttr().Get() or ""
    if not (sid.startswith("ND_image_") or sid.startswith("ND_tiledimage_")):
        surface.notes.append("%s: driven by %s, which is not translated" % (name, sid or "an unknown node"))
        return None
    inp = shader.GetInput("file")
    path = _resolve(inp) if inp else None
    if not path:
        surface.notes.append("%s: image not found: (no file)" % name)
        return None
    if "<UDIM>" in path or "<udim>" in path:
        surface.notes.append("%s: UDIM image pattern not translated: %s" % (name, path))
        return None
    if "[" in path and path.endswith("]"):
        surface.notes.append("%s: texture packed inside a USDZ archive cannot be loaded directly: %s" % (name, path))
        return None
    if not os.path.isfile(path):
        surface.notes.append("%s: image not found: %s" % (name, path))
        return None
    texcoord = shader.GetInput("texcoord")
    if texcoord and texcoord.HasConnectedSource():
        surface.notes.append(name + ": texcoord not translated (map channel 1)")
    space = (inp.GetAttr().GetColorSpace() or "").lower()
    kind = force_kind or sid.rsplit("_", 1)[-1]  # float, color3, vector3, ...
    ext = os.path.splitext(path)[1].lower()
    linear_file = not space and ext in (".exr", ".hdr")
    raw = (force_raw or kind not in ("color3", "color4") or linear_file
           or space in ("raw", "data", "lin_rec709", "linear", "lin_srgb"))
    tiling, offset = (1.0, 1.0), (0.0, 0.0)
    if sid.startswith("ND_tiledimage_"):
        for which, attr in (("tiling", "uvtiling"), ("offset", "uvoffset")):
            value = shader.GetInput(attr)
            if value and value.Get() is not None:
                pair = (float(value.Get()[0]), float(value.Get()[1]))
                tiling, offset = (pair, offset) if which == "tiling" else (tiling, pair)
    return _texture(path, raw, kind, tiling, offset)


def _resolve(file_input):
    from pxr import Sdf
    attr = file_input.GetAttr()
    value = attr.Get()
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if value.resolvedPath:
        return value.resolvedPath
    for spec in attr.GetPropertyStack():
        if spec.default is not None:
            return Sdf.ComputeAssetPathRelativeToLayer(spec.layer, value.path)
    return value.path


def _ocio():
    try:
        return str(rt.ColorPipelineMgr.Mode).lower() not in ("unmanaged", "gamma")
    except Exception:
        return False


def _osl_node(shader, name):
    node = rt.OSLMap(name=name)
    node.OSLPath = os.path.join(_osl, shader)
    node.OSLAutoUpdate = True
    return node


def _texture(path, raw, kind, tiling, offset):
    """The image node for path, shared within one import: a MaterialX tiledimage OSL node under
    material_class 'MaterialX', else a Bitmaptexture; colour as sRGB, data raw."""
    key = (os.path.normcase(os.path.abspath(path)), raw, kind if _osl else None, tiling, offset)
    if key in _bitmaps:
        return _bitmaps[key]
    name = os.path.splitext(os.path.basename(path))[0]
    if _osl:
        shader = {"float": "tiledimage_float.osl", "vector3": "tiledimage_vector3.osl"}.get(kind, "tiledimage_color3.osl")
        tex = _osl_node(shader, name)
        tex.file = path
        # file_colorspace goes to OSL's texture(): "sRGB" decodes, "Raw" reads data. MaterialX's
        # own names (srgb_texture) read raw in 3ds Max 2027.
        tex.file_colorspace = "Raw" if raw else "sRGB"
        if kind == "vector3":
            tex.default1 = rt.Point3(0.5, 0.5, 1.0)
        tex.uvtiling = rt.Point2(*tiling)
        tex.uvoffset = rt.Point2(*offset)
    else:
        tex = rt.Bitmaptexture(name=name, bitmap=_open(path, raw))
        tex.coords.U_Tiling, tex.coords.V_Tiling = tiling
        tex.coords.U_Offset, tex.coords.V_Offset = offset
    _bitmaps[key] = tex
    return tex


def _open(path, raw):
    """path as a 3ds Max bitmap, colour as sRGB or data raw."""
    if raw and _ocio():
        bmp = None
        data = str(rt.ColorPipelineMgr.DataColorSpace or "")
        for space in [s for s in (data, "Raw", "Utility - Raw", "raw") if s]:
            try:
                candidate = rt.openBitmap(path, colorSpace=space)
                if candidate is not None and str(candidate.colorSpaceStatus).lower() == "normal":
                    bmp = candidate
                    break
            except Exception:
                pass
        if bmp is None:
            raise RuntimeError("this OCIO configuration has no raw colour space to read " + path)
    elif raw:
        bmp = rt.openBitmap(path, gamma=1.0)
    else:
        bmp = rt.openBitmap(path)
    if bmp is None:
        raise RuntimeError("3ds Max could not read " + path)
    return bmp


def _rgb(v):
    return (float(v[0]), float(v[1]), float(v[2]))


def _color(v):
    r, g, b = _rgb(v)
    return rt.Color(r * 255.0, g * 255.0, b * 255.0)


def _is_color(v):
    return not isinstance(v, (str, bytes)) and hasattr(v, "__len__") and len(v) >= 3


def _put(mtl, surface, param, value=None, texmap=None):
    try:
        if texmap is not None:
            rt.setProperty(mtl, param + "_map", texmap)
        elif value is not None:
            rt.setProperty(mtl, param, _color(value) if _is_color(value) else value)
    except Exception as e:
        surface.notes.append("%s: not set (%s)" % (param, e))


def _carry(mtl, surface, src, param):
    """Copy one input to one OpenPBR parameter: its map, else its value."""
    tex = surface.texmap(src)
    if tex is not None:
        _put(mtl, surface, param, texmap=tex)
    elif not surface.mapped(src):
        _put(mtl, surface, param, value=surface.value(src))


def _scene_length(value, stage):
    from pxr import UsdGeom
    unit = _UNIT_M[str(rt.units.SystemType).lstrip("#").lower()] * float(rt.units.SystemScale)
    return float(value) * UsdGeom.GetStageMetersPerUnit(stage) / unit


def _standard_surface(mtl, s, stage):
    for src, param in _STANDARD_DIRECT.items():
        _carry(mtl, s, src, param)

    # Coat over a metal in Standard Surface is commonly used to tint the conductor; OpenPBR folds
    # that tint into base_color and zeroes coat_weight. On a dielectric OpenPBR's coat_color
    # already tints the substrate, so base_color is left untinted to avoid double darkening.
    metal = s.value("metalness", 0.0)
    coat, coat_color = s.value("coat", 0.0), s.value("coat_color", (1.0, 1.0, 1.0))
    metal_coat = not s.mapped("coat") and not s.mapped("metalness") and coat * metal > 0
    tint = [1.0 + coat * (c - 1.0) for c in _rgb(coat_color)] if metal_coat else [1.0, 1.0, 1.0]
    if ((s.mapped("coat") and _rgb(coat_color) != (1.0, 1.0, 1.0)) or s.mapped("coat_color")) and (
        s.mapped("metalness") or metal > 0
    ) and s.value("coat", 1.0) != 0:
        s.notes.append("coat colour map does not tint metallic base_color")
    base = s.texmap("base_color")
    if base is not None:
        if tint != [1.0, 1.0, 1.0]:
            node = rt.RGB_Multiply(name=s.name + "_coat_tint")
            node.map1 = base
            node.color2 = _color(tint)
            base = node
        _put(mtl, s, "base_color", texmap=base)
    elif not s.mapped("base_color"):
        color = s.value("base_color")
        if color is not None:
            _put(mtl, s, "base_color", value=[c * t for c, t in zip(_rgb(color), tint)])

    # specular_weight scales metals in OpenPBR, not in Standard Surface: 1 on a metal.
    if not s.mapped("metalness") and metal > 0:
        _put(mtl, s, "specular_weight", value=1.0)
    else:
        if s.mapped("metalness") and (s.mapped("specular") or s.value("specular", 1.0) != 1.0):
            s.notes.append("specular weight also dims the metallic parts in OpenPBR")
        _carry(mtl, s, "specular", "specular_weight")
    # On a metal, a black specular_color reads as white (MaterialX's translation); on a dielectric
    # black specular_color means no specular reflection, so keep it as authored.
    spec = s.value("specular_color")
    if not s.mapped("specular_color") and spec is not None and sum(_rgb(spec)) == 0 and (s.mapped("metalness") or metal > 0):
        _put(mtl, s, "specular_color", value=(1.0, 1.0, 1.0))
    else:
        _carry(mtl, s, "specular_color", "specular_color")

    # A coat over a metal is the metal's tint, folded into base_color above.
    if metal_coat:
        _put(mtl, s, "coat_weight", value=0.0)
    else:
        _carry(mtl, s, "coat", "coat_weight")

    rough = s.texmap("sheen_roughness")
    if rough is not None:
        s.notes.append("sheen_roughness map wired as is (fuzz_roughness is sheen_roughness^0.4)")
        _put(mtl, s, "fuzz_roughness", texmap=rough)
    elif s.value("sheen_roughness") is not None:
        _put(mtl, s, "fuzz_roughness", value=float(s.value("sheen_roughness")) ** 0.4)

    thickness = s.value("thin_film_thickness", 0.0)  # nanometres -> micrometres
    if s.mapped("thin_film_thickness"):
        s.notes.append("thin_film_thickness map not translated (nanometres to micrometres)")
    elif thickness > 0:
        _put(mtl, s, "thin_film_weight", value=1.0)
        _put(mtl, s, "thin_film_thickness", value=thickness * 0.001)

    emission = s.texmap("emission")
    emit_color = s.value("emission_color", (1.0, 1.0, 1.0))
    emit_black = not s.mapped("emission_color") and sum(_rgb(emit_color)) == 0
    if not emit_black and (emission is not None or s.value("emission", 0.0) > 0):
        _put(mtl, s, "emission_weight", value=1.0)  # 3ds Max's OpenPBR gates emission with it
        _carry(mtl, s, "emission", "emission_luminance")
        s.notes.append("emission becomes emission_luminance in nits as MaterialX translates it; check its strength")

    dispersion = s.value("transmission_dispersion", 0.0)  # an Abbe number in Standard Surface
    if dispersion > 0:
        _put(mtl, s, "transmission_dispersion_scale", value=1.0)
        _put(mtl, s, "transmission_dispersion_abbe_number", value=dispersion)

    for src, param in (("transmission_depth", "transmission_depth"), ("subsurface_scale", "subsurface_radius")):
        if s.mapped(src):
            s.notes.append(src + " map not translated (a length)")
        elif s.value(src) is not None:
            _put(mtl, s, param, value=_scene_length(s.value(src), stage))

    _geometry(mtl, s, "normal", "coat_normal", "opacity", "thin_walled")
    for src, off in _STANDARD_DROPPED.items():
        if s.mapped(src) or (s.value(src) is not None and float(s.value(src)) != off):
            s.notes.append(src + " has no OpenPBR counterpart")
    for tangent in ("tangent", "coat_tangent"):
        if s.mapped(tangent):
            s.notes.append(tangent + " map not translated")
    known = set(_STANDARD_DIRECT) | set(_STANDARD_DROPPED) | {
        "base_color", "specular", "specular_color", "coat", "sheen_roughness", "thin_film_thickness",
        "emission", "transmission_dispersion", "transmission_depth", "subsurface_scale", "normal",
        "coat_normal", "opacity", "thin_walled", "tangent", "coat_tangent"}
    for src in s.sources:
        if src not in known:
            s.notes.append(src + " not translated")


def _open_pbr_surface(mtl, s, stage):
    special = {"geometry_normal", "geometry_coat_normal", "geometry_opacity", "geometry_thin_walled",
               "geometry_tangent", "geometry_coat_tangent", "emission_luminance"} | set(_LENGTHS)
    for src in s.sources:
        if src in special:
            continue
        if not hasattr(mtl, src):
            s.notes.append(src + " not translated (3ds Max's OpenPBR_Material has no such input)")
            continue
        _carry(mtl, s, src, src)
    for tangent in ("geometry_tangent", "geometry_coat_tangent"):
        if s.mapped(tangent):
            s.notes.append(tangent + " map not translated")
    for src in _LENGTHS:
        if s.mapped(src):
            s.notes.append(src + " map not translated (a length)")
        elif s.value(src) is not None:
            _put(mtl, s, src, value=_scene_length(s.value(src), stage))
    emit_color = s.value("emission_color", (1.0, 1.0, 1.0))
    emit_black = not s.mapped("emission_color") and sum(_rgb(emit_color)) == 0
    if not emit_black and (s.mapped("emission_luminance") or s.value("emission_luminance", 0.0) > 0):
        _put(mtl, s, "emission_weight", value=1.0)  # 3ds Max's OpenPBR gates emission with it
        _carry(mtl, s, "emission_luminance", "emission_luminance")
    _geometry(mtl, s, "geometry_normal", "geometry_coat_normal", "geometry_opacity", "geometry_thin_walled")


def _geometry(mtl, s, normal, coat_normal, opacity, thin_walled):
    # A MaterialX normalmap node gives a world-space normal: OpenPBR's geometry_normal input,
    # which renderers ignore while bump_map is set. A Normal_Bump goes in bump_map.
    slots = (("geometry_normal_map", "geometry_coat_normal_map") if _osl else ("bump_map", "coat_bump_map"))
    for src, param in zip((normal, coat_normal), slots):
        tex = s.texmap(src)
        if tex is not None:
            try:
                rt.setProperty(mtl, param, tex)
                if _osl:
                    rt.setProperty(mtl, param + "_on", True)
            except Exception as e:
                s.notes.append("%s: not set (%s)" % (param, e))
    tex = s.texmap(opacity, force_raw=True)
    if tex is not None:
        _put(mtl, s, "geometry_opacity", texmap=tex)
    else:
        value = s.value(opacity)
        level = value[0] if _is_color(value) else value
        if level is not None and float(level) < 1.0:
            s.notes.append("constant opacity %.3g not set (3ds Max's OpenPBR_Material takes only an opacity map)" % level)
    if s.value(thin_walled) is not None:
        _put(mtl, s, "geometry_thin_walled", value=bool(s.value(thin_walled)))


def build(shader, name):
    """An OpenPBR_Material from a standard_surface or open_pbr_surface shader prim."""
    prim = shader.GetPrim()
    sid = shader.GetIdAttr().Get()
    standard = sid == "ND_standard_surface_surfaceshader"
    s = _Surface(shader, name, _STANDARD_LOBES if standard else _OPENPBR_LOBES)
    mtl = rt.OpenPBR_Material(name=name)
    if standard:
        _standard_surface(mtl, s, prim.GetStage())
    else:
        _open_pbr_surface(mtl, s, prim.GetStage())
    bucket = REPORT.setdefault(name, [])
    for note in s.notes:
        if note not in bucket:
            bucket.append(note)
    return mtl


def _material_name(prim):
    from pxr import UsdShade
    parent = prim.GetParent()
    while parent and parent.IsValid() and not parent.IsA(UsdShade.Material):
        parent = parent.GetParent()
    return parent.GetName() if parent and parent.IsValid() else prim.GetName()


def _referenced_mtlx(prim):
    """The .mtlx file a shader comes from by reference, found as the importer's own reader finds it
    (materialXRefShaderReader.py: a 'Materials' prim whose parent references the .mtlx)."""
    from pxr import Usd
    parent = prim.GetParent()
    while parent and parent.IsValid() and parent.GetName() != "Materials":
        parent = parent.GetParent()
    if not parent or not parent.IsValid() or not parent.GetParent().IsValid():
        return None
    for arc in Usd.PrimCompositionQuery.GetDirectReferences(parent.GetParent()).GetCompositionArcs():
        layer = arc.GetTargetLayer()
        if layer is not None and layer.identifier.lower().endswith(".mtlx"):
            return layer.resolvedPath.GetPathString()
    return None


def _context():
    return {}


def register():
    """Register the reader and the mxOpenPBR job context; sets UNAVAILABLE when this Max cannot."""
    global UNAVAILABLE, _reader
    try:
        import maxUsd
        from pxr import UsdShade
    except ImportError as e:
        UNAVAILABLE = "the USD for 3ds Max plugin's Python modules do not load (%s)" % e
        return
    for needed in ("ShaderReader", "JobContextRegistry"):
        if not hasattr(maxUsd, needed):
            UNAVAILABLE = "this USD for 3ds Max has no maxUsd.%s" % needed
            return
    if not rt.execute("(classOf OpenPBR_Material) == material"):  # a material class's class is its superclass
        UNAVAILABLE = "this 3ds Max has no OpenPBR_Material"
        return
    if not rt.execute("(classOf USDImporter) != UndefinedClass"):
        UNAVAILABLE = "the USD for 3ds Max importer is not loaded"
        return
    mtlx_material = bool(rt.execute("(classOf MaterialXMat) == material"))

    class OpenPBRShaderReader(maxUsd.ShaderReader):
        @classmethod
        def CanImport(cls, importArgs):
            if CONTEXT in list(importArgs.GetContextNames()):
                return maxUsd.ShaderReader.ContextSupport.Supported
            return maxUsd.ShaderReader.ContextSupport.Unsupported

        def Read(self):
            prim = self.GetUsdPrim()
            name = _material_name(prim)
            try:
                mtlx = _referenced_mtlx(prim) if mtlx_material else None
                if mtlx:
                    # A referenced .mtlx document stays a MaterialX material, as the importer makes it.
                    mtl = rt.MaterialXMat()
                    mtl.importMaterial(mtlx, matName=prim.GetParent().GetName())
                else:
                    mtl = build(UsdShade.Shader(prim), name)
                self.RegisterCreatedMaterial(prim.GetPath(), rt.GetHandleByAnim(mtl))
            except Exception as e:
                where = traceback.extract_tb(e.__traceback__)[-1]
                note = "not converted: %s (in %s, line %d)" % (e, where.name, where.lineno)
                bucket = REPORT.setdefault(name, [])
                if note not in bucket:
                    bucket.append(note)
            return True

    for sid in SHADER_IDS:
        maxUsd.ShaderReader.Register(OpenPBRShaderReader, sid)
    try:
        maxUsd.JobContextRegistry.RegisterImportJobContext(
            CONTEXT, "OpenPBR from MaterialX",
            "MaterialX standard_surface and open_pbr_surface networks become OpenPBR_Material", _context)
    except Exception:
        pass  # an earlier load of this module registered it
    _reader = OpenPBRShaderReader


def unregister():
    if _reader is None:
        return
    import maxUsd
    for sid in SHADER_IDS:
        try:
            maxUsd.ShaderReader.Unregister(_reader, sid)
        except Exception:
            pass


def import_file(path, osl_root=None):
    """Import a USD file with the importer's default options under the mxOpenPBR context. With
    osl_root (USD for 3ds Max's MaterialX OSL folder) images are MaterialX OSL nodes."""
    global _osl
    REPORT.clear()
    _bitmaps.clear()
    _osl = osl_root
    options = rt.USDImporter.CreateOptions()
    contexts = [str(c) for c in (options.ContextNames or ())]
    if CONTEXT not in contexts:
        contexts.append(CONTEXT)
    quoted = ", ".join('"%s"' % c.replace("\\", "\\\\").replace('"', '\\"') for c in contexts)
    options.ContextNames = rt.execute("#(%s)" % quoted)  # pymxs would turn a list into one string
    try:
        return rt.USDImporter.ImportFile(path, importOptions=options) == 1
    finally:
        _bitmaps.clear()
        _osl = None
