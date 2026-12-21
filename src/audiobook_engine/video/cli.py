"""Command-line entry points for the video workflow."""

import json
from contextlib import contextmanager
from dataclasses import asdict
from hashlib import file_digest
from pathlib import Path
from typing import Annotated

import typer

from audiobook_engine.build import BuildError
from audiobook_engine.project import ProjectError
from audiobook_engine.script_input import ScriptError
from audiobook_engine.video.workspace import VideoError, VideoWorkspace

video = typer.Typer(help="Plan and render illustrated video from an exported audio release.", no_args_is_help=True)


@contextmanager
def _video_errors(episode: str):
    try:
        yield
    except (BuildError, ProjectError, ScriptError, VideoError, OSError, UnicodeError, RuntimeError) as exc:
        typer.echo(f"{episode}: {exc}", err=True)
        raise typer.Exit(1) from exc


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


@video.command()
def brief(
    context: typer.Context,
    episode: str,
    audio_build: Annotated[str, typer.Option(help="Full build ID of the archived audio release.")],
    from_event: Annotated[str | None, typer.Option("--from", help="First event ID to include.")] = None,
    until: Annotated[str | None, typer.Option(help="Event ID at the exclusive end of the range.")] = None,
    reference: Annotated[list[str] | None, typer.Option(help="Copy this reference image into the brief. Repeat for more.")] = None,
) -> None:
    """Write a handoff brief, event table and storyboard template."""
    from pydantic import ValidationError

    from audiobook_engine.video.brief import prepare_brief
    from audiobook_engine.video.storyboard import Span

    if (from_event is None) != (until is None):
        raise typer.BadParameter("--from and --until must be provided together.")
    try:
        span = Span.model_validate({"from": from_event, "until": until}) if from_event is not None else None
    except ValidationError as exc:
        raise typer.BadParameter("--from and --until require valid event IDs.") from exc
    with _video_errors(episode):
        workspace = VideoWorkspace.open(episode, context.obj)
        typer.echo(str(prepare_brief(workspace, audio_build, span, tuple(reference or ()))))


def _show_status(report, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps(asdict(report), ensure_ascii=False, indent=2))
        return
    typer.echo(f"{report.episode} · {report.audio_build_id}")
    typer.echo(
        f"{len(report.shots)} shots, {len(report.images)} image IDs, {len(report.clips)} clips "
        f"· samples {report.start_frame}–{report.end_frame} at {report.sample_rate} Hz"
    )
    for shot in report.shots:
        typer.echo(f"  {shot['id']}  {shot['start_frame']}–{shot['end_frame']}  {shot['image']}")
    for image in report.images:
        if image.selected:
            typer.echo(f"  {image.id}  selected {image.selected}")
            for digest in image.versions:
                if digest != image.selected:
                    typer.echo(f"    variant {digest}")
    for gap in report.gaps:
        affected = " ".join(part for part in (gap.shot, gap.image, *gap.clips) if part)
        typer.echo(f"[{gap.code}] {affected + ' · ' if affected else ''}{gap.detail}")
    for warning in report.warnings:
        typer.echo(f"[warning] {warning}")


JsonOption = Annotated[bool, typer.Option("--json", help="Output a machine-readable report.")]


@video.command()
def validate(
    context: typer.Context,
    episode: str,
    draft: Annotated[bool, typer.Option(help="Allow missing or unreviewed artwork while planning.")] = False,
    as_json: JsonOption = False,
) -> None:
    """Resolve storyboard IDs and report outstanding artwork."""
    from audiobook_engine.video.status import video_status

    with _video_errors(episode):
        report = video_status(VideoWorkspace.open(episode, context.obj))
    _show_status(report, as_json)
    if report.gaps and not draft:
        raise typer.Exit(1)


@video.command("import")
def import_artwork(
    context: typer.Context,
    episode: str,
    manifest: Annotated[Path, typer.Option(dir_okay=False, exists=True, help="Path to images.yaml.")],
) -> None:
    """Import a batch of PNG or JPEG files and retain earlier versions."""
    from audiobook_engine.video.images import import_images

    with _video_errors(episode):
        results = import_images(VideoWorkspace.open(episode, context.obj), manifest)
    for result in results:
        detail = " · ".join(part for part in (result.image_id, result.digest, result.detail) if part)
        typer.echo(f"[{result.outcome}] {detail}")
    typer.echo(", ".join(
        f"{sum(result.outcome == outcome for result in results)} {outcome}"
        for outcome in ("imported", "updated", "repeated", "rejected")
    ))
    if any(result.outcome == "rejected" for result in results):
        raise typer.Exit(1)


