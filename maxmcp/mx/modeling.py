"""mx modeling helpers: booleans, modifiers, meshes, splines, solids from profiles, curves, lofts and QA."""

from __future__ import annotations

from typing import Any

from ..core.arrays import polygons, rows
from ._natural import flat, is_node, own, plain as _plain
from ._node import Node, to_node
from ._runtime import _sdk_module, answers, call, node_handle, node_name

__all__ = [
    "boolean",
    "add_modifier",
    "set_modifier",
    "remove_modifier",
    "mesh",
    "inspect_mesh",
    "mesh_edit",
    "spline",
    "extrude",
    "lathe",
    "sweep",
    "uv_map",
    "curve",
    "loft",
    "qa",
    "contacts",
]


def _target(target: Node | str | None) -> dict[str, Any]:
    """name/handle arguments for tools that take both; handle wins when the Node has one."""
    if target is None:
        return {}
    handle = node_handle(target)
    return {"handle": handle} if handle else {"name": node_name(target)}


def _free_name(name: str) -> str:
    """name, or name001 and on while the scene has a node of that name: curve_model and loft_mesh refuse a second one."""
    sdk = _sdk_module()

    def taken(text: str) -> bool:
        return text in sdk.nodes if sdk is not None else answers("inspect_object", name=text)

    free, number = name, 0
    while taken(free):
        number += 1
        free = f"{name}{number:03d}"
    return free


def _names(targets: Any) -> list[str] | str | None:
    # A lone name passes through for the tool to coerce, instead of being split into characters.
    if targets is None or isinstance(targets, str) or hasattr(targets, "handle"):
        return None if targets is None else node_name(targets)
    return [node_name(item) for item in flat([targets])]


_OPERATIONS = {"subtract": "subtract", "difference": "subtract", "minus": "subtract", "cut": "subtract",
               "union": "union", "add": "union", "fuse": "union", "join": "union",
               "intersect": "intersect", "intersection": "intersect", "common": "intersect",
               "merge": "merge", "attach": "attach", "insert": "insert", "split": "split"}


def _operation(word: Any) -> str | None:
    return _OPERATIONS.get(word.strip().lower()) if isinstance(word, str) else None


def boolean(
    target: Node | str,
    *with_: Any,
    operation: str = "subtract",
    operands: Any = None,
    cutters: list[dict[str, Any]] | None = None,
    repeat: dict[str, Any] | None = None,
    operations: list[str] | None = None,
    operation_option: str | None = None,
    method: str | None = None,
    voxel_size: float | None = None,
    live: bool | None = None,
    use_operand_material: bool | None = None,
    new_modifier: bool | None = None,
    modifier_name: str | None = None,
    backend: str | None = None,
) -> Any:
    """Cut nodes out of target, or join or intersect them with it (boolean_operation).

    mx.boolean(wall, window)                      subtract is the default
    mx.boolean(body, "union", [arm, leg])         also intersect, merge, attach, insert, split
    mx.boolean(plate, cutters=[{"name": "Hole", "shape": "cylinder", "size": (8, 8, 30), "pos": (0, 0, 5)}])

    The operands go into the modifier and leave the scene; live=True keeps them, hidden. Inline cutters are
    {name, shape: box|cylinder|sphere, size, pos (their center), rot}. repeat={count, axis, spacing} arrays them.
    """
    given = list(with_)
    for position, item in enumerate(given[:2]):  # (a, b), (a, "union", b) and (a, b, "union")
        if _operation(item):
            operation = given.pop(position)
            break
    if given:
        operands = flat([given, operands])
    operation = _operation(operation) or operation
    return call(
        "boolean_operation",
        action="apply",
        name=node_name(target),
        operation=operation,
        operands=_names(operands),
        cutters=_plain(cutters),
        repeat=_plain(repeat),
        operations=_plain(operations),
        operation_option=operation_option,
        method=method,
        voxel_size=voxel_size,
        live=live,
        use_operand_material=use_operand_material,
        new_modifier=new_modifier,
        modifier_name=modifier_name,
        backend=backend,
    )


