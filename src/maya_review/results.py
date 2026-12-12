"""Bounded local queries on immutable JSON results, independent of the Maya thread."""

import json
import re
import tempfile
from itertools import chain, islice
from pathlib import Path

from . import artifacts

PREFIX = "maya-mcp-result-"
_MISSING = object()
_PAGE_CHARS = 4096


def spill(text):
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", prefix=PREFIX, suffix=".json", delete=False,
    ) as handle:
        handle.write(text)
        return handle.name


def key_for(path):
    return Path(path).stem.removeprefix(PREFIX)


def save(data):
    """Opt into a local handle even when a result would fit inline."""
    text = json.dumps({"ok": True, "result": data}, allow_nan=False, separators=(",", ":"))
    summary = {"result_id": key_for(spill(text))}
    if isinstance(data, (list, dict, str)):
        summary["count"] = len(data)
    return summary


def _load(key):
    if not isinstance(key, str):
        raise TypeError("Result IDs must be strings")
    if key.startswith("rig:"):
        return artifacts.load_json("rig", key[4:])
    if key.startswith("job:"):
        folder = artifacts.directory("job", key[4:])
        status = artifacts.read(folder / "status.json")
        if status["state"] != "completed":
            raise ValueError(f"Job is {status['state']}. Query its status with job alone.")
        if artifacts.read(folder / "request.json")["operation"] != "execute_python":
            raise ValueError("Use job alone for image or video output")
        response = status["response"]
        if "output_file" not in response:
            return response["result"]
        key = key_for(response["output_file"])
    if not re.fullmatch(artifacts.KEY_PATTERN, key):
        raise ValueError("Use a result ID, rig:<report_id> or job:<name>")
    path = Path(tempfile.gettempdir()) / f"{PREFIX}{key}.json"
    if path.is_symlink():
        raise ValueError("Expected a regular result file")
    response = artifacts.read(path)
    return response["result"] if response["ok"] else response


def _at(value, path):
    for part in path:
        field = isinstance(value, dict) and isinstance(part, str) and part in value
        index = isinstance(value, list) and type(part) is int and 0 <= part < len(value)
        if not (field or index):
            raise ValueError(f"Missing field or invalid index: {part!r}")
        value = value[part]
    return value


def _project(value, fields):
    if value is _MISSING or not fields:
        return value
    if not isinstance(value, dict):
        raise TypeError("fields requires object rows")
    return {k: value[k] for k in fields if k in value}


def _rows(data, previous, match, fields):
    mapping = isinstance(data, dict)
    if mapping:
        keys = data if previous is None else chain(data, (k for k in previous if k not in data))
    else:
        keys = range(max(len(data), len(previous) if previous is not None else 0))

    def item(source, key):
        if mapping:
            return _project(source.get(key, _MISSING), fields)
        return _project(source[key] if key < len(source) else _MISSING, fields)

    for key in keys:
        if match and mapping and match not in key.casefold():
            continue
        new = item(data, key)
        if previous is None:
            row = {"value": new}
        else:
            old = item(previous, key)
            # Python equates True with 1 even inside a dict. Preserve JSON types
            # while ignoring the insertion order of object fields.
            if old == new and json.dumps(old, sort_keys=True) == json.dumps(new, sort_keys=True):
                continue
            row = {}
            if old is not _MISSING:
                row["before"] = old
            if new is not _MISSING:
                row["after"] = new
        if match and not mapping and not any(
            match in json.dumps(value, ensure_ascii=False).casefold() for value in row.values()
        ):
            continue
        yield {"key": key, **row}


def read(key, *, path=(), match=None, fields=(), offset=0, limit=8, compare=None):
    """Page a historical result. List keys are original indices, even after filtering."""
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("Expected nonnegative offset and limit between 1 and 50")
    if not isinstance(path, (tuple, list)) or not isinstance(fields, (tuple, list)):
        raise TypeError("path and fields must be arrays")
    if not all(isinstance(field, str) for field in fields):
        raise TypeError("fields must contain string keys")
    if match is not None and not isinstance(match, str):
        raise TypeError("match must be a substring")
    data = _at(_load(key), path)
    previous = _at(_load(compare), path) if compare is not None else None
    if compare is not None and type(previous) is not type(data):
        raise TypeError("Comparison requires the same type at the selected path")
    if not isinstance(data, (dict, list)):
        if fields or match or compare is not None:
            raise ValueError("Filtering and comparison require an object or array")
        if isinstance(data, str):
            end = offset + _PAGE_CHARS
            page = {"value": data[offset:end]}
            if end < len(data):
                page["next"] = end
            return page
        return {"value": data}

    page = {"count": len(data), "rows": []}
    remaining = _PAGE_CHARS
    rows = _rows(data, previous, match.casefold() if match else None, fields)
    for row in islice(rows, offset, None):
        size = len(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
        if size > _PAGE_CHARS:
            row = {"key": row["key"], "omitted": {
                name: len(value) for name, value in row.items()
                if name != "key" and isinstance(value, (str, list, dict))
            }}
            size = len(json.dumps(row))
            if size > _PAGE_CHARS:
                raise ValueError("Row key exceeds page budget")
        if len(page["rows"]) == limit or size > remaining:
            page["next"] = offset + len(page["rows"])
            break
        remaining -= size
        page["rows"].append(row)
    return page
