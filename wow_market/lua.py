"""Minimal reader for WoW SavedVariables files (Lua assignments of literal tables). Never executes Lua."""

import re

_TOKEN = re.compile(
    r"""(?P<ws>\s+|--\[\[.*?\]\]|--[^\n]*)
      |(?P<str>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
      |(?P<num>-?(?:0[xX][0-9a-fA-F]+|(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?))
      |(?P<name>[A-Za-z_]\w*)
      |(?P<op>[{}\[\]=,;])""",
    re.X | re.S,
)
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "\n": "\n", "a": "\a", "b": "\b"}


class LuaError(ValueError):
    pass


def _unescape(s: str) -> str:
    def rep(m):
        e = m.group(1)
        return chr(int(e)) if e.isdigit() else _ESCAPES.get(e, e)

    return re.sub(r"\\(\d{1,3}|.)", rep, s[1:-1], flags=re.S)


def _tokens(text: str) -> list[tuple[str, str]]:
    out, pos = [], 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            raise LuaError(f"unexpected character {text[pos]!r} at offset {pos}")
        if m.lastgroup != "ws":
            out.append((m.lastgroup, m.group()))
        pos = m.end()
    return out


def parse_saved_variables(text: str) -> dict:
    """Return {global_name: value}. Tables become dicts, or lists when keys are exactly 1..n."""
    toks = _tokens(text)
    i = 0

    def take(kind=None, val=None):
        nonlocal i
        if i >= len(toks):
            raise LuaError("unexpected end of file")
        k, v = toks[i]
        if (kind and k != kind) or (val and v != val):
            raise LuaError(f"expected {val or kind}, got {v!r} (token {i})")
        i += 1
        return v

    def value():
        k, v = toks[i]
        if k == "op" and v == "{":
            return table()
        take()
        if k == "str":
            return _unescape(v)
        if k == "num":
            return int(v, 16) if v.lower().lstrip("-").startswith("0x") else (float(v) if any(c in v for c in ".eE") else int(v))
        if k == "name" and v in ("true", "false", "nil"):
            return {"true": True, "false": False, "nil": None}[v]
        raise LuaError(f"unexpected value {v!r} (token {i - 1})")

    def table():
        take("op", "{")
        arr, d = [], {}
        while toks[i] != ("op", "}"):
            if toks[i] == ("op", "["):
                take()
                key = value()
                take("op", "]")
                take("op", "=")
                d[key] = value()
            elif toks[i][0] == "name" and toks[i + 1] == ("op", "="):
                key = take()
                take()
                d[key] = value()
            else:
                arr.append(value())
            if toks[i][0] == "op" and toks[i][1] in ",;":
                take()
        take("op", "}")
        if not d:
            return arr
        if not arr and all(isinstance(k, int) for k in d) and sorted(d) == list(range(1, len(d) + 1)):
            return [d[k] for k in range(1, len(d) + 1)]
        d.update({n: v for n, v in enumerate(arr, 1)})
        return d

    out = {}
    while i < len(toks):
        name = take("name")
        take("op", "=")
        out[name] = value()
    return out