def add_modifier(target: Any, modifier: str, params: dict[str, Any] | str = "", **more: Any) -> Any:
    """Add a modifier on top of the stack by class name: mx.add_modifier(node, "Bend", angle=30, axis="x").

    Its parameters are the keywords, or params={name: value}; mx.params(class_name=modifier, kind="modifier")
    lists them. target may be a list of nodes: each gets its own. Returns the tool's result (a list for a list).
    """
    if more:
        if isinstance(params, str) and params:
            raise ValueError("pass params as a dict together with " + ", ".join(more))
        params = {**(params or {}), **more}
    params = _plain(params)
    if isinstance(target, (list, tuple, set, frozenset)):
        return [call("add_modifier", **_target(one), modifier=modifier, params=params) for one in flat([target])]
    return call("add_modifier", **_target(target), modifier=modifier, params=params)


def set_modifier(
    target: Node | str | None,
    property_name: str,
    property_value: Any,
    modifier_index: int | None = None,
    modifier_name: str | None = None,
    modifier_class: str | None = None,
    names: list[Node | str] | None = None,
    selection_only: bool | None = None,
) -> Any:
    """Set one modifier property via set_modifier_property; pick the modifier by index, name or class.

    property_value: a Python value (2, True, 0.5, "x" for a choice, {"rotation": [0, 0, 45]} for a
    gizmo) set through the parameter model and read back per hit; a string that is not a choice
    name is taken as MAXScript text.
    """
    return call(
        "set_modifier_property",
        property_name=property_name,
        property_value=list(property_value) if isinstance(property_value, tuple) else property_value,
        name=None if target is None else node_name(target),
        names=_names(names),
        selection_only=selection_only,
        modifier_class=modifier_class,
        modifier_name=modifier_name,
        modifier_index=modifier_index,
    )


def remove_modifier(target: Node | str, modifier: str) -> Any:
    """Remove a modifier by its stack entry name; returns the tool's message."""
    return call("remove_modifier", **_target(target), modifier=modifier)


def mesh(name: Any, vertices: Any = None, faces: Any = None, *, uvs: Any = None, smooth: Any = None,
         weld: float | None = None, material_ids: Any = None, pivot: Any = None, **more: Any) -> Node:
    """Create one Editable Poly from computed geometry in world space (create_mesh); a million faces take seconds.

    mx.mesh("Tri", [(0, 0, 0), (10, 0, 0), (0, 10, 0)], [(0, 1, 2)])     points and polygons of their numbers
    mx.mesh("Panels", [[p0, p1, p2, p3], [p1, p4, p5, p2], ...])         polygons of points, no numbering: points
                                      that coincide are joined, solids that touch stay separate shells

    Numbers count from 0, as in Python; faces that use len(vertices) and no 0 are read as counting from 1, as the
    sdk and mesh_edit number them. Counterclockwise from outside; quads, n-gons and numpy arrays are fine.
    uvs: a number for real-size box mapping (scene units one repeat of the texture covers), or (u, v) pairs, one per
    vertex or per face corner. smooth: True (45) or the angle up to which faces shade as one surface. weld: joins
    points this close. material_ids: one per face, from 1. pivot: world point, else the middle.
    more: material, color, layer, parent, pos, rot, scale.
    """
    if not isinstance(name, str):  # mesh(vertices, faces) or mesh(polygons), a name after them or none
        given = [value for value in (name, vertices, faces) if value is not None and not isinstance(value, str)]
        name = next((value for value in (vertices, faces) if isinstance(value, str)), None) or more.pop("name", "Mesh")
        vertices, faces = given[0], given[1] if len(given) > 1 else None
    if faces is not None:
        vertices, faces = rows(vertices, "vertices", 3), rows(faces, "faces", base=0)
        if len(faces.values) and max(faces.values) == len(vertices) and min(faces.values) > 0:
            faces.base = 1
    elif vertices is not None:
        vertices = polygons(vertices)
    if smooth is True:
        smooth = 45
    return _finished(to_node(call("create_mesh", name=name, vertices=vertices, faces=faces, uvs=uvs,
                                  smooth=smooth or None, weld=weld, material_ids=material_ids, pivot=pivot)), more)


