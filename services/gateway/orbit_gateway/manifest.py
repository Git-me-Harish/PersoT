"""Versioned tool grants for the read-only repository adapter."""

import logging
from importlib.resources.abc import Traversable
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError


class RepositoryManifest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: Literal["repository-reader"]
    version: Annotated[int, Field(gt=0)]
    role: Annotated[str, Field(min_length=1)]
    tools: list[Literal["github.repository_counts"]]
    risk_ceiling: Literal["tier0_read"]


class RepositoryGrants:
    def __init__(self, path: Traversable) -> None:
        self.path = path
        self._last_read = path.read_bytes()
        self._active = self._parse(self._last_read)

    @staticmethod
    def _parse(raw: bytes) -> RepositoryManifest:
        data = YAML(typ="safe").load(raw)
        return RepositoryManifest.model_validate(data)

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
                "Repository manifest reload failed. Retaining version %d.",
                self._active.version,
            )
        return agent == self._active.name and tool in self._active.tools
