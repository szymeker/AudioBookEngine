"""Plan and execute optional paid speech generation from local take resolution."""

import fcntl
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from hashlib import file_digest
from pathlib import Path

from audiobook_engine.compiler import Compilation
from audiobook_engine.elevenlabs import AudioSubmission, ElevenLabsProvider, ProviderError
from audiobook_engine.spend import SpendRequest, SpendTotals
from audiobook_engine.take_library import Take, TakeError, TakeLibrary
from audiobook_engine.takes import Line, Resolution, TakeSession


@dataclass(frozen=True)
class PlannedSpeech:
    line: Line
    variants: int
    characters: int
    credits_per_variant: int | None


@dataclass(frozen=True)
class Estimate:
    episode: str
    synthesis: dict | None
    rate: dict | None
    jobs: tuple[PlannedSpeech, ...]
    resolutions: tuple[Resolution, ...]
    coalesced: tuple[str, ...]
    diagnostics: tuple[str, ...]
    budget: int | None
    variant_limit: int | None
    usage: SpendTotals
    unresolved: tuple[SpendRequest, ...]

    @property
    def requests(self) -> int:
        return sum(job.variants for job in self.jobs)

    @property
    def characters(self) -> int:
        return sum(job.characters * job.variants for job in self.jobs)

    @property
    def credits(self) -> int | None:
        if self.jobs and self.rate is None:
            return None
        return sum(job.credits_per_variant * job.variants for job in self.jobs)

    @property
    def price(self) -> tuple[Decimal, str] | None:
        if self.rate and (price := self.rate.get("price")):
            return self.credits * Decimal(price["per_credit"]), price["currency"]
        return None

    @property
    def remaining(self) -> int | None:
        return self.usage.remaining(self.budget)


@dataclass(frozen=True)
class PaidGeneration:
    takes: tuple[Take, ...]
    reported_credits: int
    cancelled: bool = False


class _SynthesisCancelled(Exception):
    pass


def estimate_synthesis(
    compilation: Compilation, *, character: str | None = None, line_id: str | None = None, variants: int = 1,
) -> Estimate:
    with TakeSession.open(compilation) as session:
        return _estimate(session, compilation.plan, character=character, line_id=line_id, variants=variants)


def _estimate(
    session: TakeSession, plan: dict, *, character: str | None, line_id: str | None, variants: int,
) -> Estimate:
    if type(variants) is not int or variants < 1:
        raise TakeError("Request at least one variant.")
    if character is not None and line_id is not None:
        raise TakeError("Choose either a character or a line.")
    if line_id is None and variants != 1:
        raise TakeError("Specify a line ID to estimate retake variants.")

    resolutions = (session.resolve(line_id),) if line_id is not None else session.resolve_character(character)
    synthesis = session.synthesis
    rate = synthesis.get("rates", {}).get(synthesis["model"]) if synthesis else None
    episode = plan["episode"]
    budget = plan.get("budget", {})
    jobs = []
    fingerprints = set()
    coalesced = []
    diagnostics = list(session.unmatched_overrides())
    for resolution in resolutions:
        line = resolution.line
        location = line.location(session.library.root)
        diagnostics.extend(f"{location}: {warning}" for warning in resolution.warnings)
        if resolution.status in ("blocked", "unconfigured"):
            diagnostics.append(f"{location}: {resolution.issue}")
        elif line_id is not None and (session.mode == "manual" or line.required_recording):
            diagnostics.append(f"{location}: this cue requires a local recording.")
        elif line_id is not None and line.request is None:
            diagnostics.append(f"{location}: no voice is configured for synthesis.")
        elif resolution.status == "needs_synthesis" or line_id is not None:
            request_key = line.request.fingerprint
            if request_key in fingerprints:
                coalesced.append(line.id)
                continue
            fingerprints.add(request_key)
            characters = len(line.event["text"])
            credits = None
            if rate:
                credits = int((Decimal(rate["credits_per_character"]) * characters).to_integral_value(
                    rounding=ROUND_CEILING,
                ))
            jobs.append(PlannedSpeech(line, variants, characters, credits))

    return Estimate(
        episode, synthesis, rate, tuple(jobs), resolutions, tuple(coalesced), tuple(diagnostics),
        budget.get("episode_max_credits", {}).get(episode), budget.get("max_variants_per_line"),
        session.library.spend.totals(episode), session.library.spend.unresolved(),
    )


