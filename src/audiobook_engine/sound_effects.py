"""Generate individual ElevenLabs effects and resolve them from the project library offline."""

from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal

from audiobook_engine.compiler import Compilation
from audiobook_engine.elevenlabs import AudioSubmission, ElevenLabsProvider
from audiobook_engine.paid_synthesis import check_budget, paid_run, submit_reserved
from audiobook_engine.script import SoundEffect
from audiobook_engine.spend import SpendRequest
from audiobook_engine.synthesis import SynthesisRequest
from audiobook_engine.take_library import Take, TakeError, TakeLibrary


@dataclass(frozen=True)
class EffectEstimate:
    episode: str
    effect: SoundEffect
    fingerprint: str
    cached: Take | None
    credits: int | None
    rate: dict | None
    remaining: int | None
    unresolved: tuple[SpendRequest, ...]


def _effect(plan: dict, asset: str | SoundEffect) -> SoundEffect:
    if isinstance(asset, SoundEffect):
        return SoundEffect.model_validate(asset)
    spec = plan.get("sound_effects", {}).get(asset)
    if spec is None:
        raise TakeError(f"{asset!r} is not a generated effect used by {plan['episode']}.")
    return SoundEffect.model_validate(spec)


def _cached(library: TakeLibrary, request: SynthesisRequest) -> Take | None:
    take = library.cached(request.fingerprint)
    if take:
        library.verify(take)
    return take


def fetch_sound_effect(compilation: Compilation, asset: str | SoundEffect) -> Take | None:
    """Return a verified local WAV reference or None on a cache miss. Never synthesize."""
    request = SynthesisRequest.for_effect(_effect(compilation.plan, asset))
    with TakeLibrary.open(compilation.project_root) as library:
        return _cached(library, request)


def _estimate(library: TakeLibrary, plan: dict, effect: SoundEffect, request: SynthesisRequest) -> EffectEstimate:
    episode = plan["episode"]
    cached = _cached(library, request)
    rate = plan.get("sound_effect_rates", {}).get(effect.model_id)
    credits = None
    if cached:
        credits = 0
    elif rate:
        cost = Decimal(rate["credits_per_second"]) * effect.duration_ms / 1000
        credits = int(cost.to_integral_value(rounding=ROUND_CEILING))
    budget = plan.get("budget", {}).get("episode_max_credits", {}).get(episode)
    remaining = library.spend.totals(episode).remaining(budget)
    return EffectEstimate(
        episode, effect, request.fingerprint, cached, credits, rate, remaining, library.spend.unresolved(),
    )


def estimate_sound_effect(compilation: Compilation, asset: str | SoundEffect) -> EffectEstimate:
    """Estimate one asset or a programmatic prompt against the shared episode budget."""
    effect = _effect(compilation.plan, asset)
    with TakeLibrary.open(compilation.project_root) as library:
        return _estimate(library, compilation.plan, effect, SynthesisRequest.for_effect(effect))


def validate_sound_effect(estimate: EffectEstimate, mode: str, max_credits: int) -> None:
    if estimate.cached:
        return
    if mode == "manual":
        raise TakeError("Manual mode cannot generate sound effects. Use hybrid or automatic mode.")
    check_budget(
        credits=estimate.credits, remaining=estimate.remaining, unresolved=estimate.unresolved,
        max_credits=max_credits,
    )


def generate_sound_effect(compilation: Compilation, asset: str | SoundEffect, *, max_credits: int) -> Take:
    """Reuse an identical WAV across episodes or make one explicitly capped request."""
    effect = _effect(compilation.plan, asset)
    request = SynthesisRequest.for_effect(effect)
    root = compilation.project_root
    with paid_run(root):
        with TakeLibrary.open(root) as library:
            estimate = _estimate(library, compilation.plan, effect, request)
            validate_sound_effect(estimate, compilation.plan["mode"], max_credits)
            if estimate.cached:
                return estimate.cached
            submission = AudioSubmission.for_effect(request)
            provider = ElevenLabsProvider()
            # A colon cannot occur in a dialogue ID. Reconciliation can use the same ledger and WAV store.
            name = asset if isinstance(asset, str) else request.fingerprint
            if isinstance(asset, str) and asset in compilation.plan.get("episode_sound_effects", ()):
                name = f"{estimate.episode}:{name}"
            request_id = library.spend.reserve(
                estimate.episode, f"sfx:{name}", request.fingerprint, request.payload,
                estimate.credits, estimate.rate["as_of"],
            )
        take, _ = submit_reserved(compilation, provider, request_id, submission)
        return take


def resolve_sound_effects(compilation: Compilation) -> None:
    """Attach the verified asset path and request identity to each generated media cue."""
    plan = compilation.plan
    effects = plan.get("sound_effects", {})
    if not effects:
        return
    resolved = {}
    with TakeLibrary.open(compilation.project_root) as library:
        for name in effects:
            request = SynthesisRequest.for_effect(_effect(plan, name))
            try:
                take = _cached(library, request)
            except TakeError as exc:
                resolved[name] = {"asset_issue": str(exc)}
            else:
                if take:
                    resolved[name] = {"asset_path": take.path.as_posix(), "sound_effect": take.media()}
                else:
                    resolved[name] = {
                        "asset_issue": f"missing sound effect {name!r}. Run sfx estimate {plan['episode']} {name}."
                    }
    for scene in plan["scenes"]:
        for event in scene["events"]:
            if event.get("asset") in resolved:
                event.update(resolved[event["asset"]])
                if issue := event.get("asset_issue"):
                    plan.setdefault("effect_errors", {})[event["id"]] = issue
