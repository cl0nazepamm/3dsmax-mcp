"""Number arrays for the bridge: flattened without a Python step per number, handed over in shared memory."""
from __future__ import annotations

import itertools
import json
import mmap
import uuid
from array import array
from typing import Annotated, Any, Iterator, Union

from pydantic import WithJsonSchema

# A list of short number lists, unchecked by the argument validator: these hold up to a million, and Rows names
# the one that is wrong.
NumberRows = Annotated[Any, WithJsonSchema({"type": "array", "items": {"type": "array", "items": {"type": "number"}}})]
IndexRows = Annotated[Any, WithJsonSchema({"type": "array", "items": {"type": "array", "items": {"type": "integer"}}})]


class Rows:
    """Short number lists held flat: values, and how many of them each row has."""

    __slots__ = ("values", "sizes", "base")

    def __init__(self, values: array, sizes: Union[array, int], base: int = 1) -> None:
        self.values, self.sizes, self.base = values, sizes, base

    def __len__(self) -> int:
        return len(self.values) // self.sizes if isinstance(self.sizes, int) else len(self.sizes)

    def __iter__(self) -> Iterator[list[Any]]:
        at = 0
        for size in itertools.repeat(self.sizes, len(self)) if isinstance(self.sizes, int) else self.sizes:
            yield self.values[at:at + size].tolist()
            at += size


class Polygons:
    """Faces given as lists of points: every corner's point, and how many corners each face has."""

    __slots__ = ("points", "sizes")

    def __init__(self, points: Rows, sizes: array) -> None:
        self.points, self.sizes = points, sizes

    def __len__(self) -> int:
        return len(self.sizes)


def _numbers(code: str, values: Any) -> array:
    """values as one array; whole floats count as integers, anything else that is no number is a TypeError."""
    if code == "d":
        return array("d", values)
    values = values if isinstance(values, (list, tuple, array)) else list(values)
    try:
        return array("i", values)
    except TypeError:
        whole = [int(value) for value in values]
        if any(value != number for value, number in zip(values, whole)):
            raise
        return array("i", whole)


def rows(given: Any, label: str, width: int = 0, base: int = 1) -> Rows:
    """given as Rows: a list of lists, tuples or points, one flat list where width is known, or a numpy array.

    width: numbers in every row (a third one of a 2-wide row is left out, as u, v, w is read); 0 takes rows of any
    size and whole numbers only.
    """
    if isinstance(given, Rows):
        return given
    code = "d" if width else "i"
    if isinstance(given, str):
        given = json.loads(given)
    shape = getattr(given, "shape", None)
    if shape is not None and hasattr(given, "astype"):  # numpy, without importing it
        flat = array(code, given.astype("float64" if width else "int32").tobytes())
        size = shape[1] if len(shape) == 2 else width
        if len(shape) > 2 or not size:
            raise ValueError(f"{label} must be a table of numbers, not an array of shape {tuple(shape)}")
        return _narrowed(Rows(flat, int(size), base), label, width)
    if not isinstance(given, (list, tuple, array)):
        given = list(given)
    try:
        if width and len(given) and isinstance(given[0], (int, float)):
            flat = _numbers(code, given)
            if len(flat) % width:
                raise ValueError(f"{label} has {len(flat)} numbers, not {width} for each")
            return Rows(flat, width, base)
        if given and not hasattr(given[0], "__len__"):
            given = [tuple(row) for row in given]
        sizes = array("i", map(len, given))
        flat = _numbers(code, itertools.chain.from_iterable(given))
    except (TypeError, OverflowError):
        raise ValueError(_wrong(given, label, width)) from None
    found = set(sizes)
    if len(found) == 1 and width:
        return _narrowed(Rows(flat, found.pop(), base), label, width)
    if width and found:
        raise ValueError(_wrong(given, label, width))
    return Rows(flat, sizes, base)


def polygons(given: Any) -> Polygons:
    """[[point, point, point, ...], ...] as Polygons."""
    if isinstance(given, Polygons):
        return given
    try:
        faces = json.loads(given) if isinstance(given, str) else given if isinstance(given, (list, tuple)) else list(given)
        points = rows(list(itertools.chain.from_iterable(faces)), "points", 3)
        sizes = array("i", map(len, faces))
        if len(points) != sum(sizes):
            raise TypeError("numbers where points belong")
    except (TypeError, ValueError) as exc:
        raise ValueError("without faces, vertices is a list of polygons, each a list of [x, y, z] points"
                         + (f": {exc}" if str(exc).startswith("points[") else "")) from None
    return Polygons(points, sizes)


def _narrowed(table: Rows, label: str, width: int) -> Rows:
    if not width or table.sizes == width:
        if not width:
            table.sizes = array("i", [table.sizes]) * len(table)
        return table
    if width == 2 and table.sizes == 3:
        flat = array("d", bytes(16 * len(table)))
        flat[0::2], flat[1::2] = table.values[0::3], table.values[1::3]
        return Rows(flat, 2, table.base)
    raise ValueError(f"{label}[0] must be {width} numbers, not {table.sizes}")


def _wrong(given: Any, label: str, width: int) -> str:
    """Which row is no row of numbers."""
    wanted = f"{width} finite numbers" if width else "a list of whole vertex numbers"
    for index, row in enumerate(given):
        try:
            values = list(row)
            good = all(isinstance(value, (int, float)) and (width or value == int(value)) for value in values)
        except (TypeError, ValueError, OverflowError):
            good, values = False, []
        if not good or width and len(values) not in ((width, 3) if width == 2 else (width,)):
            return f"{label}[{index}] must be {wanted}, not {str(row)[:60]}"
    return f"{label} must be a list of {wanted}"


class Shared:
    """Arrays in one named block of shared memory, there for the length of a with statement."""

    def __init__(self, arrays: dict[str, array]) -> None:
        self.places: dict[str, list[int]] = {}
        size = 0
        for key, values in sorted(arrays.items(), key=lambda item: -item[1].itemsize):  # doubles first: aligned
            self.places[key] = [size, len(values)]
            size += len(values) * values.itemsize
        self.name = f"mcp-block-{uuid.uuid4().hex}"
        self._memory = mmap.mmap(-1, max(size, 1), tagname=self.name)
        for key, (start, count) in self.places.items():
            if count:
                self._memory[start:start + count * arrays[key].itemsize] = memoryview(arrays[key]).cast("B")

    def __enter__(self) -> "Shared":
        return self

    def __exit__(self, *_: Any) -> None:
        self._memory.close()
