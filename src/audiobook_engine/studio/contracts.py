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
    production: dict | None
    yaml: str | None
    options: ScriptOptions
    issues: list[FieldIssue]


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
