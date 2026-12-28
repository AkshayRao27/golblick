"""Runs the Nextcloud app's own PHP, so a test can hold it against the library.

Skips where there is no ``php``.  The script gets ``$in``, whatever the test
passes, and returns what the test gets back, both as JSON.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

BOOTSTRAP = Path(__file__).parent / "php" / "bootstrap.php"


def run(script: str, given=None, memory: str = "256M", timeout: float = 60.0):
    if shutil.which("php") is None:
        pytest.skip("no php here")
    code = (f"require {str(BOOTSTRAP)!r};\n$in = json_decode(stream_get_contents(STDIN), true);\n"
            f"echo json_encode((static function () use ($in) {{\n{script}\n}})(), JSON_THROW_ON_ERROR);")
    # Names at the top of the script, as a file would have them.
    uses = "".join(line + "\n" for line in script.splitlines() if line.startswith("use "))
    code = uses + code.replace(uses, "")
    result = subprocess.run(["php", "-d", f"memory_limit={memory}", "-d", "display_errors=stderr", "-r", code],
                            input=json.dumps(given), capture_output=True, text=True, timeout=timeout)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)
