"""Versioned tool grants for the read-only repository adapter."""

import logging
from importlib.resources.abc import Traversable
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError


class ReadManifest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: str
    version: Annotated[int, Field(gt=0)]
    role: Annotated[str, Field(min_length=1)]
    tools: list[str]
    risk_ceiling: Literal["tier0_read"]


class ReadGrants:
    def __init__(self, path: Traversable, *, agent: str, tool: str) -> None:
        self.path = path
        self.agent = agent
        self.tool = tool
        self._last_read = path.read_bytes()
        self._active = self._parse(self._last_read)

    def _parse(self, raw: bytes) -> ReadManifest:
        data = YAML(typ="safe").load(raw)
        manifest = ReadManifest.model_validate(data)
        if manifest.name != self.agent or set(manifest.tools) - {self.tool}:
            raise ValueError("Manifest exceeds the host grant")
        return manifest

    def permits(self, agent: str, tool: str) -> bool:
        try:
            raw = self.path.read_bytes()
            if raw != self._last_read:
                self._last_read = raw
                candidate = self._parse(raw)
                if (
                    candidate != self._active
                    and candidate.version <= self._active.version
                ):
                    raise ValueError("Changed manifest requires a higher version")
                self._active = candidate
        except (OSError, YAMLError, ValueError):
            logging.getLogger(__name__).error(
                "%s manifest reload failed. Retaining version %d.",
                self.agent,
                self._active.version,
            )
        return agent == self._active.name and tool in self._active.tools


class RepositoryGrants(ReadGrants):
    def __init__(self, path: Traversable) -> None:
        super().__init__(
            path, agent="repository-reader", tool="github.repository_counts"
        )
