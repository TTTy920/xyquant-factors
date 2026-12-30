"""Bounded JSON I/O for the Quant Lab report schema."""

from __future__ import annotations

import codecs
from contextlib import closing
import hashlib
import json
import math
import os
import re

REPORT_DIGEST_FILE = ".quant-lab-report.sha256"
MAX_REPORT_BYTES = 512 * 1024 * 1024
MAX_ELEMENT_BYTES = 2 * 1024 * 1024
LIMIT_CODE = "artifact_size_limit_exceeded"
LIMIT_MESSAGE = "JSON 产物超出资源上限，请缩小日期或期限范围后重试"
_CHUNK = 64 * 1024
_SPACE = re.compile(r"[ \t\r\n]*")
_END = re.compile(r"[ \t\r\n,:}\]]")
_NUMBER_TAIL = re.compile(r"(?:\.[0-9]*(?:[eE][+-]?[0-9]*)?|[eE][+-]?[0-9]*)\Z")


class ArtifactSizeLimitExceeded(ValueError):
    """A total or element resource budget was exhausted."""

    def __init__(self, limit):
        super().__init__(f"{LIMIT_CODE}: {LIMIT_MESSAGE} ({limit})")


def guard_string_length(value):
    """Reject an oversized scalar before parsing or escaping its contents."""
    if len(value) > MAX_ELEMENT_BYTES:
        raise ArtifactSizeLimitExceeded("element_bytes")


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def reject_non_finite(token):
    raise ValueError(f"non_finite_json_constant:{token}")


