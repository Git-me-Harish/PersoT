from pathlib import Path

import pytest
from orbit_api.registry import SpecialistRegistry


def test_registry_updates_are_atomic_and_versioned(tmp_path: Path) -> None:
    def write(name: str, version: int, limit: int) -> None:
        directory = tmp_path / name
        directory.mkdir(exist_ok=True)
        (directory / "agent.yaml").write_text(
            f"name: {name}\nversion: {version}\nworkflow: orbit.test.v1\nkind: collector\nconcurrency: {limit}\n",
            encoding="utf-8",
        )

    write("first", 1, 0)
    with pytest.raises(ValueError):
        SpecialistRegistry(tmp_path)
    write("first", 1, 1)
    registry = SpecialistRegistry(tmp_path)
    initial = registry.snapshot()
    write("first", 2, 3)
    write("second", 1, 0)
    assert registry.snapshot() == initial
    write("second", 1, 1)
    updated = registry.snapshot()
    assert updated["first"].concurrency == 3 and "second" in updated
    write("first", 1, 1)
    assert registry.snapshot() == updated
