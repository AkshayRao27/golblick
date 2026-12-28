"""The Nextcloud app's sphere player in a headless Chrome: tests/overlay/overlay.test.mjs."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]

if not (shutil.which("node") and shutil.which("google-chrome")):
    pytest.skip("needs node and Chrome", allow_module_level=True)
if not (ROOT / "nextcloud-app/node_modules/esbuild").is_dir():
    pytest.skip("needs `npm ci` in nextcloud-app/", allow_module_level=True)

TESTS = ROOT / "tests/overlay/overlay.test.mjs"
NAMES = [name.replace("\\'", "'") for name in re.findall(r"^test\('((?:[^'\\]|\\.)*)'", TESTS.read_text(), re.M)]


@pytest.fixture(scope="module")
def results():
    ran = subprocess.run(["node", "--test", "--test-reporter=tap", str(TESTS)], capture_output=True, text=True, timeout=120)
    return ran.stdout


@pytest.mark.parametrize("name", NAMES)
def test_overlay(name, results):
    assert re.search(rf"^\s*ok \d+ - {re.escape(name)}$", results, re.M), results