def _finished(node: Node, more: dict[str, Any]) -> Node:
    """The keywords every maker takes; pos moves the shape's own origin there, so its points are offsets from it."""
    from .objects import _finish

    more = dict(more)
    pos = more.pop("pos", None)
    if pos is not None and "pos_mode" not in more:
        node.pos = node.pos + tuple(pos)
        pos = None
    return _finish(node, pos=pos, **more)


def inspect_mesh(
    target: Node | str | None = None,
    level: str | None = None,
    selection: dict[str, Any] | None = None,
    limit: int | None = None,
    capture: bool | None = None,
) -> Any:
    """Base-cage component IDs, centers and mesh_token (inspect_mesh); None targets the selection."""
    return call(
        "inspect_mesh",
        **_target(target),
        level=level,
        selection=_plain(selection),
        limit=limit,
        capture=capture,
    )


def mesh_edit(
    target: Node | str | None,
    operations: list[dict[str, Any]],
    expected_mesh: str = "",
    convert: bool | None = None,
    show_selection: bool | None = None,
) -> Any:
    """Run component edits as one undoable batch (mesh_edit); returns steps, counts and mesh_token.

    expected_mesh is inspect_mesh's mesh_token, guarding component IDs against stale geometry.
    """
    return call(
        "mesh_edit",
        operations=_plain(operations),
        **_target(target),
        convert=convert,
        expected_mesh=expected_mesh,
        show_selection=show_selection,
    )


def spline(
    name: str,
    points: Any,
    closed: bool = False,
    knot_type: str | None = None,
    thickness: float | None = None,
    sides: int | None = None,
    center_pivot: bool | None = None,
) -> Node:
    """Create a spline shape from world points: mx.spline("Rail", [(0, 0, 0), (50, 0, 0), (50, 30, 0)]).

    knot_type: smooth (default), corner for straight lines, bounded for pipes and cables. thickness makes it a
    round tube. Points may be {pos, type, seg, in_vec, out_vec} for Bezier handles.
    """
    return to_node(call(
        "draw_spline",
        action="create",
        name=name,
        points=_plain(points),
        closed=closed,
        knot_type=knot_type,
        thickness=thickness,
        sides=sides,
        center_pivot=center_pivot,
    ))


def _flat_points(points: Any) -> list[list[float]]:
    """(x, y) or (x, y, z) points as [x, y, z]."""
    return [[*(float(part) for part in point), 0.0][:3] for point in points]


def _shape(points: Any, name: str, closed: bool, knot_type: str) -> tuple[Any, bool]:
    """A node to put a modifier on: the shape given, or a new spline through the points."""
    if isinstance(points, str) or is_node(points):
        return (own(points) if is_node(points) else to_node(call("inspect_object", name=points))), False
    return spline(name, points, closed=closed, knot_type=knot_type), True


def extrude(profile: Any, height: float, name: str = "Extrusion", knot_type: str = "corner", **more: Any) -> Node:
    """Make a solid out of an outline: mx.extrude([(0, 0), (10, 0), (10, 5), (0, 5)], 3, name="Slab").

    profile: (x, y) points, closed for you, or a shape node that gets the modifier. It rises along z and stays
    editable: an Extrude over the spline. more: pos (where the profile's (0, 0) goes), rot, material, color,
    layer, parent.
    """
    node, _ = _shape(profile if isinstance(profile, str) or is_node(profile) else _flat_points(profile),
                     name, True, knot_type)
    call("add_modifier", **_target(node), modifier="Extrude", params={"amount": height})
    return _finished(node, more)


def lathe(profile: Any, name: str = "Lathe", segments: int = 32, degrees: float = 360, knot_type: str = "corner",
          **more: Any) -> Node:
    """Turn a profile about the vertical axis: mx.lathe([(0, 0), (4, 0), (3, 8), (0, 8)], name="Cup").

    profile: (radius, height) points, open or closed; begin and end at radius 0 for a solid without a hole.
    knot_type="smooth" rounds it. It stays editable: a Lathe over the spline. more: pos (where radius 0, height 0
    goes), rot, material, color, layer, parent.
    """
    points = [[float(radius), 0.0, float(height)] for radius, height in (point[:2] for point in profile)]
    if len(points) < 2:
        raise ValueError("lathe takes at least two (radius, height) points")
    if min(point[0] for point in points) < 0:
        raise ValueError("lathe points are (radius, height); a radius cannot be negative")
    ring = points[0][0] > 1e-6 or points[-1][0] > 1e-6
    if points[0] == points[-1]:
        points.pop()
    # Clockwise in (radius, height) turns the surface outward.
    turn = sum(a[0] * b[2] - b[0] * a[2] for a, b in zip(points, points[1:] + points[:1]))
    if turn > 0:
        points.reverse()
    node = spline(name, points, closed=ring, knot_type=knot_type)
    call("add_modifier", **_target(node), modifier="Lathe",
         params={"degrees": degrees, "segs": segments, "weldCore": True, "axis": {"rotation": [0, 0, 0]}})
    return _finished(node, more)


