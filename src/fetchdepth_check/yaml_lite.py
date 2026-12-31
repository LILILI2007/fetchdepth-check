"""A small, dependency-free YAML subset parser for GitHub Actions workflows.

Supported constructs (what .github/workflows files actually use):

* block mappings and block sequences, including the "sequence at the same
  indent as its key" style that ``steps:`` blocks use;
* plain, single-quoted and double-quoted scalars;
* literal (``|``) and folded (``>``) block scalars with chomping indicators
  (``|-``, ``|+``, ``>-``, ``>+``) and optional explicit indentation digits;
* single-line flow sequences ``[a, b]`` and flow mappings ``{a: b}``;
* comments (full-line and trailing ``# ...``) and a leading ``---`` marker;
* plain scalars continued on more-indented lines (folded with spaces).

Deliberately rejected with :class:`YamlError` instead of guessed at:

* anchors/aliases (``&name`` / ``*name`` / ``<<: *name``);
* tags (``!!str``) and multiple documents;
* tabs used for indentation;
* multi-line quoted scalars and multi-line flow collections.

Every node remembers the 1-based line number it started on so findings can
point at the exact step.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterator, Optional


class YamlError(ValueError):
    """Raised when the input uses a construct outside the supported subset."""

    def __init__(self, message: str, line: int) -> None:
        super().__init__(f"line {line}: {message}")
        self.message = message
        self.line = line


@dataclass
class Node:
    """A parsed YAML node: ``kind`` is ``map``, ``seq`` or ``scalar``."""

    kind: str
    value: Any
    line: int = 1
    # populated for mapping nodes: key -> key line (for diagnostics)
    key_lines: dict[str, int] = field(default_factory=dict)

    # -- mapping helpers ---------------------------------------------------
    def get(self, key: str) -> Optional["Node"]:
        if self.kind != "map":
            return None
        return self.value.get(key)

    def get_str(self, key: str, default: str = "") -> str:
        node = self.get(key)
        if node is None or node.kind != "scalar" or node.value is None:
            return default
        return str(node.value)

    def has(self, key: str) -> bool:
        return self.kind == "map" and key in self.value

    def keys(self) -> list[str]:
        if self.kind != "map":
            return []
        return list(self.value.keys())

    def items(self) -> Iterator[tuple[str, "Node"]]:
        if self.kind != "map":
            return iter(())
        return iter(self.value.items())

    def line_of(self, key: str) -> int:
        return self.key_lines.get(key, self.line)

    # -- sequence helpers --------------------------------------------------
    def seq(self) -> list["Node"]:
        if self.kind != "seq":
            return []
        return self.value

    def as_str(self) -> str:
        if self.kind == "scalar" and self.value is not None:
            return str(self.value)
        return ""

    def is_null(self) -> bool:
        return self.kind == "scalar" and (self.value is None or self.value == "")

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Node({self.kind!r}, {self.value!r}, line={self.line})"


_BLOCK_HEADER_RE = re.compile(r"^([|>])([+-]?)(\d?)([+-]?)\s*(?:#.*)?$")
_TRUE_NULLS = {"null", "Null", "NULL", "~"}


class _Parser:
    def __init__(self, source: str) -> None:
        text = source.replace("\r\n", "\n").replace("\r", "\n")
        self.lines: list[str] = text.split("\n")
        self.n = len(self.lines)

    # -- line helpers ------------------------------------------------------
    def _info(self, i: int) -> Optional[tuple[int, str]]:
        """Return (indent, stripped content) or None for blank/comment lines."""
        raw = self.lines[i]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            return None
        if stripped == "---" and not raw.startswith((" ", "\t")):
            return None
        if stripped == "..." and not raw.startswith((" ", "\t")):
            return None
        indent = len(raw) - len(raw.lstrip(" \t"))
        if "\t" in raw[:indent]:
            raise YamlError("tab used for indentation; use spaces", i + 1)
        return indent, stripped

    def _skip(self, i: int) -> int:
        """Index of the next content line at or after i (or self.n)."""
        while i < self.n:
            raw = self.lines[i]
            if raw.strip() == "..." and not raw.startswith((" ", "\t")):
                return self.n
            if self._info(i) is not None:
                return i
            i += 1
        return i

    # -- entry point -------------------------------------------------------
    def parse(self) -> Node:
        i = self._skip(0)
        if i >= self.n:
            return Node("map", {}, 1, {})
        indent, _ = self._info(i)  # type: ignore[misc]
        node, i = self._parse_block(i, indent)
        j = self._skip(i)
        if j < self.n:
            raise YamlError("unexpected content after the document root", j + 1)
        return node

    def _parse_block(self, i: int, indent: int) -> tuple[Node, int]:
        info = self._info(i)
        if info is None:
            return Node("scalar", "", i + 1), i + 1
        _, content = info
        if content == "-" or content.startswith("- "):
            return self._parse_seq(i, indent)
        return self._parse_map(i, indent)

    # -- mappings ----------------------------------------------------------
    def _parse_map(self, i: int, indent: int) -> tuple[Node, int]:
        start_line = i + 1
        items: dict[str, Node] = {}
        key_lines: dict[str, int] = {}
        while True:
            i = self._skip(i)
            if i >= self.n:
                break
            info = self._info(i)
            if info is None:  # pragma: no cover - _skip guarantees content
                break
            ind, content = info
            if ind < indent:
                break
            if ind > indent:
                raise YamlError("unexpected indentation inside a mapping", i + 1)
            if content == "-" or content.startswith("- "):
                break
            lineno = i + 1
            key, rest = self._split_key(content, lineno)
            if key in items:
                raise YamlError(f"duplicate key '{key}'", lineno)
            value, nxt = self._parse_value(rest, i, indent, lineno)
            items[key] = value
            key_lines[key] = lineno
            i = nxt
        return Node("map", items, start_line, key_lines), i

    def _split_key(self, content: str, lineno: int) -> tuple[str, str]:
        if content[0] in "\"'":
            q = content[0]
            j = 1
            while j < len(content):
                ch = content[j]
                if q == "'" and ch == "'":
                    if j + 1 < len(content) and content[j + 1] == "'":
                        j += 2
                        continue
                    break
                if q == '"' and ch == "\\":
                    j += 2
                    continue
                if ch == q:
                    break
                j += 1
            if j >= len(content):
                raise YamlError("unterminated quoted key", lineno)
            raw_key = content[: j + 1]
            rest = content[j + 1 :].lstrip()
            if not rest.startswith(":"):
                raise YamlError("expected ':' after mapping key", lineno)
            return self._unquote(raw_key, lineno), rest[1:].strip()
        pos = 0
        while True:
            k = content.find(":", pos)
            if k == -1:
                break
            if k + 1 == len(content) or content[k + 1] in " \t":
                key = content[:k].strip()
                if not key:
                    raise YamlError("empty mapping key", lineno)
                return key, content[k + 1 :].strip()
            pos = k + 1
        raise YamlError("expected 'key: value' or 'key:'", lineno)

    # -- values ------------------------------------------------------------
    def _parse_value(self, rest: str, line_idx: int, parent_indent: int, lineno: int) -> tuple[Node, int]:
        if rest == "" or rest.startswith("#"):
            j = self._skip(line_idx + 1)
            if j < self.n:
                info = self._info(j)
                if info is not None:
                    ind, content = info
                    if ind > parent_indent:
                        return self._parse_block(j, ind)
                    if ind == parent_indent and (content == "-" or content.startswith("- ")):
                        return self._parse_seq(j, ind)
            return Node("scalar", "", lineno), line_idx + 1

        first = rest[0]
        if first in "&*":
            raise YamlError("anchors and aliases are not supported", lineno)
        if first == "!":
            raise YamlError("YAML tags are not supported", lineno)

        block = _BLOCK_HEADER_RE.match(rest)
        if block:
            return self._parse_block_scalar(block, line_idx, parent_indent, lineno)

        if first in "\"'":
            text, remainder = self._read_quoted(rest, lineno)
            if remainder.strip() and not remainder.strip().startswith("#"):
                raise YamlError("unexpected text after quoted scalar", lineno)
            return Node("scalar", text, lineno), line_idx + 1

        if first in "[{":
            value, remainder = _parse_flow(rest, 0, lineno)
            if remainder.strip() and not remainder.strip().startswith("#"):
                raise YamlError("unexpected text after flow collection", lineno)
            return _to_node(value, lineno, {}), line_idx + 1

        # plain scalar, possibly continued on more-indented lines
        parts = [self._strip_plain_comment(rest)]
        j = line_idx + 1
        blank_seen = False
        while j < self.n:
            raw = self.lines[j]
            if not raw.strip():
                blank_seen = True
                j += 1
                continue
            info = self._info(j)
            if info is None:
                j += 1
                continue
            ind, content = info
            if ind <= parent_indent or blank_seen:
                break
            if content == "-" or content.startswith("- "):
                break
            try:
                self._split_key(content, j + 1)
            except YamlError:
                parts.append(self._strip_plain_comment(content))
                j += 1
                continue
            break
        text = " ".join(p for p in parts if p != "")
        return Node("scalar", text, lineno), j

    @staticmethod
    def _strip_plain_comment(text: str) -> str:
        # '#' starts a comment only when preceded by whitespace
        for idx, ch in enumerate(text):
            if ch == "#" and (idx == 0 or text[idx - 1] in " \t"):
                return text[:idx].rstrip()
        return text.rstrip()

    def _read_quoted(self, text: str, lineno: int) -> tuple[str, str]:
        q = text[0]
        j = 1
        while j < len(text):
            ch = text[j]
            if q == "'" and ch == "'":
                if j + 1 < len(text) and text[j + 1] == "'":
                    j += 2
                    continue
                return self._unquote(text[: j + 1], lineno), text[j + 1 :]
            if q == '"' and ch == "\\":
                j += 2
                continue
            if ch == q:
                return self._unquote(text[: j + 1], lineno), text[j + 1 :]
            j += 1
        raise YamlError("multi-line or unterminated quoted scalar", lineno)

    def _unquote(self, raw: str, lineno: int) -> str:
        if raw.startswith("'"):
            if len(raw) < 2 or not raw.endswith("'"):
                raise YamlError("unterminated single-quoted scalar", lineno)
            return raw[1:-1].replace("''", "'")
        if raw.startswith('"'):
            if len(raw) < 2 or not raw.endswith('"'):
                raise YamlError("unterminated double-quoted scalar", lineno)
            return _unescape_double(raw[1:-1])
        return raw

    def _parse_block_scalar(
        self, header: re.Match, line_idx: int, parent_indent: int, lineno: int
    ) -> tuple[Node, int]:
        style = header.group(1)
        chomp = header.group(2) or header.group(4) or ""
        explicit = header.group(3)
        j = line_idx + 1
        collected: list[tuple[int, str]] = []
        block_indent: Optional[int] = (parent_indent + int(explicit)) if explicit else None
        while j < self.n:
            raw = self.lines[j]
            if not raw.strip():
                collected.append((-1, raw))
                j += 1
                continue
            ind = len(raw) - len(raw.lstrip(" "))
            if block_indent is None:
                if ind <= parent_indent:
                    break
                block_indent = ind
            if ind < block_indent:
                break
            collected.append((ind, raw))
            j += 1
        # drop trailing blank lines from the body (chomping decides how many stay)
        trailing = 0
        while collected and collected[-1][0] == -1:
            collected.pop()
            trailing += 1
        if block_indent is None:
            block_indent = parent_indent + 1
        body_lines: list[str] = []
        for ind, raw in collected:
            if ind == -1:
                body_lines.append("")
            else:
                body_lines.append(raw[block_indent:] if len(raw) > block_indent else "")
        if style == "|":
            text = "\n".join(body_lines)
        else:
            text = _fold(body_lines)
        if chomp == "-":
            pass
        elif chomp == "+":
            if body_lines:
                text += "\n" + ("\n" * trailing)
            else:
                text += "\n" * trailing
        else:
            if body_lines:
                text += "\n"
        return Node("scalar", text, lineno), j

    # -- sequences ---------------------------------------------------------
    def _parse_seq(self, i: int, indent: int) -> tuple[Node, int]:
        start_line = i + 1
        items: list[Node] = []
        while True:
            i = self._skip(i)
            if i >= self.n:
                break
            info = self._info(i)
            if info is None:  # pragma: no cover
                break
            ind, content = info
            if ind < indent:
                break
            if ind > indent:
                raise YamlError("unexpected indentation inside a sequence", i + 1)
            if not (content == "-" or content.startswith("- ")):
                break
            lineno = i + 1
            raw = self.lines[i]
            dash_pos = raw.index("-", ind)
            after = raw[dash_pos + 1 :]
            rest = after.lstrip(" ")
            if rest == "" or rest.startswith("#"):
                j = self._skip(i + 1)
                if j < self.n:
                    nxt = self._info(j)
                    if nxt is not None and nxt[0] > indent:
                        node, i = self._parse_block(j, nxt[0])
                        items.append(node)
                        continue
                items.append(Node("scalar", "", lineno))
                i = i + 1
                continue
            col = dash_pos + 1 + (len(after) - len(rest))
            if rest[0] in "&*!":
                raise YamlError("anchors, aliases and tags are not supported", lineno)
            block = _BLOCK_HEADER_RE.match(rest)
            if block:
                node, i = self._parse_block_scalar(block, i, indent, lineno)
                items.append(node)
                continue
            if rest[0] in "\"'":
                text, remainder = self._read_quoted(rest, lineno)
                rem = remainder.strip()
                if rem and not rem.startswith("#"):
                    raise YamlError("unexpected text after quoted scalar", lineno)
                items.append(Node("scalar", text, lineno))
                i = i + 1
                continue
            if rest[0] in "[{":
                value, remainder = _parse_flow(rest, 0, lineno)
                rem = remainder.strip()
                if rem and not rem.startswith("#"):
                    raise YamlError("unexpected text after flow collection", lineno)
                items.append(_to_node(value, lineno, {}))
                i = i + 1
                continue
            # "- key: value" starts an inline mapping at the column of "key"
            if self._looks_like_key(rest, lineno):
                self.lines[i] = raw[:dash_pos] + " " + raw[dash_pos + 1 :]
                node, i = self._parse_map(i, col)
                items.append(node)
                continue
            # scalar sequence item, possibly continued on more-indented lines
            text = self._strip_plain_comment(rest)
            j = i + 1
            blank_seen = False
            while j < self.n:
                raw2 = self.lines[j]
                if not raw2.strip():
                    blank_seen = True
                    j += 1
                    continue
                info2 = self._info(j)
                if info2 is None:
                    j += 1
                    continue
                ind2, content2 = info2
                if ind2 <= indent or blank_seen:
                    break
                if content2 == "-" or content2.startswith("- "):
                    break
                if self._looks_like_key(content2, j + 1):
                    break
                text = (text + " " + self._strip_plain_comment(content2)).strip()
                j += 1
            items.append(Node("scalar", text, lineno))
            i = j
        return Node("seq", items, start_line), i

    def _looks_like_key(self, content: str, lineno: int) -> bool:
        if content[0] in "\"'":
            # a quoted scalar item is a key only if ':' follows the closing quote
            try:
                _, rest = self._split_key(content, lineno)
            except YamlError:
                return False
            return True
        try:
            self._split_key(content, lineno)
        except YamlError:
            return False
        return True


def _unescape_double(text: str) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    simple = {
        "0": "\0",
        "a": "\a",
        "b": "\b",
        "t": "\t",
        "\t": "\t",
        "n": "\n",
        "v": "\v",
        "f": "\f",
        "r": "\r",
        "e": "\x1b",
        " ": " ",
        '"': '"',
        "/": "/",
        "\\": "\\",
        "N": "\x85",
        "_": "\xa0",
        "L": "\u2028",
        "P": "\u2029",
    }
    while i < n:
        ch = text[i]
        if ch != "\\" or i + 1 >= n:
            out.append(ch)
            i += 1
            continue
        nxt = text[i + 1]
        if nxt in simple:
            out.append(simple[nxt])
            i += 2
        elif nxt in "xuU":
            width = {"x": 2, "u": 4, "U": 8}[nxt]
            hexpart = text[i + 2 : i + 2 + width]
            if len(hexpart) == width and all(c in "0123456789abcdefABCDEF" for c in hexpart):
                try:
                    out.append(chr(int(hexpart, 16)))
                except ValueError:  # pragma: no cover - surrogates etc.
                    out.append("\\" + nxt + hexpart)
                i += 2 + width
            else:
                out.append(ch)
                i += 1
        else:
            # unknown escape: keep it verbatim so shell snippets survive
            out.append("\\")
            out.append(nxt)
            i += 2
    return "".join(out)


def _fold(lines: list[str]) -> str:
    """Fold lines the way YAML '>' does: line breaks between non-empty lines
    become spaces, a blank line becomes a single line break."""
    out = ""
    first = True
    prev_blank = False
    for line in lines:
        if line == "":
            if not first:
                out += "\n"
            prev_blank = True
            continue
        if first:
            out = line
            first = False
        elif prev_blank:
            out += line
        else:
            out += " " + line
        prev_blank = False
    return out


# ---------------------------------------------------------------------------
# flow collections
# ---------------------------------------------------------------------------

def _to_node(value: Any, lineno: int, key_lines: dict[str, int]) -> Node:
    """Wrap a raw flow value (str/list/dict) into Node form."""
    if isinstance(value, list):
        return Node("seq", [_to_node(v, lineno, {}) for v in value], lineno)
    if isinstance(value, dict):
        return Node("map", {k: _to_node(v, lineno, {}) for k, v in value.items()}, lineno, dict(key_lines))
    return Node("scalar", value, lineno)


def _parse_flow(text: str, i: int, lineno: int) -> tuple[Any, str]:
    """Parse a single-line flow collection starting at text[i]."""
    value, j = _flow_value(text, i, lineno)
    return value, text[j:]


def _skip_ws(text: str, i: int) -> int:
    while i < len(text) and text[i] in " \t":
        i += 1
    return i


def _flow_value(text: str, i: int, lineno: int) -> tuple[Any, int]:
    i = _skip_ws(text, i)
    if i >= len(text):
        raise YamlError("unterminated flow collection", lineno)
    ch = text[i]
    if ch == "[":
        items: list[Any] = []
        i += 1
        i = _skip_ws(text, i)
        if i < len(text) and text[i] == "]":
            return items, i + 1
        while True:
            val, i = _flow_value(text, i, lineno)
            items.append(val)
            i = _skip_ws(text, i)
            if i >= len(text):
                raise YamlError("unterminated flow sequence", lineno)
            if text[i] == ",":
                i += 1
                i = _skip_ws(text, i)
                if i < len(text) and text[i] == "]":
                    return items, i + 1
                continue
            if text[i] == "]":
                return items, i + 1
            raise YamlError("expected ',' or ']' in flow sequence", lineno)
    if ch == "{":
        mapping: dict[str, Any] = {}
        i += 1
        i = _skip_ws(text, i)
        if i < len(text) and text[i] == "}":
            return mapping, i + 1
        while True:
            key, i = _flow_scalar(text, i, lineno, stop=":,}")
            i = _skip_ws(text, i)
            if i >= len(text) or text[i] != ":":
                raise YamlError("expected ':' in flow mapping", lineno)
            i += 1
            val, i = _flow_value(text, i, lineno)
            mapping[str(key)] = val
            i = _skip_ws(text, i)
            if i >= len(text):
                raise YamlError("unterminated flow mapping", lineno)
            if text[i] == ",":
                i += 1
                i = _skip_ws(text, i)
                if i < len(text) and text[i] == "}":
                    return mapping, i + 1
                continue
            if text[i] == "}":
                return mapping, i + 1
            raise YamlError("expected ',' or '}' in flow mapping", lineno)
    return _flow_scalar(text, i, lineno, stop=",]}")


def _flow_scalar(text: str, i: int, lineno: int, stop: str, node: bool = False) -> tuple[Any, int]:
    i = _skip_ws(text, i)
    if i >= len(text):
        raise YamlError("unterminated flow collection", lineno)
    ch = text[i]
    if ch in "\"'":
        q = ch
        j = i + 1
        while j < len(text):
            c = text[j]
            if q == "'" and c == "'":
                if j + 1 < len(text) and text[j + 1] == "'":
                    j += 2
                    continue
                break
            if q == '"' and c == "\\":
                j += 2
                continue
            if c == q:
                break
            j += 1
        if j >= len(text):
            raise YamlError("unterminated quoted scalar in flow collection", lineno)
        inner = text[i + 1 : j]
        val = inner.replace("''", "'") if q == "'" else _unescape_double(inner)
        return (Node("scalar", val, lineno) if node else val), j + 1
    j = i
    while j < len(text) and text[j] not in stop:
        j += 1
    raw = text[i:j].strip()
    return (Node("scalar", raw, lineno) if node else raw), j


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------

def parse(source: str) -> Node:
    """Parse a YAML subset document into a :class:`Node` tree."""
    return _Parser(source).parse()


_FALSE_WORDS = {"false", "no", "off", "0"}


def is_false_literal(expr: str) -> bool:
    """True when a GitHub Actions ``if:`` value is literally false."""
    t = (expr or "").strip()
    if t.startswith("${{") and t.endswith("}}"):
        t = t[3:-2].strip()
    if t.startswith("!") and t.endswith("!"):
        return False
    return t.lower() in _FALSE_WORDS
