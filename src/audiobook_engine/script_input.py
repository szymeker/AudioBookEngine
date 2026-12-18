"""Read safe YAML and retain line and column information for diagnostics."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import TypeVar

import yaml
from pydantic import BaseModel, ValidationError
from yaml.constructor import ConstructorError
from yaml.events import AliasEvent
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode


class ScriptError(Exception):
    """A script or one of its inputs could not be compiled."""


def validation_path(error: dict) -> tuple[str | int, ...]:
    path = error["loc"]
    # Pydantic adds the event's union tag to nested field error paths.
    if len(path) > 4 and path[0] == "scenes" and path[2] == "events":
        path = path[:4] + path[5:]
    if error["type"] in ("union_tag_invalid", "union_tag_not_found"):
        path = (*path, "type")
    return path


def markdown_source_name(digest: str) -> str:
    return f"sources/{digest}.md"


@dataclass(frozen=True)
class InputFile:
    path: Path
    data: bytes

    @classmethod
    def read(cls, path: Path) -> "InputFile":
        try:
            return cls(path, path.read_bytes())
        except OSError as exc:
            raise ScriptError(f"{path}: {exc.strerror}") from exc

    def text(self) -> str:
        try:
            return self.data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ScriptError(f"{self.path}: expected UTF-8: {exc.reason}") from exc

    def lines(self) -> list[str]:
        text = self.text().replace("\r\n", "\n").replace("\r", "\n")
        return text.removesuffix("\n").split("\n") if text else []

    @property
    def sha256(self) -> str:
        return sha256(self.data).hexdigest()


class ScriptLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(AliasEvent):
            event = self.peek_event()
            raise ConstructorError(None, None, "YAML aliases are unsupported", event.start_mark)
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        if isinstance(node, MappingNode):
            seen = set()
            for key, _ in node.value:
                if not isinstance(key, ScalarNode) or key.tag != "tag:yaml.org,2002:str":
                    raise ConstructorError(None, None, "expected a string key", key.start_mark)
                if key.value in seen:
                    raise ConstructorError(
                        None, None, f"duplicate key {key.value!r}", key.start_mark
                    )
                seen.add(key.value)
        return super().construct_mapping(node, deep)


Model = TypeVar("Model", bound=BaseModel)


@dataclass(frozen=True)
class YamlInput:
    file: InputFile
    value: object
    node: Node | None

    @classmethod
    def parse(cls, file: InputFile) -> "YamlInput":
        loader = None
        try:
            loader = ScriptLoader(file.text())
            node = loader.get_single_node()
            value = loader.construct_document(node) if node is not None else None
        except yaml.MarkedYAMLError as exc:
            mark = exc.problem_mark
            location = f":{mark.line + 1}:{mark.column + 1}" if mark else ""
            raise ScriptError(f"{file.path}{location}: {exc.problem}") from exc
        except (yaml.YAMLError, ValueError, RecursionError) as exc:
            raise ScriptError(f"{file.path}: could not read YAML: {exc}") from exc
        finally:
            if loader is not None:
                loader.dispose()
        return cls(file, value, node)

    def position(self, path: tuple[str | int, ...]) -> tuple[int, int]:
        node = self.node
        for key in path:
            if isinstance(node, MappingNode):
                child = next((value for name, value in node.value if name.value == key), None)
            elif isinstance(node, SequenceNode) and isinstance(key, int) and key < len(node.value):
                child = node.value[key]
            else:
                child = None
            if child is None:
                break
            node = child
        if node is None:
            return 1, 1
        return node.start_mark.line + 1, node.start_mark.column + 1

    def location(self, *path: str | int) -> str:
        line, column = self.position(path)
        return f"{self.file.path}:{line}:{column}"

    def validate(self, model: type[Model]) -> Model:
        try:
            return model.model_validate(self.value)
        except ValidationError as exc:
            diagnostics = []
            for error in exc.errors(include_url=False, include_input=False):
                path = validation_path(error)
                field = ".".join(map(str, path))
                diagnostics.append(f"{self.location(*path)}: {field or 'document'}: {error['msg']}")
            raise ScriptError("\n".join(diagnostics)) from exc
