"""Command-line interface for AudiobookEngine."""

from pathlib import Path
from typing import Annotated

import typer

from audiobook_engine.compiler import compile_episode, import_episode_markdown
from audiobook_engine.doctor import check_environment
from audiobook_engine.project import PROJECT_ENV, ProjectError
from audiobook_engine.script_input import ScriptError

app = typer.Typer(help="Local audiobook production tools.", no_args_is_help=True)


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
    except (ProjectError, ScriptError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc

    typer.echo(f"Wrote {plan_path}")
    typer.echo(f"Wrote {reading_path}")
    missing = compilation.plan["missing_takes"]
    if missing:
        typer.echo(f"Takes needed for {', '.join(missing)}")


@app.command()
def render(context: typer.Context, episode: str) -> None:
    """Render an offline stereo WAV preview and frame timeline."""
    from audiobook_engine.preview import PreviewError, render_episode

    try:
        wav_path, timeline_path = render_episode(episode, context.obj)
    except (ProjectError, ScriptError, PreviewError, OSError) as exc:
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
    except (ProjectError, ScriptError, PreviewError, BuildError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc

    for path in result.outputs:
        typer.echo(f"Wrote {path}")
    for warning in result.warnings:
        typer.echo(f"Warning: {warning}", err=True)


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
