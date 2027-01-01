"""Load a complete specialist routing snapshot before publishing it to intake."""

import logging
from importlib.resources.abc import Traversable

from orbit_workflows.routes import Routes, SpecialistRoute
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError


class SpecialistRegistry:
    def __init__(self, root: Traversable) -> None:
        self.root = root
        self._history: Routes = {}
        self._active = self._load()
        self._history.update(self._active)

    def _load(self) -> Routes:
        routes: Routes = {}
        for directory in self.root.iterdir():
            if not directory.is_dir():
                continue
            raw = directory.joinpath("agent.yaml").read_bytes()
            route = SpecialistRoute.model_validate(YAML(typ="safe").load(raw))
            if route.name != directory.name:
                raise ValueError("Specialist name must match its directory")
            previous = self._history.get(route.name)
            if previous and previous != route and route.version <= previous.version:
                raise ValueError("Changed specialist route requires a higher version")
            routes[route.name] = route
        return routes

    def snapshot(self) -> Routes:
        try:
            candidate = self._load()
        except (OSError, ValueError, YAMLError):
            logging.getLogger(__name__).error(
                "Invalid specialist registry. Keeping last accepted routes."
            )
        else:
            self._active = candidate
            self._history.update(candidate)
        return self._active.copy()
