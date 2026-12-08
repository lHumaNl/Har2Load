"""Summarize an existing UTF-8 comma-delimited JTL. No JMeter, network or file writes."""

import csv
import hashlib
import io
import json
import re
import stat
import sys
from collections import Counter
from pathlib import Path
from typing import BinaryIO, TextIO

_RECORD_LIMIT = 128 * 1024
_FILE_LIMIT = 64 * 1024 * 1024


class _BoundedInput(io.RawIOBase):
    """Enforce the byte budget on reads, even if a writer appends after stat."""

    def __init__(self, source: BinaryIO, budget: int) -> None:
        super().__init__()
        self.source = source
        self.remaining = budget

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: bytearray) -> int:
        data = self.source.read(min(len(buffer), self.remaining + 1))
        if len(data) > self.remaining:
            raise ValueError
        buffer[:len(data)] = data
        self.remaining -= len(data)
        return len(data)


class _Lines:
    def __init__(self, stream: TextIO) -> None:
        self.stream = stream
        self.remaining = _RECORD_LIMIT

    def __iter__(self) -> "_Lines":
        return self

    def __next__(self) -> str:
        line = self.stream.readline(self.remaining + 1)
        if not line:
            raise StopIteration
        self.remaining -= len(line)
        if self.remaining < 0:
            raise ValueError
        return line


def summary(path: Path) -> dict[str, object]:
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > _FILE_LIMIT:
        raise ValueError
    counts: Counter[str] = Counter()
    first = None
    failed = total = 0
    with (path.open("rb") as source,
          io.TextIOWrapper(io.BufferedReader(_BoundedInput(source, _FILE_LIMIT)),
                           encoding="utf-8-sig", newline="") as stream):
        lines = _Lines(stream)
        reader = csv.reader(lines, strict=True)
        header = next(reader, [])
        required = {"label", "responseCode", "success"}
        if len(set(header)) != len(header) or not required <= set(header):
            raise ValueError
        label, code, success = (header.index(k) for k in ("label", "responseCode", "success"))
        while True:
            lines.remaining = _RECORD_LIMIT
            row = next(reader, None)
            if row is None:
                break
            if len(row) != len(header) or row[success].lower() not in ("true", "false"):
                raise ValueError
            total += 1
            status = row[code] if re.fullmatch(r"[1-5][0-9]{2}", row[code]) else "other"
            counts[status] += 1
            if row[success].lower() == "false":
                failed += 1
                if first is None:
                    first = {"record": total, "response_code": status, "label_sha256":
                             hashlib.sha256(row[label].encode("utf-8")).hexdigest()}
    return {"status": "ok" if total else "no_samples", "total": total, "failed": failed,
            "response_codes": dict(sorted(counts.items())), "first_failure": first}


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("Usage: python jtl_summary.py FILE.jtl", file=sys.stderr)
        return 2
    try:
        result = summary(Path(argv[0]))
    except (OSError, ValueError, csv.Error):
        print('{"status":"error","code":"JTL_UNREADABLE_OR_UNSUPPORTED"}')
        return 2
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
