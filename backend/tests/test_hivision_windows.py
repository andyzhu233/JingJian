"""Regression cases for the project's installed, pinned Hivision snapshot."""

import json
import runpy
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "models/hivision/source"
SCRIPT = ROOT / "scripts/download_models.py"
MODULE = "hivision/plugin/beauty/whitening.py"
FIXED = "default_lut = cv2.imdecode("
PREVIOUS = 'default_lut = cv2.imread(os.path.join(base_dir, "lut/lut_origin.png"))'


def install(path, *flags):
    argv = [str(SCRIPT), "--target-root", str(path), "--only", "hivision-source", *flags]
    with patch.object(sys, "argv", argv), patch("requests.get", side_effect=AssertionError("network")):
        runpy.run_path(str(SCRIPT), run_name="__main__")


def test_lookup_table_in_unicode_path(tmp_path):
    directory = tmp_path / "中文目录" / "证件照片"
    root = shutil.copytree(SOURCE, directory)
    lut = root / "hivision/plugin/beauty/lut/lut_origin.png"
    expected = cv2.imdecode(np.frombuffer(lut.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
    # Emulate a Windows OpenCV build with a narrow filename API, on every OS.
    with patch.object(cv2, "imread", return_value=None):
        mod = runpy.run_path(str(root / MODULE))
    np.testing.assert_array_equal(mod["default_lut"], expected)


def test_known_old_snapshot_is_upgraded_offline_and_modified_source_is_preserved(tmp_path):
    directory = tmp_path / "当前用户"
    root = shutil.copytree(SOURCE, directory / "models/hivision/source")
    meta = json.loads((ROOT / "models/manifest.json").read_text(encoding="utf8"))["hivision_source"]
    file = root / MODULE
    old = file.read_text(encoding="utf8")
    patched = next(line for line in old.splitlines() if line.startswith(FIXED))
    previous = old.replace(patched, PREVIOUS).encode("utf8")
    file.write_bytes(previous)
    changes = root / "LOCAL_CHANGES.txt"
    changes.write_bytes(
        "".join(
            line
            for line in meta["local_changes"].splitlines(True)
            if not line.startswith("- Windows:")
        ).encode("utf8")
    )
    with pytest.raises(ValueError):
        install(directory, "--check-only")
    assert file.read_bytes() == previous
    install(directory, "--offline")
    install(directory, "--check-only")
    assert file.read_bytes() == (SOURCE / MODULE).read_bytes()
    assert changes.read_bytes() == (SOURCE / "LOCAL_CHANGES.txt").read_bytes()
    file.write_bytes(b"# user customization")
    with pytest.raises(ValueError):
        install(directory, "--offline")
    assert file.read_bytes() == b"# user customization"


def test_missing_archive_never_accesses_network_offline(tmp_path):
    with pytest.raises(ValueError, match="offline"):
        install(tmp_path, "--offline")
