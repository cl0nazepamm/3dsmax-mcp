"""mx placing helpers: measure nodes, set them on and beside each other, and repeat them."""

from __future__ import annotations

import math
import random
from typing import Any, Iterable, Sequence

from ._natural import flat, own
from ._node import Box, Point3
from ._runtime import call, node_handle, node_name, require_sdk

__all__ = [
    "bbox",
    "measure",
    "distance",
    "align",
    "drop",
    "raycast",
    "scatter",
    "array",
    "mirror",
]

Vec3 = Sequence[float]

_LOW = frozenset({"min", "bottom", "left", "front", "low", "start"})
_HIGH = frozenset({"max", "top", "right", "back", "high", "end"})
_MIDDLE = frozenset({"center", "centre", "middle", "mid"})


def _node(target: Any) -> Any:
    """The node itself: a name is looked up."""
    if isinstance(target, str):
        from .objects import get

        return get(target)
    return own(target)


def _nodes(targets: Iterable[Any]) -> list[Any]:
    return [_node(target) for target in flat(targets)]


def _box(target: Any) -> Any:
    box = _node(target).bbox
    if box is None:
        raise ValueError(f"{node_name(target)!r} has no geometry to measure")
    return box


def _point(value: Any) -> Point3:
    """A world point: (x, y, z) as it is, a node's pivot."""
    if isinstance(value, str) or hasattr(value, "pos"):
        return Point3(_node(value).pos)
    return Point3(value)


def _axis(axis: Any) -> int:
    letter = str(axis).strip().lower().lstrip("+-")
    if letter not in ("x", "y", "z"):
        raise ValueError(f"axis must be 'x', 'y' or 'z', not {axis!r}")
    return "xyz".index(letter)


def bbox(*targets: Any) -> Box:
    """The world bounding box around nodes together: low, high = mx.bbox(a, b); also .min .max .center .size.

    Takes nodes, names, or lists of them; with none, the selection.
    """
    nodes = _nodes(targets)
    if not nodes:
        from .objects import selection

        nodes = selection()
    boxes = [box for box in (node.bbox for node in nodes) if box is not None]
    if not boxes:
        raise ValueError("nothing with geometry to measure; pass nodes, or select some")
    return Box([min(box[0][k] for box in boxes) for k in range(3)], [max(box[1][k] for box in boxes) for k in range(3)])


def distance(a: Any, b: Any) -> float:
    """The distance between two pivots; a and b are nodes, names or (x, y, z) points.

    mx.measure(a, b) has the clear space between their bounds too, mx.contacts([a, b]) the one between surfaces.
    """
    return math.dist(_point(a), _point(b))


def measure(a: Any, b: Any = None) -> Any:
    """Sizes and distances, in scene units and world space.

    mx.measure(node)  -> {"size", "center", "min", "max", "pivot"}
    mx.measure(a, b)  -> {"distance": pivot to pivot, "offset": from a's pivot to b's, "gap": the clear space
    between their bounding boxes along x, y and z, negative where they overlap}
    """
    from ._natural import Result

    if b is None:
        box = _box(a)
        return Result(size=box.size, center=box.center, min=box.min, max=box.max, pivot=_point(a))
    one, two = _box(a), _box(b)
    return Result(distance=distance(a, b), offset=_point(b) - _point(a),
                  gap=Point3([max(two.min[k] - one.max[k], one.min[k] - two.max[k]) for k in range(3)]))


def _side(word: str, box: Any, node: Any, k: int) -> float:
    if word in _LOW:
        return box.min[k]
    if word in _HIGH:
        return box.max[k]
    if word in _MIDDLE:
        return box.center[k]
    if word in ("pivot", "pos", "origin"):
        return _point(node)[k]
    raise ValueError(f"cannot align {word!r}; use min, center, max or pivot (bottom and top are min and max)")


