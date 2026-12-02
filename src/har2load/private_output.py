"""Publish a complete private file at a new path; no overwrite or partial final name."""

import os
import tempfile
from collections.abc import Iterable
from pathlib import Path

from har2load.domain import Har2LoadError


def inside_input(destination: Path, inputs: Iterable[Path]) -> bool:
    """Include inode-identical ancestors (case aliases, linked paths, bind mounts)."""
    dest = destination.resolve()
    ancestors = [p for p in (dest, *dest.parents) if p.exists()]
    return any(path.exists() and (dest.is_relative_to(path.resolve())
               or any(parent.samefile(path) for parent in ancestors)) for path in inputs)


def publish_new(path: Path, data: bytes, *, prefix: str) -> None:
    try:
        fd, tmp = tempfile.mkstemp(dir=path.parent)
        published = False
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(tmp, path)
            published = True
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                if published:
                    raise Har2LoadError(f"{prefix}_CLEANUP_INCOMPLETE",
                                        "Output published; private staging cleanup incomplete. "
                                        "Verify the output against --check; do not overwrite.", 5
                                        ) from None
                raise Har2LoadError(f"{prefix}_STAGING_CLEANUP_INCOMPLETE",
                                    "Output was not published. Private staging cleanup "
                                    "failed; inspect the destination directory.", 5) from None
    except FileExistsError:
        raise Har2LoadError(f"{prefix}_DESTINATION_EXISTS", "Output must be a new file.", 4) \
            from None
    except OSError:
        raise Har2LoadError(f"{prefix}_WRITE_FAILED", "Could not publish the output file.", 5) \
            from None