def sweep(path: Any, radius: float | None = None, profile: Any = None, name: str = "Sweep", closed: bool = False,
          knot_type: str = "spline", sides: int = 16, samples: int | None = None, caps: bool = True,
          **more: Any) -> Node:
    """Run a section along a path: mx.sweep([(0, 0, 0), (0, 0, 40), (30, 0, 60)], radius=2, name="Pipe").

    path: world points, passed through smoothly; knot_type="corner" keeps them sharp. The section is a circle of
    radius, or profile: closed (x, y) points about the path. The result is a quad cage that keeps its recipe
    (curve_model). For a shape node as the path, add a Sweep modifier. more: material, color, layer, parent.
    """
    if isinstance(path, str) or is_node(path):
        raise ValueError("sweep takes the path's points; on a shape node use mx.add_modifier(node, 'Sweep')")
    points = _flat_points(path)
    if len(points) < 2:
        raise ValueError("sweep takes at least two path points")
    if (radius is None) == (profile is None):
        raise ValueError("sweep takes a radius or a profile")
    straight = knot_type in ("corner", "linear", "polyline") or len(points) == 2
    section: dict[str, Any] = {"kind": "circle", "radius": radius}
    if profile is not None:
        outline = [[float(part) for part in point[:2]] for point in profile]
        if sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(outline, outline[1:] + outline[:1])) < 0:
            outline.reverse()
        section = {"kind": "polyline", "points": outline, "closed": True}
    first = [b - a for a, b in zip(points[0], points[1])]
    upright = abs(first[2]) > 0.9 * sum(part * part for part in first) ** 0.5
    node = curve({
        "curves": {"path": {"kind": "polyline" if straight else "spline", "points": points, "closed": closed},
                   "profile": section},
        "output": {"kind": "sweep", "path": "path", "profile": "profile", "up": [0, 1, 0] if upright else [0, 0, 1],
                   "path_samples": samples or min(256, 12 * len(points)), "caps": caps and not closed,
                   "profile_samples": sides if profile is None else max(sides, len(profile))},
    }, _free_name(name))
    return _finished(node, more)


_MAPPINGS = {"planar": 0, "plane": 0, "cylindrical": 1, "cylinder": 1, "spherical": 2, "sphere": 2, "shrink": 3,
             "shrink_wrap": 3, "box": 4, "cube": 4, "face": 5, "xyz": 6}


def uv_map(target: Any, mapping: str = "box", size: Any = None, tile: Any = None, channel: int = 1) -> Any:
    """Give nodes texture coordinates with a UVW Map modifier: mx.uv_map(wall, "box", size=100).

    mapping: box (default), planar, cylindrical, spherical, shrink, face or xyz. size: what one repeat of the
    texture covers, a number or (length, width, height) in scene units; without it, the object's bounds.
    tile: how often it repeats, a number or (u, v, w). For a real unwrap, add an Unwrap UVW modifier.
    """
    kind = _MAPPINGS.get(str(mapping).strip().lower().replace(" ", "_"))
    if kind is None:
        raise ValueError(f"mapping must be one of box, planar, cylindrical, spherical, shrink, face, xyz, not {mapping!r}")
    params: dict[str, Any] = {"maptype": kind, "mapChannel": channel}
    if size is not None:
        params.update(zip(("length", "width", "height"), [size] * 3 if isinstance(size, (int, float)) else size))
    if tile is not None:
        params.update(zip(("utile", "vtile", "wtile"), [tile] * 3 if isinstance(tile, (int, float)) else tile))
    return add_modifier(target, "UVW_Map", params)


