"""Estimate and generate sound effects for a Studio episode."""

from os.path import relpath

from audiobook_engine.compiler import Compilation
from audiobook_engine.script import SoundEffect
from audiobook_engine.sound_effects import estimate_sound_effect, generate_sound_effect, validate_sound_effect
from audiobook_engine.studio.contracts import EffectGeneration, EffectQuote, EffectRequest, GeneratedEffect, StudioError
from audiobook_engine.studio.media import check_state
from audiobook_engine.studio.scripts import EpisodeScripts, _conflict
from audiobook_engine.studio.workspace import _Project
from audiobook_engine.take_library import TakeError


class StudioEffects:
    def __init__(self, scripts: EpisodeScripts):
        self.scripts = scripts
        self.workspace = scripts.workspace

    def _prepare(
        self, project: _Project, episode_id: str, request: EffectRequest,
    ) -> tuple[Compilation, SoundEffect, bool]:
        state = self.scripts._snapshot(project, episode_id)
        if state.revision != request.revision:
            raise _conflict()

        settings = project.settings
        episode_assets = settings.episode_assets.get(episode_id, {})
        asset = settings.assets_for_episode(episode_id).get(request.name)
        if asset is None:
            effect = request.sound_effect
            if effect is None:
                raise StudioError(404, "effect_not_found", "Choose a registered sound effect or enter a new prompt.")
        else:
            effect = asset.sound_effect
            if effect is None or (request.sound_effect is not None and request.sound_effect != effect):
                raise StudioError(409, "asset_exists", "Choose an asset ID that is not already in use.")
        inputs = [project.document.file, state.script, state.source]
        root = project.document.file.path.parent
        check_state(root)

        # A new effect can be generated before a cue or its episode script has been saved.
        plan = {
            "episode": episode_id,
            "mode": (state.production.mode if state.production else None) or settings.mode,
            "budget": settings.budget.model_dump(mode="json") if settings.budget else {},
            "sound_effect_rates": {model: rate.model_dump(mode="json") for model, rate in settings.sound_effect_rates.items()},
            "input_hashes": {relpath(file.path, root): file.sha256 for file in inputs if file},
            "sound_effects": {request.name: effect.model_dump(mode="json")},
            "episode_sound_effects": [request.name] if asset is None or request.name in episode_assets else [],
        }
        return Compilation(root, state.path.parent / "output", plan, ""), effect, asset is None

    def review(self, project_id: str, episode_id: str, request: EffectRequest) -> EffectQuote:
        with self.workspace.locked_project(project_id) as project:
            compilation, effect, _ = self._prepare(project, episode_id, request)
            estimate = estimate_sound_effect(compilation, request.name)
        issue = None
        try:
            validate_sound_effect(estimate, compilation.plan["mode"], max(1, estimate.credits or 0))
        except TakeError as exc:
            issue = str(exc)
        return EffectQuote(
            sound_effect=effect, credits=estimate.credits, remaining=estimate.remaining,
            take_id=estimate.cached.id if estimate.cached else None, issue=issue,
        )

    def generate(self, project_id: str, episode_id: str, request: EffectGeneration) -> GeneratedEffect:
        with self.workspace.locked_project(project_id) as project:
            compilation, effect, is_new = self._prepare(project, episode_id, request)
        take = generate_sound_effect(compilation, request.name, max_credits=request.max_credits)

        with self.workspace.locked_project(project_id) as project:
            if self.scripts._snapshot(project, episode_id).revision != request.revision:
                raise _conflict()
            if is_new:
                values = project.document.value
                episode_assets = values.get("episode_assets", {})
                assets = episode_assets.get(episode_id, {})
                entry = {"sound_effect": effect.model_dump(mode="json", exclude_defaults=True)}
                updated = {**episode_assets, episode_id: {**assets, request.name: entry}}
                self.workspace._save(project, {**values, "episode_assets": updated})
                project = self.scripts._open(project_id)
            return GeneratedEffect(take_id=take.id, script=self.scripts._response(project, episode_id))
