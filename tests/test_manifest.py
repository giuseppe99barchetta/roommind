"""Manifest settings that control how Home Assistant starts RoomMind."""

import json
from pathlib import Path

import pytest


@pytest.mark.asyncio
async def test_roommind_starts_after_the_schedules_it_reads():
    """Otherwise the first cycle can run before schedule.get_schedule exists, with the wrong targets."""
    manifest = Path(__file__).parents[1] / "custom_components" / "roommind" / "manifest.json"
    assert "schedule" in json.loads(manifest.read_text())["after_dependencies"]
