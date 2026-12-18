"""Publish staged render files and roll back failed replacements."""

import fcntl
import os
from pathlib import Path


def publish_directory(staged: Path, destination: Path) -> bool:
    """Atomically publish a complete immutable directory if its name is unclaimed."""
    directory = os.open(destination.parent, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        if destination.exists() or destination.is_symlink():
            return False
        staged.rename(destination)
        return True
    finally:
        os.close(directory)


def publish_outputs(staged: Path, *destinations: Path, managed_glob: str | None = None) -> None:
    previous = staged / ".previous"
    previous.mkdir()
    output = destinations[0].parent
    directory = os.open(output, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        obsolete = sorted(set(output.glob(managed_glob)) - set(destinations)) if managed_glob else []
        existing = set()
        for destination in (*destinations, *obsolete):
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
            for destination in obsolete:
                destination.unlink()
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
