"""Command-line interface for AudiobookEngine."""

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer

from audiobook_engine.compiler import compile_episode, compile_script, import_episode_markdown
from audiobook_engine.doctor import check_environment
from audiobook_engine.paid_synthesis import (
    Estimate, estimate_synthesis, pending_synthesis, reconcile_synthesis, run_paid_synthesis,
)
from audiobook_engine.project import PROJECT_ENV, ProjectError, find_project_manifest, load_project
from audiobook_engine.script_input import ScriptError
from audiobook_engine.sound_effects import estimate_sound_effect, fetch_sound_effect, generate_sound_effect
from audiobook_engine.synthesis import FakeProvider
from audiobook_engine.take_library import TakeError, TakeLibrary
from audiobook_engine.takes import Generation, TakeSession
from audiobook_engine.video.cli import video

app = typer.Typer(help="Local audiobook production tools.", no_args_is_help=True)
sfx = typer.Typer(help="Estimate, generate or fetch a sound effect by asset ID.", no_args_is_help=True)
app.add_typer(sfx, name="sfx")
app.add_typer(video, name="video")
FakeOption = Annotated[bool, typer.Option("--fake", help="Use the offline test provider to create synthetic tones.")]
OptionalLine = Annotated[str | None, typer.Argument(help="Dialogue line ID.")]
CharacterOption = Annotated[str | None, typer.Option(help="Only consider dialogue for this character ID.")]
CreditCap = Annotated[int | None, typer.Option(min=1, help="Authorize up to this many estimated credits.")]
Variants = Annotated[int, typer.Option(min=1, help="Number of candidate takes to create.")]


def _warn(message: str) -> None:
    typer.echo(f"Warning: {message}", err=True)


def _show_error(exc: Exception) -> None:
    typer.echo(str(exc), err=True)
    for note in getattr(exc, "__notes__", ()):
        typer.echo(note, err=True)


@contextmanager
def _take_errors():
    try:
        yield
    except (ProjectError, ScriptError, TakeError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@contextmanager
def _take_session(context: typer.Context, episode: str):
    with _take_errors(), TakeSession.open(compile_script(episode, context.obj)) as session:
        yield session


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
def studio(
    context: typer.Context,
    workspace: Annotated[Path | None, typer.Option(envvar="AUDIOBOOK_WORKSPACE", help="Studio project library.")] = None,
    port: Annotated[int, typer.Option(min=0, max=65535, help="Loopback port. Use 0 for an available port.")] = 0,
    ui_dir: Annotated[Path | None, typer.Option(help="Directory containing a built Studio UI.")] = None,
    browser: Annotated[bool, typer.Option("--browser/--no-browser", help="Open the default browser.")] = True,
) -> None:
    """Start the local browser Studio."""
    from audiobook_engine.studio.server import run_studio

    try:
        if workspace is None:
            if context.obj or os.environ.get(PROJECT_ENV):
                manifest = find_project_manifest(context.obj)
                if manifest.name != "project.yaml" or not manifest.is_file():
                    raise ProjectError("Select an existing project.yaml or set the Studio workspace directly.")
                workspace = manifest.parent
            else:
                workspace = Path.home() / "Documents" / "Audiobook Studio"
        workspace = workspace.expanduser()
        workspace.mkdir(parents=True, exist_ok=True)
        run_studio(workspace, port=port, ui_dir=ui_dir, open_browser=browser)
    except (OSError, ProjectError, ValueError, RuntimeError) as exc:
        _show_error(exc)
        raise typer.Exit(1) from exc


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
    for cue, issue in compilation.plan.get("effect_errors", {}).items():
        _warn(f"{cue}: {issue}")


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
def build(
    context: typer.Context, episode: str,
    release_profile: Annotated[
        bool, typer.Option("--release", help="Prepare a verified release candidate for listening approval."),
    ] = False,
) -> None:
    """Build a mastered WAV, MP3 listening copy and quality report from local media."""
    from audiobook_engine.build import BuildError, MissingTakesError, build_episode
    from audiobook_engine.preview import PreviewError
    from audiobook_engine.release import build_release_candidate

    try:
        builder = build_release_candidate if release_profile else build_episode
        result = builder(episode, context.obj)
    except MissingTakesError as exc:
        _show_error(exc)
        _report_estimate(exc.estimate)
        raise typer.Exit(1) from exc
    except (ProjectError, ScriptError, TakeError, PreviewError, BuildError, OSError) as exc:
        _show_error(exc)
        raise typer.Exit(1) from exc

    for path in result.outputs:
        typer.echo(f"Wrote {path}")
        if release_profile:
            typer.echo(f"Release build ID: {path.name}")
    for warning in result.warnings:
        _warn(warning)


@app.command()
def takes(context: typer.Context, episode: str, line_id: OptionalLine = None) -> None:
    """List performance takes, local WAV paths, selections and approval status."""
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
    mix: Annotated[str | None, typer.Option(help="Release build ID reviewed on headphones and a small speaker.")] = None,
    reviewer: Annotated[str | None, typer.Option(help="Name of the listening reviewer.")] = None,
    notes: Annotated[str | None, typer.Option(help="Listening review notes.")] = None,
) -> None:
    """Approve dialogue takes or record listening approval for a release candidate."""
    if sum((line_id is not None, take_set, mix is not None)) != 1:
        raise typer.BadParameter("Specify one dialogue line, --take-set or --mix BUILD_ID.")
    if mix is not None:
        from audiobook_engine.build import BuildError
        from audiobook_engine.preview import PreviewError
        from audiobook_engine.release import approve_mix

        if not reviewer or not reviewer.strip():
            raise typer.BadParameter("Provide --reviewer with --mix.")
        try:
            path = approve_mix(episode, mix, reviewer, context.obj, notes=notes)
        except (ProjectError, ScriptError, TakeError, PreviewError, BuildError, OSError) as exc:
            _show_error(exc)
            raise typer.Exit(1) from exc
        typer.echo(f"Approved release build {mix}. Wrote {path}")
        return
    if reviewer is not None or notes is not None:
        raise typer.BadParameter("--reviewer and --notes apply to --mix.")
    with _take_session(context, episode) as session:
        line_ids = [line_id] if line_id else list(session.lines)
        approved = session.approve(*line_ids)
    for cue, take in zip(line_ids, approved):
        typer.echo(f"Approved take {take.id} for {cue}.")


