"""What the app keeps for a file goes once the file is gone, and nothing else does."""

import php_app

NEXTCLOUD = php_app.BOOTSTRAP.parent / "nextcloud.php"

SCRIPT = """
use OCA\\Golblick\\BackgroundJob\\CacheCleanup;
use OCA\\Golblick\\Service\\CacheSweeper;

$file = $nc->clip('VID_20260101_120000_00_001.insv', 'copy');
$kept = $file->getId();
$gone = 777777;   // no file has this id
foreach (['zoom' => ['%d-etag-4096-f.jpg'], 'views' => ['%d.json', '%d.default.json'], 'motion' => ['%d-etag-v9.json']] as $folder => $names) {
    foreach ($names as $name) {
        foreach ([$kept, $gone] as $id) {
            ($nc->config->folders[$folder] ?? $nc->config->newFolder($folder))->newFile(sprintf($name, $id), 'x');
        }
    }
}
$nc->config->folders['zoom']->newFile('not-ours.jpg', 'x');
foreach (['mp4', 'beside', 'shutter', 'progress'] as $suffix) {
    file_put_contents("$nc->videos/$gone-etag-2880-h.$suffix", 'x');
}
mkdir("$nc->videos/$gone-etag-2880-h.tables");
file_put_contents("$nc->videos/$gone-etag-2880-h.tables/map.pgm", 'x');
file_put_contents("$nc->videos/worker.json", '{}');
// A link with a matching name is left alone, and so is what it points to.
mkdir("$nc->videos/../outside");
file_put_contents("$nc->videos/../outside/precious", 'x');
symlink("$nc->videos/../outside", "$nc->videos/$gone-link-2880-h.stitch");

// The file cache holds the clip and nothing else.
$db = new class([$kept]) implements OCP\\IDBConnection {
    private array $asked = [];
    public function __construct(private array $existing) {}
    public function __call(string $name, array $arguments) {
        if ($name === 'createNamedParameter') {
            $this->asked = $arguments[0];
        }
        if ($name === 'executeQuery') {
            $rows = array_map(static fn (int $id) => ['fileid' => $id], array_values(array_intersect($this->asked, $this->existing)));
            return new Anything(['fetch' => static function () use (&$rows) {
                return array_shift($rows) ?? false;
            }]);
        }
        return $this;
    }
};
$job = new CacheCleanup(new Anything(), new CacheSweeper($nc->config, $nc->store), $nc->job, $db, new Anything());
(new ReflectionMethod($job, 'run'))->invoke($job, null);

$left = [];
foreach ($nc->config->folders as $folder => $entries) {
    foreach (array_keys($entries->files) as $name) {
        $left[] = "$folder/$name";
    }
}
foreach (array_diff(scandir($nc->videos), ['.', '..']) as $name) {
    $left[] = "videos/$name";
}
sort($left);

return [$left, str_replace((string)$kept, 'KEPT', $left), is_file("$nc->videos/../outside/precious"), $gone];
"""


def test_the_daily_job_drops_only_what_belongs_to_deleted_files(tmp_path):
    _, left, precious, gone = php_app.run(
        f"require_once {str(NEXTCLOUD)!r};\n$nc = new Nextcloud({str(tmp_path)!r});\n{SCRIPT}")
    kept = [name for name in left if "KEPT" in name]
    assert len(kept) == 5  # a panorama, two views, a track and the stitched copy
    assert sorted(set(left) - set(kept)) == [f"videos/{gone}-link-2880-h.stitch", "videos/worker.json", "zoom/not-ours.jpg"]
    assert precious
