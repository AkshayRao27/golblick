"""The public switch for spheres holds for Memories' links too."""

import php_app
import pytest

NEXTCLOUD = php_app.BOOTSTRAP.parent / "nextcloud.php"
STUBS = php_app.BOOTSTRAP.parent / "memories_zoom.php"

SCRIPT = """
use OCA\\Golblick\\Middleware\\MemoriesZoom;
use OCA\\Golblick\\Service\\PanoramaStore;
use OCA\\Golblick\\Service\\Settings;

[$signedIn, $public] = $in;
$photo = $nc->folder->newFile('photo.insp', 'x');
$nc->settings->setFlag('sphere_public', $public);
$nc->config->newFolder('zoom')->newFile(PanoramaStore::entryNameFor($photo->getId(), 'etag', 4096), 'panorama');
$tree = new Anything(['getFirstNodeById' => static fn () => $photo, 'getUserFolder' => static fn () => new Anything(['getFirstNodeById' => static fn () => $photo])]);
$session = new Anything(['getUser' => static fn () => $signedIn ? $nc->user : null]);
$request = new class implements OCP\\IRequest {
    public function getParam(string $key) { return '1'; }
};
$middleware = new MemoriesZoom($request, $tree, $session, new PanoramaStore($nc->config, $nc->settings),
    $nc->settings, $nc->views, new Anything());
$original = new OCP\\AppFramework\\Http\\Response();

return $middleware->afterController(new OCA\\Memories\\Controller\\ImageController(), 'decodable', $original) !== $original;
"""


@pytest.mark.parametrize(("signed_in", "public", "replaced"), [
    (False, False, False), (False, True, True), (True, False, True),
], ids=["visitor, switched off", "visitor, switched on", "signed in, switched off"])
def test_a_visitor_gets_the_panorama_only_while_public_spheres_are_on(tmp_path, signed_in, public, replaced):
    script = (f"require_once {str(STUBS)!r};\nrequire_once {str(NEXTCLOUD)!r};\n"
              f"$nc = new Nextcloud({str(tmp_path)!r});\n{SCRIPT}")
    assert php_app.run(script, [signed_in, public]) is replaced
