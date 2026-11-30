"""Every climate command to a room device must pass the hold gate."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).parent.parent / "custom_components" / "roommind"

# These only command radiator valves or the boiler, which cannot be held.
UNGATED = {
    "control/direct_valve.py",
    "managers/boiler_manager.py",
    "managers/valve_manager.py",
    "utils/climate_commands.py",
}
# The service domain is a variable here; neither can command a held device.
VARIABLE_DOMAIN = {"managers/air_quality_manager.py", "managers/dehumidifier_manager.py", "managers/boiler_manager.py"}


def _raw_service_domains(path: Path) -> list[tuple[int, str | None]]:
    found: list[tuple[int, str | None]] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "async_call":
            domain = node.args[0] if node.args else None
            found.append((node.lineno, domain.value if isinstance(domain, ast.Constant) else None))
    return found


def test_no_climate_command_bypasses_the_hold_gate():
    bypasses = []
    for path in sorted(ROOT.rglob("*.py")):
        name = path.relative_to(ROOT).as_posix()
        for line, domain in _raw_service_domains(path):
            if domain == "climate" and name not in UNGATED:
                bypasses.append(f"{name}:{line} sends climate commands directly")
            if domain is None and name not in VARIABLE_DOMAIN | UNGATED:
                bypasses.append(f"{name}:{line} uses a variable service domain")
    assert bypasses == []
