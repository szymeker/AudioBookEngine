"""Command-line entry points for the video workflow."""

from hashlib import file_digest
from pathlib import Path
from typing import Annotated

import typer

video = typer.Typer(help="Check the video environment and select exported audio.", no_args_is_help=True)


@video.command()
def doctor(context: typer.Context) -> None:
    """Check FFmpeg, image support, the subtitle font and free disk space."""
    from audiobook_engine.video.doctor import check_video_environment

    checks = check_video_environment(context.obj)
    for check in checks:
        status = "OK" if check.ok else "FAIL"
        typer.echo(f"[{status}] {check.name}: {check.detail}")
    if any(not check.ok for check in checks):
        raise typer.Exit(1)


@video.command()
def sources(
    context: typer.Context,
    episode: str,
    match_mp3: Annotated[
        Path | None, typer.Option("--match-mp3", dir_okay=False, exists=True, help="Find byte-identical distribution MP3s."),
    ] = None,
) -> None:
    """List verified audio releases for an episode."""
    from audiobook_engine.project import ProjectError
    from audiobook_engine.video.sources import list_audio_sources

    try:
        releases, rejected = list_audio_sources(episode, context.obj)
        digest = None
        if match_mp3 is not None:
            with match_mp3.open("rb") as file:
                digest = file_digest(file, "sha256").hexdigest()
    except (ProjectError, OSError, RuntimeError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc

    for source in releases:
        match = " [MP3 match]" if digest == source.distribution_sha256 else ""
        typer.echo(f"{source.build_id[:12]}  {source.title}  {source.duration_seconds:.3f} s{match}")
        typer.echo(f"  {source.build_id}")
    for source in rejected:
        typer.echo(f"Rejected {source.build_id}: {source.reason}", err=True)
    if not releases:
        typer.echo(f"No verified audio releases for {episode}.")
        if rejected:
            raise typer.Exit(1)
    if match_mp3 is not None and not any(digest == source.distribution_sha256 for source in releases):
        typer.echo("No verified release matches the supplied MP3.")
