import json
import numpy as np

JSONDecodeError = json.JSONDecodeError


class JSONEncodeError(TypeError):
    pass


OPT_SERIALIZE_NUMPY = 1 << 0
OPT_NON_STR_KEYS = 1 << 1
OPT_INDENT_2 = 1 << 2
OPT_SORT_KEYS = 1 << 3
OPT_NAIVE_UTC = 1 << 4
OPT_OMIT_MICROSECONDS = 1 << 5
OPT_UTC_Z = 1 << 6
OPT_PASSTHROUGH_DATACLASS = 1 << 7
OPT_PASSTHROUGH_DATETIME = 1 << 8
OPT_PASSTHROUGH_SUBCLASS = 1 << 9
OPT_SERIALIZE_DATACLASS = 1 << 10
OPT_SERIALIZE_UUID = 1 << 11
OPT_APPEND_NEWLINE = 1 << 12
OPT_STRICT_INTEGER = 1 << 13


def loads(obj):
    if isinstance(obj, (bytes, bytearray, memoryview)):
        obj = bytes(obj).decode("utf-8")
    return json.loads(obj)


def dumps(obj, default=None, option=0):
    def _default(o):
        if isinstance(o, np.ndarray):
            return o.tolist()
        if isinstance(o, np.generic):
            return o.item()
        if default is not None:
            return default(o)
        raise JSONEncodeError(f"Type is not JSON serializable: {type(o)}")

    indent = 2 if (option & OPT_INDENT_2) else None
    sort_keys = bool(option & OPT_SORT_KEYS)
    s = json.dumps(obj, default=_default, indent=indent, sort_keys=sort_keys, ensure_ascii=False)
    if option & OPT_APPEND_NEWLINE:
        s += "\n"
    return s.encode("utf-8")
