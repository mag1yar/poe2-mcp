"""Config discovery must follow the real Windows Documents folder."""

import sys

import pytest

from src.api import game_config_reader as gcr


def _make_config(documents):
    path = documents / gcr._MY_GAMES_SUFFIX
    path.parent.mkdir(parents=True)
    path.write_text("[LOGIN]\n", encoding="utf-8")
    return path


def test_known_folder_wins_over_legacy_candidates(tmp_path, monkeypatch):
    real = _make_config(tmp_path / "OneDrive" / "Документы")
    _make_config(tmp_path / "Documents")
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(gcr, "_windows_documents_dir", lambda: real.parents[2])

    assert gcr.GameConfigReader().config_path == real


def test_legacy_candidates_used_without_known_folder(tmp_path, monkeypatch):
    legacy = _make_config(tmp_path / "Documents")
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("OneDrive", raising=False)
    monkeypatch.setattr(gcr, "_windows_documents_dir", lambda: None)

    assert gcr.GameConfigReader().config_path == legacy


@pytest.mark.skipif(sys.platform != "win32", reason="Windows known-folder API")
def test_windows_documents_dir_returns_existing_folder():
    documents = gcr._windows_documents_dir()

    assert documents is not None and documents.is_dir()