def finite_float(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non_finite_json_number")
    return value


class _Reader:
    """Keep at most one undecoded value plus bounded read-ahead."""

    def __init__(self, stream):
        self.stream = stream
        self.buffer = ""
        self.position = 0
        self.total = 0
        self.eof = False
        self.utf8 = codecs.getincrementaldecoder("utf-8-sig")()
        self.sha256 = hashlib.sha256()
        self.decoder = json.JSONDecoder(
            object_pairs_hook=reject_duplicate_keys,
            parse_constant=reject_non_finite,
            parse_float=finite_float,
        )

    def _refill(self):
        if self.eof:
            return
        chunk = self.stream.read(min(_CHUNK, MAX_REPORT_BYTES - self.total + 1))
        self.total += len(chunk)
        if self.total > MAX_REPORT_BYTES:
            raise ArtifactSizeLimitExceeded("total_bytes")
        self.sha256.update(chunk)
        self.eof = not chunk
        self.buffer = self.buffer[self.position:] + self.utf8.decode(chunk, final=self.eof)
        self.position = 0

    def peek(self):
        while True:
            self.position = _SPACE.match(self.buffer, self.position).end()
            if self.position < len(self.buffer):
                return self.buffer[self.position]
            if self.eof:
                return ""
            self._refill()

    def take(self, token):
        if self.peek() != token:
            raise ValueError("invalid_or_truncated_json")
        self.position += 1

    def value(self):
        if not self.peek():
            raise ValueError("invalid_or_truncated_json")
        while True:
            start = self.position
            try:
                value, end = self.decoder.raw_decode(self.buffer, start)
            except json.JSONDecodeError as exc:
                if self.eof or not self._incomplete(exc):
                    raise
            else:
                # A numeric prefix can be valid at the end of a buffer, or
                # before a partial decimal/exponent token. Wait for its boundary.
                if (end < len(self.buffer) and _END.match(self.buffer, end)) or self.eof:
                    if end - start > MAX_ELEMENT_BYTES // 4 and _utf8_size(self.buffer[start:end]) > MAX_ELEMENT_BYTES:
                        raise ArtifactSizeLimitExceeded("element_bytes")
                    self.position = end
                    return value
                if end < len(self.buffer) and not (
                    type(value) in (int, float) and _NUMBER_TAIL.fullmatch(self.buffer, end)
                ):
                    raise ValueError("invalid_json_delimiter")
            if _utf8_size(self.buffer[start:]) > MAX_ELEMENT_BYTES:
                raise ArtifactSizeLimitExceeded("element_bytes")
            self._refill()

    def _incomplete(self, exc):
        if exc.pos >= len(self.buffer) or exc.msg == "Unterminated string starting at":
            return True
        tail = self.buffer[exc.pos:]
        if exc.msg == "Invalid \\uXXXX escape":
            # CPython's scanner requires a byte after all four hex digits.
            return len(tail) <= 5 and re.fullmatch(r"u[0-9a-fA-F]*", tail) is not None
        if exc.msg == "Expecting value":
            return any(token.startswith(tail) for token in ("null", "true", "false", "NaN", "Infinity", "-Infinity", "-"))
        if exc.msg == "Expecting ',' delimiter":
            return _NUMBER_TAIL.fullmatch(tail) is not None
        return False

    def object_keys(self):
        self.take("{")
        if self.peek() == "}":
            self.take("}")
            return
        seen = set()
        key_bytes = 0
        while True:
            if self.peek() != '"':
                raise ValueError("invalid_json_object_key")
            # A colon is a valid delimiter for keys.
            key = self.value()
            self.take(":")
            if key in seen:
                raise ValueError("duplicate_json_key")
            seen.add(key)
            key_bytes += _utf8_size(key) + 2
            if key_bytes > MAX_ELEMENT_BYTES:
                raise ArtifactSizeLimitExceeded("object_keys")
            yield key
            if self.peek() == "}":
                self.take("}")
                return
            self.take(",")

    def array_matches(self, expected, read_item):
        self.take("[")
        compare = isinstance(expected, list)
        matches = compare
        count = 0
        if self.peek() != "]":
            while True:
                expected_item = expected[count] if compare and count < len(expected) else None
                matches = read_item(expected_item) and matches
                count += 1
                if self.peek() == "]":
                    break
                self.take(",")
        self.take("]")
        return matches and count == len(expected)

    def table_matches(self, expected):
        if self.peek() != "{":
            return self.value() == expected
        compare = isinstance(expected, dict)
        matches = compare
        count = 0
        for key in self.object_keys():
            target = expected.get(key) if compare else None
            equal = (
                self.array_matches(target, lambda row: self.value() == row)
                if key == "rows" and self.peek() == "["
                else self.value() == target
            )
            matches = matches and key in expected and equal
            count += 1
        return matches and count == len(expected)


def _utf8_size(value):
    return len(value) if value.isascii() else len(value.encode("utf-8", errors="surrogatepass"))


def read_report_json(stream, expected_metadata):
    """Validate every value, returning only metadata needed by the caller."""
    reader = _Reader(stream)
    embedded_run_id = execution_status_run_id = None
    mismatches = []
    is_object = reader.peek() == "{"
    if is_object:
        for key in reader.object_keys():
            if key == "tables" and reader.peek() == "[":
                matches = reader.array_matches(expected_metadata.get(key), reader.table_matches)
            else:
                value = reader.value()
                if key == "run_id":
                    embedded_run_id = value
                elif key == "execution_status" and isinstance(value, dict):
                    execution_status_run_id = value.get("run_id")
                matches = value == expected_metadata.get(key)
            if key in expected_metadata and not matches:
                mismatches.append(key)
    else:
        reader.value()
    if reader.peek():
        raise ValueError("extra_json_data")
    if embedded_run_id is None:
        embedded_run_id = execution_status_run_id
    return reader.sha256.hexdigest(), is_object, embedded_run_id, mismatches


_ENCODER = json.JSONEncoder(ensure_ascii=False, allow_nan=False, indent=2)
_ROW_OPEN = os.linesep + " " * 10
_ROW_CLOSE = os.linesep + " " * 8
_FLAT_ROW_ENCODER = json.JSONEncoder(
    ensure_ascii=False, allow_nan=False, separators=("," + _ROW_OPEN, ": "),
)


def _encode(value, depth):
    padding = "  " * depth
    total = 0
    for chunk in _ENCODER.iterencode(value):
        if len(chunk) > MAX_ELEMENT_BYTES:
            raise ArtifactSizeLimitExceeded("element_bytes")
        block = chunk.replace("\n", "\n" + padding).replace("\n", os.linesep).encode("utf-8")
        total += len(block)
        if total > MAX_ELEMENT_BYTES:
            raise ArtifactSizeLimitExceeded("element_bytes")
        yield block


def _encode_row(row):
    # Bound the fast encoder's worst-case per-row allocation before it runs.
    # Each short string can expand by up to six bytes per code point.
    if row and len(row) <= 128 and all(
        value is None or type(value) in (float, bool)
        or (type(value) is int and value.bit_length() <= 64)
        or (type(value) is str and len(value) <= 1024)
        for value in row
    ):
        body = _FLAT_ROW_ENCODER.encode(row)
        block = ("[" + _ROW_OPEN + body[1:-1] + _ROW_CLOSE + "]").encode("utf-8")
        if len(block) > MAX_ELEMENT_BYTES:
            raise ArtifactSizeLimitExceeded("element_bytes")
        return block
    return b"".join(_encode(row, 4))


class ReportRows:
    """Re-iterable, staged row projection shared by JSON, CSV, HTML and XLSX."""

    def __init__(self, path, rows, budget):
        self.path = path
        self.missing_cells = 0
        self.xlsx_last_row = 1  # Worksheet row 1 is the header.
        with path.open("wb") as stream:
            for index, row in enumerate(rows, 2):
                block = _encode_row(row)
                budget.add(len(block))
                stream.write(len(block).to_bytes(4, "little"))
                stream.write(block)
                self.missing_cells += sum(value is None for value in row)
                if any(value is not None and value != "" for value in row):
                    self.xlsx_last_row = index

    def encoded_rows(self):
        with self.path.open("rb") as stream:
            while header := stream.read(4):
                yield stream.read(int.from_bytes(header, "little"))

    def __iter__(self):
        return (json.loads(block) for block in self.encoded_rows())


class ReportBudget:
    def __init__(self):
        self.size = 0

    def add(self, count):
        self.size += count
        if self.size > MAX_REPORT_BYTES:
            raise ArtifactSizeLimitExceeded("total_bytes")


def _line(content):
    return content + os.linesep.encode("ascii")


def _object_blocks(data, depth):
    yield b"{"
    if data:
        yield _line(b"")
    for index, (key, value) in enumerate(data.items()):
        if index:
            yield _line(b",")
        yield b"  " * (depth + 1)
        yield from _encode(key, depth + 1)
        yield b": "
        if depth == 0 and key == "tables":
            yield from _array_blocks((_object_blocks(table, 2) for table in value), 1)
        elif isinstance(value, ReportRows):
            yield from _array_blocks(((row,) for row in value.encoded_rows()), depth + 1)
        else:
            yield from _encode(value, depth + 1)
    if data:
        yield _line(b"")
        yield b"  " * depth
    yield b"}"


def _array_blocks(items, depth):
    yield b"["
    seen = False
    for item in items:
        yield _line(b"," if seen else b"")
        yield b"  " * (depth + 1)
        yield from item
        seen = True
    if seen:
        yield _line(b"")
        yield b"  " * depth
    yield b"]"


def write_report_json(directory, data):
    """Write the original pretty JSON and stage the digest of its actual bytes."""
    digest = hashlib.sha256()
    budget = ReportBudget()
    buffer = bytearray()
    with (directory / "report.json").open("wb") as stream, closing(_object_blocks(data, 0)) as blocks:
        for block in blocks:
            budget.add(len(block))
            buffer.extend(block)
            if len(buffer) >= _CHUNK:
                stream.write(buffer)
                digest.update(buffer)
                buffer.clear()
        buffer.extend(_line(b""))
        budget.add(len(os.linesep))
        stream.write(buffer)
        digest.update(buffer)
    (directory / REPORT_DIGEST_FILE).write_bytes(digest.hexdigest().encode("ascii") + b"\n")