def curve(
    definition: dict[str, Any] | None = None,
    name: Node | str = "",
    action: str = "create",
    parameters: dict[str, Any] | None = None,
    expected_model: str | None = None,
    include_definition: bool | None = None,
    handle: int | None = None,
) -> Any:
    """Preview, create, read or update a parametric curve/sweep/loft (curve_model).

    create returns a Node; preview, read and update return the tool's result.
    """
    target = _target(name) if hasattr(name, "handle") else {"name": name, "handle": handle}
    result = call(
        "curve_model",
        action=action,
        **target,
        definition=_plain(definition),
        parameters=_plain(parameters),
        expected_model=expected_model,
        include_definition=include_definition,
    )
    if action == "create" and isinstance(result, dict) and result.get("name"):
        return to_node(result)
    return result


def loft(
    sections: list[Any] | None = None,
    name: Node | str = "",
    action: str = "create",
    parameters: dict[str, Any] | None = None,
    profile_closed: bool | None = None,
    close_path: bool | None = None,
    caps: bool | None = None,
    reverse: bool | None = None,
    include_definition: bool | None = None,
    handle: int | None = None,
) -> Any:
    """Skin a quad cage through sections and return its node: mx.loft([bottom, middle, top], name="Hull").

    sections are lists of the same number of (x, y, z) points, matched in order; coordinates may be parameter
    expressions. action="read" or "update" works on one made before (loft_mesh).
    """
    if action.strip().lower() == "create" and isinstance(name, str):
        name = _free_name(name or "Loft")
    target = _target(name) if hasattr(name, "handle") else {"name": name, "handle": handle}
    result = call(
        "loft_mesh",
        action=action,
        **target,
        sections=_plain(sections),
        parameters=_plain(parameters),
        profile_closed=profile_closed,
        close_path=close_path,
        caps=caps,
        reverse=reverse,
        include_definition=include_definition,
    )
    if action.strip().lower() == "create" and isinstance(result, dict) and result.get("name"):
        return to_node(result)
    return result


def qa(
    target: Any = None,
    limit: int | None = None,
    max_faces: int | None = None,
    area_epsilon: float | None = None,
) -> Any:
    """Topology of the evaluated mesh: open and non-manifold edges, flipped and duplicate faces (geometry_qa).

    One node gives its report: report.issues, report.counts. A list, or nothing for the selected meshes or else all
    visible ones, gives a list of reports, each with its name. For parts through each other: mx.contacts().
    """
    if target is None:
        from ..tools.modeling._contact_check import script_for_meshes

        listed = call("execute_maxscript", code=script_for_meshes(fewest=1))
        target = [Node("", int(handle)) for handle in str(listed).split()]
        if not target:
            raise ValueError("qa found no mesh; pass a node or select some")
    if not isinstance(target, str) and not is_node(target):
        return [call("geometry_qa", **_target(node), limit=limit, max_faces=max_faces, area_epsilon=area_epsilon)
                for node in flat([target])]
    return call("geometry_qa", **_target(target), limit=limit, max_faces=max_faces, area_epsilon=area_epsilon)


def contacts(
    names: Any = None,
    against: Any = None,
    tolerance: float | None = None,
    near_gap: float | None = None,
    include_separate: bool | None = None,
    limit: int | None = None,
    max_pairs: int | None = None,
    max_faces: int | None = None,
    time_budget_s: float | None = None,
) -> Any:
    """What passes through, touches or nearly touches what (contact_check).

    mx.contacts([seat, *legs, floor]) checks each pair; mx.contacts(legs, floor) each leg against the floor only;
    mx.contacts() the selected nodes, or all visible geometry. report.pairs has a, b, status (penetrating,
    intersecting, touching, near_gap), depth and gap; report.summary counts them.
    """
    return call(
        "contact_check",
        names=_names(names),
        against=_names(against),
        tolerance=tolerance,
        near_gap=near_gap,
        include_separate=include_separate,
        limit=limit,
        max_pairs=max_pairs,
        max_faces=max_faces,
        time_budget_s=time_budget_s,
    )
