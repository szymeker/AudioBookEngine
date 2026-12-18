"""Browser-facing Studio v1 request and response models."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from audiobook_engine.script import Identifier, NonBlank, ProductionMode, SHA256, StrictModel

ProjectID = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
MediaID = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
Title = Annotated[NonBlank, StringConstraints(strip_whitespace=True, max_length=200)]
NewEpisodeID = Annotated[Identifier, StringConstraints(max_length=80)]


class CastMember(StrictModel):
    name: NonBlank
    voice: NonBlank | None = None


class EpisodeSummary(StrictModel):
    id: Identifier
    title: str


class ProjectSummary(StrictModel):
    id: ProjectID
    title: str
    mode: ProductionMode


class ProjectDetails(ProjectSummary):
    revision: SHA256
    cast: dict[Identifier, CastMember]
    episodes: list[EpisodeSummary]


class ProjectIssue(StrictModel):
    id: ProjectID
    code: str
    message: str


class ProjectList(StrictModel):
    projects: list[ProjectSummary]
    issues: list[ProjectIssue]


class ProjectCreate(StrictModel):
    title: Title
    mode: ProductionMode = "manual"


class RevisionRequest(StrictModel):
    revision: SHA256


class ProjectUpdate(RevisionRequest):
    title: Title | None = None
    mode: ProductionMode | None = None
    cast: dict[Identifier, CastMember] | None = None

    @model_validator(mode="after")
    def require_changes(self) -> "ProjectUpdate":
        if self.title is None and self.mode is None and self.cast is None:
            raise ValueError("Provide a title, production mode or cast to update.")
        return self


class EpisodeAdd(RevisionRequest):
    id: NewEpisodeID
    title: Title


class EpisodeRename(RevisionRequest):
    title: Title


class EpisodeOrder(RevisionRequest):
    episode_ids: list[Identifier]


class ScriptSave(RevisionRequest):
    production: dict
    markdown: str | None = None


class ScriptImport(StrictModel):
    format: Literal["markdown", "yaml"]
    text: str
    markdown: str | None = None


class MediaUpload(StrictModel):
    id: MediaID
    content_type: str
    size_bytes: int
    frames: int
    channels: int
    sample_rate: int


class FieldIssue(StrictModel):
    path: list[str | int]
    code: str
    message: str
    line: int | None = None


class ScriptOptions(StrictModel):
    speakers: dict[str, str]
    emotions: list[str]
    environments: list[str]
    assets: list[str]


class ImportedScript(StrictModel):
    production: dict
    issues: list[FieldIssue]


class EpisodeScript(StrictModel):
    revision: SHA256
    title: str
    mode: ProductionMode
    production: dict | None
    yaml: str | None
    options: ScriptOptions
    issues: list[FieldIssue]


class RegisterAsset(RevisionRequest):
    media_id: MediaID
    name: Identifier


TakeID = Annotated[int, Field(gt=0, lt=2**53)]


class TakeChange(RevisionRequest):
    action: Literal["import", "select", "lock", "unlock"]
    media_id: MediaID | None = None
    take_id: TakeID | None = None
    label: Title | None = None

    @model_validator(mode="after")
    def check_fields(self) -> "TakeChange":
        importing = self.action == "import"
        if importing != (self.media_id is not None) or importing != (self.label is not None):
            raise ValueError("An import requires a media ID and a file name.")
        if (self.action == "select") != (self.take_id is not None):
            raise ValueError("Selection requires a take ID.")
        return self


class TakeCandidate(StrictModel):
    id: TakeID
    origin: Literal["override", "synthesis"]
    label: str | None
    compatible: bool


class CueTakes(StrictModel):
    candidates: list[TakeCandidate]
    active_id: TakeID | None
    locked: bool
    issue: str | None


class AuditionRequest(RevisionRequest):
    cue_id: Identifier
    take_id: TakeID | None = None


class SynthesisReview(RevisionRequest):
    line_id: Identifier | None = None
    variants: Annotated[int, Field(ge=1, lt=2**31)] = 1


class CreditAuthorization(StrictModel):
    max_credits: Annotated[int, Field(gt=0, lt=2**53)]


class ReviewLine(StrictModel):
    id: Identifier
    variants: int
    credits: int | None


class SynthesisQuote(StrictModel):
    id: MediaID
    lines: list[ReviewLine]
    credits: int | None
    remaining: int | None
    price: str | None
    currency: str | None
    issue: str | None


class SynthesisStatus(StrictModel):
    id: MediaID
    status: Literal["review", "running", "cancelling", "cancelled", "completed", "failed"]
    message: str | None


RenderKind = Literal["scene", "episode", "release"]
RenderState = Literal["queued", "running", "cancelling", "cancelled", "completed", "failed"]


class RenderRequest(RevisionRequest):
    kind: RenderKind
    scene_id: Identifier | None = None

    @model_validator(mode="after")
    def check_scene(self) -> "RenderRequest":
        if (self.kind == "scene") != (self.scene_id is not None):
            raise ValueError("Provide a scene ID for a scene preview.")
        return self


class RenderIssue(StrictModel):
    cue_id: Identifier
    message: str


class RenderStatus(StrictModel):
    id: MediaID
    kind: RenderKind
    scene_id: Identifier | None
    status: RenderState
    phase: str
    message: str | None = None
    issues: list[RenderIssue] = Field(default_factory=list)
    report: dict = Field(default_factory=dict)
    files: list[str] = Field(default_factory=list)
    build_id: SHA256 | None = None
    outdated: bool = False
    approved: bool = False
    exported: bool = False


class MixApproval(RevisionRequest):
    reviewer: Title
    notes: Annotated[str, StringConstraints(max_length=4000)] | None = None
    listened: Literal[True]


class ErrorDetail(StrictModel):
    code: str
    message: str
    fields: list[FieldIssue] = Field(default_factory=list)


class ErrorResponse(StrictModel):
    error: ErrorDetail


class StudioError(Exception):
    def __init__(self, status: int, code: str, message: str, *fields: FieldIssue):
        super().__init__(message)
        self.status = status
        self.detail = ErrorDetail(code=code, message=message, fields=list(fields))