@app.command()
def release(context: typer.Context, episode: str) -> None:
    """Publish the current approved release package to the local workspace."""
    from audiobook_engine.build import BuildError
    from audiobook_engine.preview import PreviewError
    from audiobook_engine.release import release_episode

    try:
        path = release_episode(episode, context.obj)
    except (ProjectError, ScriptError, TakeError, PreviewError, BuildError, OSError) as exc:
        _show_error(exc)
        raise typer.Exit(1) from exc
    typer.echo(f"Wrote {path}")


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


def _report_estimate(result: Estimate) -> None:
    if result.synthesis:
        typer.echo(f"Synthesis estimate for {result.episode} using "
                   f"{result.synthesis['provider']} / {result.synthesis['model']}")
    else:
        typer.echo(f"Synthesis estimate for {result.episode}")
    requests = "request" if result.requests == 1 else "requests"
    typer.echo(f"{result.characters} characters across {result.requests} {requests}. "
               f"{len(result.jobs)} unique synthesis inputs.")
    if result.rate:
        typer.echo(f"Rate dated {result.rate['as_of']}: {result.rate['credits_per_character']} credits per character.")
    for job in result.jobs:
        cost = "rate needed" if job.credits_per_variant is None else f"{job.credits_per_variant} credits each"
        typer.echo(f"  {job.line.id}: {job.characters} characters × {job.variants} variant(s), {cost}")
    credits = "unknown (missing model rate)" if result.credits is None else result.credits
    typer.echo(f"Estimated credits: {credits}")
    if result.price:
        amount, currency = result.price
        typer.echo(f"Estimated cost: {amount:f} {currency}")
    ready = [item for item in result.resolutions if item.take is not None]
    for label, ids in (
        ("Cache hits", [item.line.id for item in ready if item.take.origin == "synthesis"]),
        ("Local recordings", [item.line.id for item in ready if item.take.origin == "override"]),
        ("Missing recordings", [item.line.id for item in result.resolutions if item.status == "missing_recording"]),
        ("Shared planned requests", list(result.coalesced)),
    ):
        typer.echo(f"{label} ({len(ids)}): {', '.join(ids) or 'none'}")
    typer.echo(f"Provider-reported usage to date: {result.usage.reported_credits} credits")
    typer.echo(f"Settled: {result.usage.settled_credits} credits. Held: {result.usage.held_credits} credits.")
    typer.echo(f"Episode credits remaining: {result.remaining if result.remaining is not None else 'cap needed'}")
    if result.variant_limit is not None:
        typer.echo(f"Variant limit per line per run: {result.variant_limit}")
    for item in result.resolutions:
        if item.status == "missing_recording":
            _warn(f"{item.line.id}: {item.issue}")
    for warning in result.diagnostics:
        _warn(warning)
    for request in result.unresolved:
        _warn(f"{request.episode} {request.line_id}: reconcile synthesis request {request.id}.")


@app.command()
def estimate(
    context: typer.Context, episode: str, line_id: OptionalLine = None,
    character: CharacterOption = None, variants: Variants = 1,
) -> None:
    """Estimate missing speech or variants of a single line without contacting a provider."""
    with _take_errors():
        result = estimate_synthesis(
            compile_script(episode, context.obj), character=character, line_id=line_id, variants=variants,
        )
    _report_estimate(result)


def _synthesize(
    context: typer.Context, episode: str, max_credits: int | None, *,
    character: str | None = None, line_id: str | None = None, variants: int = 1,
) -> None:
    with _take_errors():
        compilation = compile_script(episode, context.obj)
        if max_credits is None:
            _report_estimate(estimate_synthesis(compilation, character=character, line_id=line_id, variants=variants))
            return
        generated = run_paid_synthesis(
            compilation, max_credits=max_credits, character=character, line_id=line_id,
            variants=variants, report=_report_estimate,
        )
    for take in generated.takes:
        typer.echo(f"Generated take {take.id} for {take.line_id}.")
    if generated.takes:
        typer.echo(f"Provider-reported usage for this run: {generated.reported_credits} credits")
    else:
        typer.echo("No synthesis requests needed.")


