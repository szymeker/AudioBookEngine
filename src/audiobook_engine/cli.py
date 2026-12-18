"""Command-line interface for AudiobookEngine."""

from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer

from audiobook_engine.compiler import compile_episode, compile_script, import_episode_markdown
from audiobook_engine.doctor import check_environment
from audiobook_engine.project import PROJECT_ENV, ProjectError
from audiobook_engine.script_input import ScriptError
from audiobook_engine.synthesis import FakeProvider
from audiobook_engine.take_library import TakeError
from audiobook_engine.takes import Generation, TakeSession

app = typer.Typer(help="Local audiobook production tools.", no_args_is_help=True)
FakeOption = Annotated[bool, typer.Option("--fake", help="Use the offline test provider to create synthetic tones.")]
OptionalLine = Annotated[str | None, typer.Argument(help="Dialogue line ID.")]


def _warn(message: str) -> None:
    typer.echo(f"Warning: {message}", err=True)


@contextmanager
def _take_session(context: typer.Context, episode: str):
    try:
        with TakeSession.open(compile_script(episode, context.obj)) as session:
            yield session
    except (ProjectError, ScriptError, TakeError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@app.callback()
def configure(
    context: typer.Context,
    project: Annotated[
        Path | None,
        typer.Option(
            "--project",
            help=f"Project YAML or workspace directory. Defaults to ${PROJECT_ENV}.",
        ),
    ] = None,
) -> None:
    context.obj = project


@app.command()
def doctor(context: typer.Context) -> None:
    """Check the project workspace, FFmpeg, ffprobe and audio codecs."""
    checks = check_environment(context.obj)
    for check in checks:
        status = "OK" if check.ok else "FAIL"
        typer.echo(f"[{status}] {check.name}: {check.detail}")
    if any(not check.ok for check in checks):
        raise typer.Exit(1)


@app.command()
def validate(context: typer.Context, episode: str) -> None:
    """Validate an episode and write its production plan and reading copy."""
    try:
        compilation = compile_episode(episode, context.obj)
        plan_path, reading_path = compilation.write()
    except (ProjectError, ScriptError, TakeError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc

    typer.echo(f"Wrote {plan_path}")
    typer.echo(f"Wrote {reading_path}")
    missing = compilation.plan["missing_takes"]
    if missing:
        typer.echo(f"Takes needed for {', '.join(missing)}")
    for diagnostic in compilation.plan["take_warnings"] + compilation.plan["take_errors"]:
        _warn(diagnostic)


@app.command()
def render(context: typer.Context, episode: str) -> None:
    """Render an offline stereo WAV preview and frame timeline."""
    from audiobook_engine.preview import PreviewError, render_episode

    try:
        wav_path, timeline_path = render_episode(episode, context.obj, warn=_warn)
    except (ProjectError, ScriptError, TakeError, PreviewError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc

    typer.echo(f"Wrote {wav_path}")
    typer.echo(f"Wrote {timeline_path}")


@app.command()
def build(context: typer.Context, episode: str) -> None:
    """Build a mastered WAV, MP3 listening copy and quality report from local media."""
    from audiobook_engine.build import BuildError, build_episode
    from audiobook_engine.preview import PreviewError

    try:
        result = build_episode(episode, context.obj)
    except (ProjectError, ScriptError, TakeError, PreviewError, BuildError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc

    for path in result.outputs:
        typer.echo(f"Wrote {path}")
    for warning in result.warnings:
        _warn(warning)


@app.command()
def takes(context: typer.Context, episode: str, line_id: OptionalLine = None) -> None:
    """List dialogue takes, local WAV paths, selections and approval status."""
    with _take_session(context, episode) as session:
        for warning in session.unmatched_overrides():
            _warn(warning)
        for cue in [line_id] if line_id else session.lines:
            result = session.resolve(cue)
            details = [result.status]
            if result.state.selected_id is not None:
                details.append(f"selected {result.state.selected_id}")
            if result.state.approved_at:
                details.append("approved")
            if result.take:
                details.append(f"using {result.take.id}")
            typer.echo(f"{cue}: {', '.join(details)}")
            if result.issue:
                typer.echo(f"  {result.issue}")
            for warning in result.warnings:
                _warn(f"{cue}: {warning}")
            for take in session.candidates(cue):
                availability = "" if result.line.compatible(take) else ", stale"
                typer.echo(f"  {take.id} ({take.origin}{availability})  {session.library.root / take.path}")


@app.command()
def select(
    context: typer.Context, episode: str, line_id: str,
    take: Annotated[int, typer.Option("--take", min=1, help="Take ID from the take library.")],
) -> None:
    """Select a compatible take for an unlocked line."""
    with _take_session(context, episode) as session:
        result = session.select(line_id, take)
    typer.echo(f"Selected take {take} for {line_id}.")
    if result.take and result.take.id != take:
        _warn(f"{line_id}: override take {result.take.id} has priority over the selection.")
    if result.issue:
        _warn(f"{line_id}: {result.issue}")
    for warning in result.warnings:
        _warn(f"{line_id}: {warning}")


@app.command()
def approve(
    context: typer.Context, episode: str, line_id: OptionalLine = None,
    take_set: Annotated[bool, typer.Option("--take-set", help="Approve the resolved take for every line.")] = False,
) -> None:
    """Approve and lock the take currently used for each requested line."""
    if bool(line_id) == take_set:
        raise typer.BadParameter("Specify one dialogue line or --take-set.")
    with _take_session(context, episode) as session:
        line_ids = [line_id] if line_id else list(session.lines)
        approved = session.approve(*line_ids)
    for cue, take in zip(line_ids, approved):
        typer.echo(f"Approved take {take.id} for {cue}.")


@app.command()
def unlock(context: typer.Context, episode: str, line_id: str) -> None:
    """Unlock an approved line and retain its selection for review."""
    with _take_session(context, episode) as session:
        session.unlock(line_id)
    typer.echo(f"Unlocked {line_id}.")


def _report_generation(result: Generation) -> None:
    for take in result.takes:
        typer.echo(f"Generated test take {take.id} for {take.line_id}.")
    if not result.takes:
        typer.echo("No test takes needed.")
    for resolution in result.resolutions:
        if resolution.status == "missing_recording":
            _warn(f"{resolution.line.id}: {resolution.issue}")
        for warning in resolution.warnings:
            _warn(f"{resolution.line.id}: {warning}")


@app.command()
def generate(context: typer.Context, episode: str, fake: FakeOption = False) -> None:
    """Generate missing takes with the offline test provider."""
    if not fake:
        raise typer.BadParameter("Pass --fake to create offline test takes.", param_hint="--fake")
    with _take_session(context, episode) as session:
        result = session.generate_missing(FakeProvider())
    _report_generation(result)


@app.command()
def retake(
    context: typer.Context, episode: str, line_id: str, fake: FakeOption = False,
    variants: Annotated[int, typer.Option(min=1, help="Number of candidate takes to create.")] = 1,
) -> None:
    """Create offline test candidates for a line while retaining its current selection."""
    if not fake:
        raise typer.BadParameter("Pass --fake to create offline test takes.", param_hint="--fake")
    with _take_session(context, episode) as session:
        result = session.retake(line_id, variants, FakeProvider())
    _report_generation(result)


@app.command()
def import_markdown(
    context: typer.Context,
    episode: str,
    title: Annotated[str, typer.Option(help="Title to store in production.yaml.")],
    language: Annotated[str, typer.Option(help="Language code of the source.")] = "pl",
    scene_id: Annotated[str, typer.Option(help="ID for the imported scene.")] = "main",
    environment: Annotated[str, typer.Option(help="Environment for the imported scene.")] = "studio",
    start_line: Annotated[int, typer.Option(min=1, help="First source line to import.")] = 1,
    end_line: Annotated[int | None, typer.Option(min=1, help="Last source line to import.")] = None,
) -> None:
    """Import an approved source.md passage as a new episode script."""
    try:
        script = import_episode_markdown(
            episode,
            title,
            context.obj,
            language=language,
            scene_id=scene_id,
            environment=environment,
            start_line=start_line,
            end_line=end_line,
        )
    except (ProjectError, ScriptError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Wrote {script}")
