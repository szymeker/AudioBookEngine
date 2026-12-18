"""Publish staged render files and roll back failed replacements."""

import fcntl
import os
from pathlib import Path


def publish_outputs(staged: Path, *destinations: Path) -> None:
    previous = staged / ".previous"
    previous.mkdir()
    directory = os.open(destinations[0].parent, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        existing = set()
        for destination in destinations:
            if destination.is_dir():
                raise IsADirectoryError(f"Output path is a directory: {destination}")
            if destination.exists() or destination.is_symlink():
                os.link(destination, previous / destination.name, follow_symlinks=False)
                existing.add(destination)

        published = []
        try:
            for destination in destinations:
                (staged / destination.name).replace(destination)
                published.append(destination)
        except OSError:
            for destination in reversed(published):
                if destination in existing:
                    (previous / destination.name).replace(destination)
                else:
                    destination.unlink()
            raise
    finally:
        os.close(directory)
