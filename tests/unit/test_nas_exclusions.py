"""Unit tests for Synology/NAS system directory exclusions in filesystem scans."""
import os

from backend.libraries.filesystem import scan_folder, scan_media_files


def _make_tree(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    (root / "keep").mkdir()
    (root / "keep" / "sub").mkdir()
    (root / "vacation").mkdir()
    (root / "vacation" / "@eaDir").mkdir()  # only a NAS system subdir
    for name in [".rejected", "@Recycle", "#recycle", ".thumbnails", ".Trash", ".Trash-1000", "@SynoConfig", "#x"]:
        (root / name).mkdir()
    (root / "a.jpg").write_bytes(b"fake-image")
    for name in [".DS_Store", "Thumbs.db", "desktop.ini"]:
        (root / name).write_text("x")
    return root


def test_scan_folder_excludes_nas_system_dirs(tmp_path):
    root = _make_tree(tmp_path)
    folders = scan_folder(str(root), "")
    names = {f["name"] for f in folders}
    assert names == {"keep", "vacation"}, names

    keep = [f for f in folders if f["name"] == "keep"][0]
    vacation = [f for f in folders if f["name"] == "vacation"][0]
    # 'keep' has a normal subdir; 'vacation' only has a NAS system subdir
    assert keep["hasChildren"] is True
    assert vacation["hasChildren"] is False


def test_scan_media_files_excludes_nas_system_files(tmp_path):
    root = _make_tree(tmp_path)
    media = scan_media_files(str(root), "")
    assert [m["filename"] for m in media] == ["a.jpg"]