def align(target: Any, to: Any, x: str | None = None, y: str | None = None, z: str | None = None,
          offset: Vec3 = (0, 0, 0)) -> Any:
    """Move target so its bounds line up with those of `to` (a node, or a point), and return it.

    mx.align(lamp, table, z="bottom_to_top")           the lamp's bottom on the table's top
    mx.align(knob, door, x="max", y="center")          right sides flush, centered in depth
    mx.align(a, b)                                     centers together on all three axes

    One axis each: "<mine>_to_<theirs>" of min, center, max or pivot (bottom and top are min and max), or one
    word for both sides. An axis left out stays as it is, unless all three are. offset is added after.
    """
    node = _node(target)
    if x is None and y is None and z is None:
        x = y = z = "center"
    mine = node.bbox
    if mine is None:
        mine = Box(node.pos, node.pos)
    if isinstance(to, str) or hasattr(to, "pos"):
        to = _node(to)
        theirs = to.bbox
        if theirs is None:
            theirs = Box(to.pos, to.pos)
    else:
        theirs = Box(to, to)
    shift = [float(part) for part in offset]
    for k, rule in enumerate((x, y, z)):
        if rule is None:
            continue
        words = str(rule).strip().lower().replace(" ", "_").split("_to_")
        if len(words) > 2:
            raise ValueError(f"cannot read {rule!r}; write it like 'bottom_to_top' or 'center'")
        goal = _side(words[-1], theirs, to, k) if hasattr(to, "pos") else theirs.min[k]
        shift[k] += goal - _side(words[0], mine, node, k)
    node.pos = Point3(node.pos) + shift
    return node


def drop(target: Any, onto: Any = None, gap: float = 0.0) -> Any:
    """Move target straight down until its surface rests on what is under it, and return it.

    mx.drop(vase, table) lands on that node only (or a list of them); mx.drop(vase) on any visible geometry. One
    sunk into the surface comes up onto it. gap leaves that much space; negative sinks it in. Inside 3ds Max.
    """
    require_sdk("mx.drop")
    node = _node(target)
    node.drop(None if onto is None else flat([onto]), gap=gap)
    return node


def raycast(origin: Vec3, direction: Vec3 = (0, 0, -1), targets: Any = None, max_distance: float = 0) -> Any:
    """The first surface a ray meets: .node, .point, .normal, .distance; None when it meets nothing.

    hit = mx.raycast((0, 0, 100), (0, 0, -1), floor); without targets, all visible geometry. Both sides of a face
    are hit, and the normal points back toward the origin. Inside 3ds Max.
    """
    return require_sdk("mx.raycast").raycast(
        tuple(origin), tuple(direction), None if targets is None else flat([targets]), max_distance=max_distance)


def _cross(a: Vec3, b: Vec3) -> tuple[float, float, float]:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _unit(a: Vec3) -> tuple[float, float, float]:
    size = math.sqrt(sum(part * part for part in a)) or 1.0
    return (a[0] / size, a[1] / size, a[2] / size)


def _span(value: Any, what: str) -> tuple[float, float]:
    """(low, high) from a number or a pair."""
    if isinstance(value, (int, float)):
        return float(value), float(value)
    low, high = value
    if high < low:
        raise ValueError(f"{what} is (low, high)")
    return float(low), float(high)


def scatter(source: Any, surface: Any, count: int = 10, seed: int = 0, align: bool = True,  # noqa: A002
            scale: Any = 1.0, spin: Any = (0, 360), min_distance: float = 0.0, up_only: bool = False,
            mode: str = "instance", parent: Any = None) -> list[Any]:
    """Copies of source, standing on random points of a surface; returns the new nodes.

    source: a node, or a list to pick from at random; it stays where it is. align=True leans each copy along the
    surface, False keeps it upright. scale and spin (degrees about its own up) take a number or a (low, high)
    range. min_distance keeps copies apart, up_only leaves out faces that look sideways or down. The same seed
    gives the same layout. mode: instance, copy or reference. Inside 3ds Max; for thousands, scatter_forest_pack.
    """
    require_sdk("mx.scatter")
    sources, ground = _nodes([source]), _nodes([surface])
    if not sources or not ground:
        raise ValueError("scatter takes a source and a surface")
    if count < 1 or count > 5000:
        raise ValueError("count is 1 to 5000 here; use scatter_forest_pack for more")
    triangles, areas = [], []
    for node in ground:
        points = node.verts()
        for a, b, c in node.faces():
            p, q, r = points[a - 1], points[b - 1], points[c - 1]
            normal = _cross(tuple(q - p), tuple(r - p))
            area = math.sqrt(sum(part * part for part in normal))
            if area > 0 and (not up_only or normal[2] / area > 0.5):
                triangles.append((p, q, r, _unit(normal)))
                areas.append(area)
    if not triangles:
        raise ValueError(f"{node_name(ground[0])!r} has no face to stand on")
    pick = random.Random(seed)
    scales, spins = _span(scale, "scale"), _span(spin, "spin")
    made: list[Any] = []
    taken: list[Any] = []
    for _ in range(count):
        for _attempt in range(30):
            p, q, r, normal = pick.choices(triangles, areas)[0]
            u, v = pick.random(), pick.random()
            if u + v > 1:
                u, v = 1 - u, 1 - v
            at = p + (q - p) * u + (r - p) * v
            if min_distance <= 0 or all(math.dist(at, other) >= min_distance for other in taken):
                break
        else:
            break  # no room left for another one
        taken.append(at)
        model = pick.choice(sources)
        size, turn = pick.uniform(*scales), math.radians(pick.uniform(*spins))
        up = normal if align else (0.0, 0.0, 1.0)
        side = _unit(_cross((0.0, 1.0, 0.0) if abs(up[1]) < 0.9 else (1.0, 0.0, 0.0), up))
        ahead = _cross(up, side)
        across = tuple(side[k] * math.cos(turn) + ahead[k] * math.sin(turn) for k in range(3))
        along = _cross(up, across)
        rows = [tuple(row) for row in model.transform]
        # The model's own axes, turned from standing on the world's floor to standing on this face.
        turned = [tuple(size * (row[0] * across[k] + row[1] * along[k] + row[2] * up[k]) for k in range(3))
                  for row in rows[:3]]
        box = model.bbox
        lift = size * (rows[3][2] - box.min[2]) if box is not None else 0.0
        node = model.clone(mode)
        node.transform = (*turned, tuple(at[k] + up[k] * lift for k in range(3)))
        if parent is not None:
            node.parent = parent
        made.append(node)
    return made


