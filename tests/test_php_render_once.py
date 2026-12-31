"""Requests arriving together for one panorama render it once."""

import php_app
import pytest
from conftest import write_file
from test_insta360_preview import nv12_record

from golblick.vendors.insta360 import preview

STUBS = php_app.BOOTSTRAP.parent / "render_once.php"

SCRIPT = """
use OCA\\Golblick\\Service\\PanoramaStore;
use OCA\\Golblick\\Service\\Settings;

if (!extension_loaded('gd')) {
    return null;
}
[$path, $busy, $appears] = $in;
$config = new class implements OCP\\IAppConfig, OCP\\IConfig {
    public function getValueString(string $app, string $key, string $default = '') { return $default; }
};
$folder = new class implements OCP\\Files\\SimpleFS\\ISimpleFolder, OCP\\Files\\IAppData {
    public array $files = [];
    public function getFolder(string $name) { return $this; }
    public function getFile(string $name) {
        if (!isset($this->files[$name])) {
            throw new OCP\\Files\\NotFoundException();
        }
        return new class($this->files[$name]) {
            public function __construct(private string $content) {}
            public function getContent() { return $this->content; }
        };
    }
    public function fileExists(string $name) { return isset($this->files[$name]); }
    public function getDirectoryListing() { return []; }
    public function newFile(string $name, string $content) { $this->files[$name] = $content; }
};
// Someone else holds the lock for $busy tries; with $appears, they have cached their render by then.
$locks = new class($busy, $appears, $folder) implements OCP\\Lock\\ILockingProvider {
    public array $log = [];
    public function __construct(private int $busy, private bool $appears, private object $folder) {}
    public function acquireLock(string $path, int $type) {
        if ($this->busy-- > 0) {
            $this->log[] = 'busy';
            throw new OCP\\Lock\\LockedException($path);
        }
        if ($this->appears) {
            $this->folder->files['7-etag-4096-f.jpg'] = 'the other render';
        }
        $this->log[] = "locked $path";
    }
    public function releaseLock(string $path, int $type) { $this->log[] = "released $path"; }
};
$file = new class($path) implements OCP\\Files\\File {
    public function __construct(private string $path) {}
    public function getId() { return 7; }
    public function getEtag() { return 'etag'; }
    public function getName() { return 'photo.insp'; }
    public function getPath() { return $this->path; }
    public function getExtension() { return 'insp'; }
    public function fopen(string $mode) { return fopen($this->path, $mode); }
};
$store = new PanoramaStore($folder, new Settings($config, $config), $locks, new class implements Psr\\Log\\LoggerInterface {
    public function __call(string $name, array $arguments) {}
});
if (property_exists($store, 'lockWait')) {
    $store->lockWait = 0.5;
}
$got = $store->get($file);

return [$got === null ? null : ($got === 'the other render' ? 'theirs' : bin2hex(substr($got, 0, 2))), $locks->log,
    count($folder->files)];
"""


def _get(tmp_path, busy, appears):
    path = write_file(tmp_path / "photo.insp", [(preview.PREVIEW, nv12_record(64, 32))])
    answer = php_app.run(f"require_once {str(STUBS)!r};\n{SCRIPT}", [str(path), busy, appears])
    if answer is None:
        pytest.skip("php has no gd here")
    return answer


def test_the_render_happens_under_the_files_own_lock(tmp_path):
    assert _get(tmp_path, 0, False) == ["ffd8", ["locked golblick/panorama/7", "released golblick/panorama/7"], 1]


def test_a_request_that_waited_takes_what_the_other_rendered(tmp_path):
    got, log, _ = _get(tmp_path, 2, True)
    assert got == "theirs"
    assert log == ["busy", "busy", "locked golblick/panorama/7", "released golblick/panorama/7"]


def test_a_lock_that_stays_taken_is_answered_without_a_render(tmp_path):
    got, log, cached = _get(tmp_path, 10**6, False)
    assert got is None and cached == 0 and set(log) == {"busy"}
