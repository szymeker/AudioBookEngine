"""Version 1 authoring models for the production script and its project."""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Version1 = Annotated[int, Field(ge=1, le=1)]
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")]
NonBlank = Annotated[str, StringConstraints(pattern=r"\S")]
FilePath = Annotated[str, StringConstraints(pattern=r"^[^\x00\r\n]*[^\s\x00][^\x00\r\n]*\z")]
Milliseconds = Annotated[int, Field(ge=0)]
PositiveMilliseconds = Annotated[int, Field(gt=0)]
LineNumber = Annotated[int, Field(gt=0)]
ProductionMode = Literal["manual", "hybrid", "automatic"]
VoiceSettings = dict[str, bool | int | float | str]
ClipMode = Literal["sequential", "overlay"]
MediaTrack = Literal["effects", "signatures", "ambience", "music"]
PanPosition = Annotated[float, Field(ge=-1, le=1)]


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class SourceSpan(StrictModel):
    line: LineNumber
    end_line: LineNumber

    @model_validator(mode="after")
    def check_range(self) -> "SourceSpan":
        if self.end_line < self.line:
            raise ValueError("end_line must be at or after line")
        return self


class Direction(SourceSpan):
    text: NonBlank


class EventBase(StrictModel):
    id: Identifier
    origin: SourceSpan | None = None


class Anchor(StrictModel):
    event: Identifier
    point: Literal["start", "end"] = "start"
    offset_ms: int = 0


class PanMovement(StrictModel):
    start: PanPosition
    end: PanPosition


class ClipEvent(EventBase):
    delay_ms: Milliseconds = 0
    pause_after_ms: Milliseconds = 0
    gain_db: float = 0
    mode: ClipMode = "sequential"
    anchor: Anchor | None = None
    fade_in_ms: Milliseconds = 0
    fade_out_ms: Milliseconds = 0
    reverb: bool = True
    pan: PanPosition | PanMovement | None = None


class Performance(ClipEvent):
    character: Identifier


class Dialogue(Performance):
    type: Literal["dialogue"]
    emotion: Identifier
    text: NonBlank
    required_recording: bool = False
    voice_settings: VoiceSettings = Field(default_factory=dict)
    context: dict[str, str] = Field(default_factory=dict)


class Recording(Performance):
    type: Literal["recording"]
    transcript: NonBlank


class MediaEvent(ClipEvent):
    asset: Identifier
    description: NonBlank | None = None
    duration_ms: PositiveMilliseconds | None = None
    track: Identifier | None = None
    loop: bool = False


class Effect(MediaEvent):
    type: Literal["sfx"]
    mode: ClipMode = Field(...)


class Ambience(MediaEvent):
    type: Literal["ambience"]
    mode: ClipMode = "overlay"


class Music(MediaEvent):
    type: Literal["music"]
    mode: ClipMode = "overlay"


class Pause(EventBase):
    type: Literal["pause"]
    duration_ms: PositiveMilliseconds


class EnvironmentChange(EventBase):
    type: Literal["environment"]
    environment: Identifier


Event = Annotated[
    Dialogue | Recording | Effect | Ambience | Music | Pause | EnvironmentChange,
    Field(discriminator="type"),
]


class Scene(StrictModel):
    id: Identifier
    environment: Identifier
    events: Annotated[list[Event], Field(min_length=1)]
    directions: list[Direction] = Field(default_factory=list)


class DurationTarget(StrictModel):
    min_ms: PositiveMilliseconds
    max_ms: PositiveMilliseconds

    @model_validator(mode="after")
    def check_range(self) -> "DurationTarget":
        if self.max_ms < self.min_ms:
            raise ValueError("max_ms must be at or above min_ms")
        return self


class MusicDucking(StrictModel):
    attenuation_db: Annotated[float, Field(gt=0)]
    attack_ms: Milliseconds = 100
    release_ms: Milliseconds = 250


SHA256 = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class Production(StrictModel):
    schema_version: Version1
    episode: Identifier
    title: NonBlank
    language: Identifier
    mode: ProductionMode | None = None
    duration_target: DurationTarget | None = None
    tracks: dict[Identifier, MediaTrack] = Field(default_factory=dict)
    music_ducking: MusicDucking | None = None
    source_sha256: SHA256 | None = None
    scenes: Annotated[list[Scene], Field(min_length=1)]


