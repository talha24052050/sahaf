"""Ortak test fixture'ları."""

from __future__ import annotations

from pathlib import Path

import pytest

from sahaf_ai.config import Settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """tmp_path köklü, gizli anahtarsız Settings."""
    data = tmp_path / "data"
    return Settings(
        data_dir=data,
        db_path=data / "sahaf.db",
        media_dir=data / "media",
        export_dir=data / "exports",
    )