def array(target: Any, count: Any = 3, offset: Any = None, around: Any = None, angle: float = 360.0,
          axis: str = "z", mode: str = "instance") -> list[Any]:
    """Repeat a node in a row, a grid or a ring; returns all of them, the original first.

    mx.array(post, 5, (100, 0, 0))                      five posts in all, 100 apart
    mx.array(tile, (4, 3), (50, 50, 0))                 a 4 by 3 grid; (nx, ny, nz) stacks it too
    mx.array(chair, 6, around=table)                    a ring of six about a node or a point, turned with it

    offset is from one to the next; without it they sit side by side in x (a grid: in x, y and z). A ring goes
    about axis through `around` over `angle` degrees. mode: instance, copy or reference.
    """
    node = _node(target)
    if around is not None:
        if not isinstance(count, int) or count < 1:
            raise ValueError("a ring takes one count")
        require_sdk("mx.array(around=...)")
        center, k = _point(around), _axis(axis)
        step = angle / count if abs(angle % 360) < 1e-6 else angle / max(count - 1, 1)
        rows = [tuple(row) for row in node.transform]
        out = [node]
        for i in range(1, count):
            turn = math.radians(step * i)

            def turned(v: Vec3, turn: float = turn) -> tuple[float, ...]:
                a, b = (k + 1) % 3, (k + 2) % 3
                w = [float(part) for part in v]
                w[a], w[b] = (v[a] * math.cos(turn) - v[b] * math.sin(turn), v[a] * math.sin(turn) + v[b] * math.cos(turn))
                return tuple(w)

            copy = node.clone(mode)
            copy.transform = (*(turned(row) for row in rows[:3]),
                              tuple(Point3(turned(Point3(rows[3]) - center)) + center))
            out.append(copy)
        return out
    counts = [count] if isinstance(count, int) else [int(part) for part in count]
    if not counts or len(counts) > 3 or min(counts) < 1:
        raise ValueError("count is a number, or (nx, ny) or (nx, ny, nz) for a grid")
    if offset is None:
        size = _box(node).size
        offset = (size[0], 0, 0) if len(counts) == 1 else size
    steps = ([Point3(offset)] if len(counts) == 1 else
             [Point3([offset[k] if k == axis_k else 0 for k in range(len(offset))] + [0] * (3 - len(offset)))
              for axis_k in range(len(counts))])
    from .objects import clone

    out = [node]
    for number, step in zip(counts, steps):
        if number > 1:
            out += [copy for one in list(out) for copy in clone(one, mode=mode, offset=step, count=number - 1)]
    return out


def mirror(target: Any, axis: str = "x", center: Any = (0, 0, 0), mode: str | None = "copy") -> Any:
    """Mirror a node across the plane through `center` that faces axis; returns the mirrored node.

    mx.mirror(left_arm, "x") makes the right one at -x. center is a point or a node (its pivot); mx.mirror(n, "x", n)
    flips in place. mode: copy, instance, reference, or None to mirror the node itself. Inside 3ds Max.
    """
    require_sdk("mx.mirror")
    node, k, about = _node(target), _axis(axis), _point(center)
    copy = node if mode is None else node.clone(mode)
    rows = [list(row) for row in node.transform]
    for row in rows[:3]:
        row[k] = -row[k]
    rows[3][k] = 2 * about[k] - rows[3][k]
    copy.transform = tuple(tuple(row) for row in rows)
    return copy