@app.command()
def generate(
    context: typer.Context, episode: str, fake: FakeOption = False,
    character: CharacterOption = None, max_credits: CreditCap = None,
) -> None:
    """Estimate or generate missing speech with an explicit run cap."""
    if fake:
        if max_credits is not None:
            raise typer.BadParameter("Choose --fake or --max-credits.")
        with _take_session(context, episode) as session:
            result = session.generate_missing(FakeProvider(), character=character)
        _report_generation(result)
    else:
        _synthesize(context, episode, max_credits, character=character)


@app.command()
def retake(
    context: typer.Context, episode: str, line_id: str, fake: FakeOption = False,
    variants: Variants = 1, max_credits: CreditCap = None,
) -> None:
    """Estimate or generate new candidates while retaining the current selection."""
    if fake:
        if max_credits is not None:
            raise typer.BadParameter("Choose --fake or --max-credits.")
        with _take_session(context, episode) as session:
            result = session.retake(line_id, variants, FakeProvider())
        _report_generation(result)
    else:
        _synthesize(context, episode, max_credits, line_id=line_id, variants=variants)


@sfx.command("list")
def list_effects(context: typer.Context) -> None:
    """List stored effects across episodes, including previous prompt revisions."""
    with _take_errors(), TakeLibrary.open(load_project(context.obj).root) as library:
        for take in library.sound_effects():
            typer.echo(f"{take.id} {take.episode} {take.line_id} {library.root / take.path}")


@sfx.command("estimate")
def estimate_effect(context: typer.Context, episode: str, asset: str) -> None:
    """Check the local cache, dated rate and shared episode budget offline."""
    with _take_errors():
        result = estimate_sound_effect(compile_script(episode, context.obj), asset)
    typer.echo(f"{asset}: {result.effect.model_id}, {result.effect.duration_ms} ms")
    if result.rate:
        typer.echo(f"Rate dated {result.rate['as_of']}: {result.rate['credits_per_second']} credits per second.")
    if result.cached:
        typer.echo(f"Cached take {result.cached.id}")
    typer.echo(f"Estimated credits: {result.credits if result.credits is not None else 'unknown (missing model rate)'}")
    typer.echo(f"Episode credits remaining: {result.remaining if result.remaining is not None else 'cap needed'}")
    for row in result.unresolved:
        _warn(f"{row.episode} {row.line_id}: reconcile synthesis request {row.id}.")


@sfx.command("generate")
def generate_effect(context: typer.Context, episode: str, asset: str, max_credits: CreditCap = None) -> None:
    """Print an estimate, or authorize one cache miss with --max-credits."""
    if max_credits is None:
        estimate_effect(context, episode, asset)
        return
    with _take_errors():
        compilation = compile_script(episode, context.obj)
        take = generate_sound_effect(compilation, asset, max_credits=max_credits)
    typer.echo(compilation.project_root / take.path)


@sfx.command("fetch")
def fetch_effect(context: typer.Context, episode: str, asset: str) -> None:
    """Print the verified local WAV path without contacting ElevenLabs."""
    with _take_errors():
        compilation = compile_script(episode, context.obj)
        take = fetch_sound_effect(compilation, asset)
        if take is None:
            raise TakeError(f"No cached sound effect for {asset!r}.")
    typer.echo(compilation.project_root / take.path)


@app.command()
def reconcile(
    context: typer.Context, episode: str,
    request_id: Annotated[int | None, typer.Argument(min=1, help="Local request ID from the spend ledger.")] = None,
    confirmed_credits: Annotated[int | None, typer.Option(min=0, help="Credits verified in provider history.")] = None,
    audio: Annotated[Path | None, typer.Option(dir_okay=False, exists=True, help="Recovered provider WAV.")] = None,
) -> None:
    """List unresolved submissions or record verified usage and optional recovered audio."""
    if (request_id is None) != (confirmed_credits is None) or (audio is not None and request_id is None):
        raise typer.BadParameter("Supply both a request ID and --confirmed-credits to settle a request.")
    with _take_errors():
        root = load_project(context.obj).root
        if request_id is None:
            requests = pending_synthesis(root, episode)
            for row in requests:
                report = "unknown" if row.reported_credits is None else row.reported_credits
                typer.echo(f"Request {row.id} for {row.line_id} submitted {row.submitted_at} UTC. "
                           f"Estimate {row.estimated_credits}, reported {report}. "
                           f"Provider request ID {row.provider_request_id or 'unknown'}.")
            if not requests:
                typer.echo("No unresolved synthesis requests.")
            return
        take = reconcile_synthesis(
            root, episode, request_id, confirmed_credits, audio.read_bytes() if audio else None,
        )
    typer.echo(f"Settled request {request_id} at {confirmed_credits} credits." +
               (f" Take {take} is available." if take else ""))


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