class Character(StrictModel):
    name: NonBlank
    voice: NonBlank | None = None
    voice_settings: VoiceSettings | None = None


class Emotion(StrictModel):
    instruction: NonBlank | None = None
    voice_settings: VoiceSettings | None = None


RateAmount = Annotated[Decimal, Field(strict=False, gt=0, max_digits=12, decimal_places=8)]


class CreditPrice(StrictModel):
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
    per_credit: RateAmount


class SynthesisRate(StrictModel):
    as_of: Annotated[date, Field(strict=False)]
    credits_per_character: RateAmount
    price: CreditPrice | None = None


class SynthesisSettings(StrictModel):
    provider: Identifier
    model: NonBlank
    request_format: NonBlank = "wav"
    voice_settings: VoiceSettings = Field(default_factory=dict)
    rates: dict[NonBlank, SynthesisRate] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def default_elevenlabs_model(cls, values: object) -> object:
        if isinstance(values, dict) and values.get("provider") == "elevenlabs" and "model" not in values:
            return {**values, "model": "eleven_v4"}
        return values


class SynthesisBudget(StrictModel):
    episode_max_credits: dict[Identifier, Annotated[int, Field(gt=0)]] = Field(default_factory=dict)
    max_variants_per_line: Annotated[int, Field(gt=0)] | None = None


SoundEffectModel = Literal["eleven_text_to_sound_v2", "eleven_text_to_sound_v3"]


class SoundEffectRate(StrictModel):
    as_of: Annotated[date, Field(strict=False)]
    credits_per_second: RateAmount


class SoundEffect(StrictModel):
    model_config = ConfigDict(frozen=True, revalidate_instances="always")

    text: NonBlank
    duration_ms: Annotated[int, Field(ge=500, le=30_000)]
    model_id: SoundEffectModel = "eleven_text_to_sound_v2"
    prompt_influence: Annotated[float, Field(ge=0, le=1)] = 0.3
    loop: bool = False
    output_format: Literal["mp3_44100_128", "wav_24000", "wav_44100", "wav_48000"] = "mp3_44100_128"


class Asset(StrictModel):
    path: FilePath | None = None
    sound_effect: SoundEffect | None = None

    @model_validator(mode="after")
    def check_source(self) -> "Asset":
        if (self.path is None) == (self.sound_effect is None):
            raise ValueError("specify exactly one of path or sound_effect")
        return self


class Room(StrictModel):
    impulse_response: Identifier
    wet_gain_db: float = 0


class MediaProvenance(StrictModel):
    source: NonBlank
    rights: NonBlank
    synthetic: bool = False


class ReleaseSettings(StrictModel):
    synthetic: bool = False
    cover: FilePath | None = None
    media: dict[SHA256, MediaProvenance] = Field(default_factory=dict)


class ProjectSettings(StrictModel):
    schema_version: Version1
    episodes: dict[Identifier, FilePath]
    title: NonBlank | None = None
    episode_titles: dict[Identifier, NonBlank] = Field(default_factory=dict)
    mode: ProductionMode = "manual"
    synthesis: SynthesisSettings | None = None
    sound_effect_rates: dict[SoundEffectModel, SoundEffectRate] = Field(default_factory=dict)
    budget: SynthesisBudget | None = None
    cast: dict[Identifier, Character] = Field(default_factory=dict)
    emotions: dict[Identifier, Emotion] = Field(default_factory=dict)
    assets: dict[Identifier, Asset] = Field(default_factory=dict)
    episode_assets: dict[Identifier, dict[Identifier, Asset]] = Field(default_factory=dict)
    environments: list[Identifier] = Field(default_factory=lambda: ["studio"])
    rooms: dict[Identifier, Room] = Field(default_factory=dict)
    release: ReleaseSettings | None = None

    @model_validator(mode="after")
    def check_episode_assets(self) -> "ProjectSettings":
        unknown = self.episode_assets.keys() - self.episodes.keys()
        if unknown:
            raise ValueError(f"Unknown episode IDs in episode_assets: {', '.join(sorted(unknown))}")
        return self

    def assets_for_episode(self, episode: str) -> dict[str, Asset]:
        return {**self.assets, **self.episode_assets.get(episode, {})}