@contextmanager
def _paid_lock(root: Path):
    # The OS releases this lock if the process dies. Only its holder can discard unsent reservations.
    state = root / ".audiobook"
    state.mkdir(exist_ok=True)
    with (state / "synthesis.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise TakeError("Another paid synthesis or reconciliation operation is running in this project.") from None
        yield


@contextmanager
def paid_run(root: Path):
    with _paid_lock(root):
        with TakeLibrary.open(root) as library:
            library.spend.discard_unsent()
        try:
            yield
        finally:
            with TakeLibrary.open(root) as library:
                library.spend.discard_unsent()


def check_budget(
    *, credits: int | None, remaining: int | None, unresolved: tuple[SpendRequest, ...], max_credits: int,
) -> None:
    if type(max_credits) is not int or max_credits < 1:
        raise TakeError("Paid synthesis requires a positive integer run cap (--max-credits).")
    if unresolved:
        pending = ", ".join(f"{row.episode} request {row.id}" for row in unresolved)
        raise TakeError(f"Reconcile outstanding synthesis before spending again: {pending}.")
    if credits is None:
        raise TakeError("Configure a dated rate for the synthesis model before spending.")
    if remaining is None:
        raise TakeError("Configure an episode credit cap before spending.")
    if credits > min(max_credits, remaining):
        raise TakeError(
            f"Estimated {credits} credits exceed the available limit "
            f"of {min(max_credits, remaining)} (run cap {max_credits}, "
            f"episode remaining {remaining})."
        )


def validate_synthesis(estimate: Estimate, max_credits: int, *, line_id: str | None = None) -> None:
    errors = [
        f"{item.line.id}: {item.issue}"
        for item in estimate.resolutions if item.status in ("blocked", "unconfigured")
    ]
    if errors:
        raise TakeError("\n".join(errors))
    if not estimate.jobs:
        if line_id is not None:
            raise TakeError(estimate.diagnostics[-1] if estimate.diagnostics else f"{line_id}: no retake is available.")
        return
    if estimate.synthesis["provider"] != "elevenlabs":
        raise TakeError("Set synthesis.provider to elevenlabs for paid generation.")
    check_budget(
        credits=estimate.credits, remaining=estimate.remaining, unresolved=estimate.unresolved,
        max_credits=max_credits,
    )
    if estimate.variant_limit is None:
        raise TakeError("Configure max_variants_per_line before spending.")
    if any(job.variants > estimate.variant_limit for job in estimate.jobs):
        raise TakeError(f"Requested variants exceed the limit of {estimate.variant_limit} per line.")


def run_paid_synthesis(
    compilation: Compilation, *, max_credits: int, character: str | None = None,
    line_id: str | None = None, variants: int = 1, report: Callable[[Estimate], None] | None = None,
    authorize: Callable[[Estimate], None] | None = None,
    cancelled: Callable[[TakeLibrary], bool] | None = None,
) -> PaidGeneration:
    root = compilation.project_root
    with paid_run(root):
        with TakeSession.open(compilation) as session:
            estimate = _estimate(session, compilation.plan, character=character, line_id=line_id, variants=variants)
            if authorize:
                authorize(estimate)
            validate_synthesis(estimate, max_credits, line_id=line_id)
            if not estimate.jobs:
                if report:
                    report(estimate)
                return PaidGeneration((), 0)
            prepared = [(job, AudioSubmission.for_speech(job.line.request)) for job in estimate.jobs]
            provider = ElevenLabsProvider()
            reservations = []
            for job, submission in prepared:
                line = job.line
                for _ in range(job.variants):
                    request_id = session.library.spend.reserve(
                        line.episode, line.id, line.request.fingerprint, line.request.payload,
                        job.credits_per_variant, estimate.rate["as_of"],
                    )
                    reservations.append((request_id, submission))

        if report:
            report(estimate)
        results = []
        stopped = False
        try:
            for reservation in reservations:
                results.append(submit_reserved(compilation, provider, *reservation, cancelled=cancelled))
        except _SynthesisCancelled:
            stopped = True
        return PaidGeneration(tuple(take for take, _ in results), sum(credits for _, credits in results), stopped)


def submit_reserved(
    compilation: Compilation, provider: ElevenLabsProvider, request_id: int, submission: AudioSubmission,
    *, cancelled: Callable[[TakeLibrary], bool] | None = None,
) -> tuple[Take, int]:
    root = compilation.project_root
    for name, expected in compilation.plan["input_hashes"].items():
        with (root / name).open("rb") as source:
            if file_digest(source, "sha256").hexdigest() != expected:
                raise TakeError(f"{name} changed after compilation. Refresh the estimate before spending.")
    with TakeLibrary.open(root) as library:
        if cancelled and cancelled(library):
            raise _SynthesisCancelled
        request = library.spend.submit(request_id)
    try:
        try:
            response = provider.generate(submission)
        except ProviderError as exc:
            with TakeLibrary.open(root) as library:
                library.spend.record_response(request_id, exc.usage.credits, exc.usage.request_id)
            raise
        credits = response.usage.credits
        with TakeLibrary.open(root) as library:
            library.spend.record_response(request_id, credits, response.usage.request_id)

        audio = response.wav(submission.output_format)
        settled_credits = credits if credits is not None and credits <= request.estimated_credits else None
        with TakeLibrary.open(root) as library:
            take = library.store(
                request.episode, request.line_id, "synthesis", request.fingerprint, audio,
                request_json=request.request_json,
            )
            library.spend.save_result(request_id, take.id, settled_credits)
        if settled_credits is None:
            reported = "no credit usage" if credits is None else f"{credits} credits"
            raise TakeError(f"Provider reported {reported}; estimated {request.estimated_credits}. Saved take {take.id}.")
    except (TakeError, OSError) as exc:
        raise TakeError(f"{request.line_id}, request {request_id}: {exc} Reconcile the request before continuing.") from None
    return take, settled_credits


def pending_synthesis(root: Path, episode: str | None = None) -> tuple[SpendRequest, ...]:
    with TakeLibrary.open(root) as library:
        return library.spend.unresolved(episode)


def reconcile_synthesis(
    root: Path, episode: str, request_id: int, confirmed_credits: int, audio: bytes | None = None,
) -> int | None:
    if type(confirmed_credits) is not int or not 0 <= confirmed_credits < 10**15:
        raise TakeError("Confirmed credits must be a nonnegative amount below 10^15.")
    with _paid_lock(root), TakeLibrary.open(root) as library:
        library.spend.discard_unsent()
        row = next((row for row in library.spend.unresolved(episode) if row.id == request_id), None)
        if row is None:
            raise TakeError(f"No unresolved synthesis request {request_id} for {episode}.")
        take_id = row.take_id
        if audio is not None:
            if take_id is not None:
                raise TakeError(f"Request {request_id} already has take {take_id}.")
            take_id = library.store(
                episode, row.line_id, "synthesis", row.fingerprint, audio, request_json=row.request_json,
            ).id
        library.spend.save_result(request_id, take_id, confirmed_credits)
    return take_id
