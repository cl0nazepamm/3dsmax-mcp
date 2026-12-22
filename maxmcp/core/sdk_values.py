"""What sdk (_mx) calls return and raise, as tool results: for tools that use the sdk inside 3ds Max."""

from __future__ import annotations

from typing import Any


def plain_report(value: Any) -> Any:
    """An sdk report as JSON values: nodes as {name, handle}, materials and the like by name, points as lists."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(key): plain_report(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [plain_report(item) for item in value]
    name = getattr(value, "name", None)
    if type(value).__name__ == "Node" and isinstance(name, str):
        return {"name": name, "handle": value.handle}
    return name if isinstance(name, str) else str(value)


def sdk_error(sdk: Any, exc: Exception) -> dict[str, Any]:
    """An error result for what the sdk raised."""
    codes = (("Ambiguous", "AMBIGUOUS"), ("NotFound", "NOT_FOUND"), ("UnknownParam", "BAD_PARAM"), ("BadParam", "BAD_PARAM"))
    code = next((code for name, code in codes if isinstance(exc, getattr(sdk, name))), "FAILED")
    return {"status": "error", "code": code, "error": str(exc)}
