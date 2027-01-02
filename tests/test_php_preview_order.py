"""Nextcloud tries the preview providers of a type in order of the length of their patterns, longest first."""

import json
import shutil
import subprocess

import php_app
import pytest

STUBS = php_app.BOOTSTRAP.parent / "preview_order.php"

# The pattern of Nextcloud's Imaginary provider, as of 35: every type it takes, image/jpeg among them.
IMAGINARY = r"/(image\/(bmp|x-bitmap|png|jpeg|gif|heic|heif|svg\+xml|tiff|webp)|application\/illustrator)/"

SCRIPT = f"""require_once {str(STUBS)!r};
$context = new class implements OCP\\AppFramework\\Bootstrap\\IRegistrationContext {{
    public array $patterns = [];
    public function __call(string $name, array $arguments) {{
        if ($name === 'registerPreviewProvider') {{
            $this->patterns[$arguments[0]] = $arguments[1];
        }}
    }}
}};
(new OCA\\Golblick\\AppInfo\\Application())->register($context);
$provider = new OCA\\Golblick\\Preview\\Insta360();
$pattern = $context->patterns[OCA\\Golblick\\Preview\\Insta360::class];
return [
    'length' => strlen($pattern),
    'pattern' => $pattern,
    'same' => $pattern === $provider->getMimeType(),
    'matches' => array_values(array_filter($in, static fn (string $type) => preg_match($pattern, $type) === 1)),
    'takes' => array_values(array_filter(['a.insp', 'a.INSP', 'a.jpg'], static fn (string $name) => $provider->isAvailable(
        new class($name) implements OCP\\Files\\FileInfo {{
            public function __construct(private string $name) {{}}
            public function getExtension() {{ return pathinfo($this->name, PATHINFO_EXTENSION); }}
        }}))),
];
"""


def test_the_photo_provider_is_tried_before_imaginary_for_its_own_files_only():
    answer = php_app.run(SCRIPT, ["image/jpeg", "image/jpg", "image/jpeg2", "ximage/jpeg", "image/png"])
    assert answer["length"] > len(IMAGINARY) == 92
    assert answer["same"]
    assert answer["matches"] == ["image/jpeg"]
    assert answer["takes"] == ["a.insp", "a.INSP"]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_pattern_is_one_a_browser_can_compile():
    """Nextcloud's viewer makes a RegExp of every provider's pattern; one that throws stops it opening any picture."""
    pattern = php_app.run(SCRIPT, [])["pattern"]
    script = (
        "const r = new RegExp(JSON.parse(process.argv[1]).replace(/^\\/|\\/$/g, ''), 'i');"
        "console.log(JSON.stringify(['image/jpeg', 'image/heic', 'image/png'].filter(t => t.match(r))));"
    )
    done = subprocess.run(["node", "-e", script, json.dumps(pattern)], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == ["image/jpeg"]