@video.command()
def select(context: typer.Context, episode: str, image_id: str, sha256: str) -> None:
    """Choose an imported image version by its full SHA-256 digest."""
    from audiobook_engine.video.images import select_image

    with _video_errors(episode):
        select_image(VideoWorkspace.open(episode, context.obj), image_id, sha256)
    typer.echo(f"{episode} · {image_id} · {sha256}")


@video.command()
def status(
    context: typer.Context,
    episode: str,
    as_json: JsonOption = False,
    video_id: Annotated[str | None, typer.Option("--video", help="Verify a rendered candidate and its approval.")] = None,
) -> None:
    """List artwork gaps or verify a rendered candidate."""
    from audiobook_engine.video.status import video_status

    with _video_errors(episode):
        workspace = VideoWorkspace.open(episode, context.obj)
        if video_id is not None:
            from audiobook_engine.video.package import candidate_status

            candidate = candidate_status(workspace, video_id)
            if as_json:
                typer.echo(json.dumps(candidate, ensure_ascii=False, indent=2))
            else:
                typer.echo(f"{episode} · {video_id}")
                approval = candidate["approval"]
                typer.echo(f"Approved by {approval['reviewer']}." if approval else "Awaiting approval.")
                if candidate["rights_issues"]:
                    typer.echo("Artwork to clear for release: " + ", ".join(candidate["rights_issues"]))
            return
        report = video_status(workspace)
    _show_status(report, as_json)


@video.command()
def preview(
    context: typer.Context,
    episode: str,
    from_event: Annotated[str | None, typer.Option("--from", help="First event ID to include.")] = None,
    until: Annotated[str | None, typer.Option(help="Event ID at the exclusive end of the range.")] = None,
    clip: Annotated[str | None, typer.Option(help="Use the range and caption setting of this storyboard clip.")] = None,
    orientation: Annotated[str | None, typer.Option(help="Landscape or portrait. A named clip defaults to portrait.")] = None,
) -> None:
    """Render a local MP4 preview using the storyboard and verified audio."""
    from pydantic import ValidationError

    from audiobook_engine.video.preview import render_preview
    from audiobook_engine.video.storyboard import Span

    if (from_event is None) != (until is None):
        raise typer.BadParameter("--from and --until must be provided together.")
    if clip is not None and from_event is not None:
        raise typer.BadParameter("Choose --clip or --from and --until.")
    if orientation not in (None, "landscape", "portrait"):
        raise typer.BadParameter("Choose landscape or portrait.", param_hint="--orientation")
    try:
        span = Span.model_validate({"from": from_event, "until": until}) if from_event is not None else None
    except ValidationError as exc:
        raise typer.BadParameter("--from and --until require valid event IDs.") from exc
    with _video_errors(episode):
        workspace = VideoWorkspace.open(episode, context.obj)
        typer.echo(str(render_preview(workspace, span, orientation, clip)))


@video.command()
def build(
    context: typer.Context,
    episode: str,
    targets: Annotated[str, typer.Option(help="Comma-separated output profiles: youtube, spotify, shorts.")] = "youtube",
    clip: Annotated[str | None, typer.Option(help="Select this storyboard clip for each requested vertical profile.")] = None,
) -> None:
    """Render a local candidate in the requested output profiles."""
    from audiobook_engine.video.build import build_video

    with _video_errors(episode):
        workspace = VideoWorkspace.open(episode, context.obj)
        typer.echo(str(build_video(workspace, tuple(target.strip() for target in targets.split(",")), clip)))


VideoIdOption = Annotated[str, typer.Option("--video", help="Full video candidate ID.")]


@video.command()
def approve(
    context: typer.Context,
    episode: str,
    video_id: VideoIdOption,
    reviewer: Annotated[str, typer.Option(help="Name of the reviewer who watched the candidate.")],
) -> None:
    """Record the producer's approval of a verified candidate."""
    from audiobook_engine.video.package import approve_video

    with _video_errors(episode):
        typer.echo(str(approve_video(VideoWorkspace.open(episode, context.obj), video_id, reviewer)))


@video.command()
def release(context: typer.Context, episode: str, video_id: VideoIdOption) -> None:
    """Export an approved candidate as a complete local package."""
    from audiobook_engine.video.package import release_video

    with _video_errors(episode):
        typer.echo(str(release_video(VideoWorkspace.open(episode, context.obj), video_id)))
