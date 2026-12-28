"""The Nextcloud app's video job and its stores, run by the ``php`` command against a stand-in for Nextcloud."""

import php_app
import pytest

NEXTCLOUD = php_app.BOOTSTRAP.parent / "nextcloud.php"


@pytest.fixture
def app(tmp_path):
    def run(script: str):
        return php_app.run(f"require_once {str(NEXTCLOUD)!r};\n$nc = new Nextcloud({str(tmp_path)!r});\n{script}")

    return run


def test_a_trimmed_clips_copy_is_cut_and_put_back_whole(app):
    assert app("""
$clip = $nc->clip('VID_20260101_120000_00_001.insv', 'whole');
$nc->views->setTrim($clip, 1.0, 2.0);
$nc->cron();   // finds the trimmed clip's copy and queues its cut
$nc->cron();   // starts the cut
$nc->cron();   // collects it
$cut = [$nc->beside($clip), $nc->store->cutOf($clip), $nc->store->cutOf(\\OCA\\Golblick\\Service\\VideoStore::beside($clip))];
$nc->views->clearTrim($clip);
$nc->job->queueCut($clip->getId());
$nc->cron();
return [...$cut, $nc->beside($clip), $nc->current()];
""") == ["cut", None, {"start": 1.0, "end": 2.0}, "whole", None]


def test_a_process_that_isnt_the_render_isnt_taken_for_it(app):
    # After a restart, the pid a render left behind can belong to anything.
    assert app("""
$other = proc_open(['sleep', '30'], [], $pipes);
$pid = proc_get_status($other)['pid'];
file_put_contents("$nc->videos/100-etag-2880-h.pid", $pid);
$state = $nc->renderer->status('100-etag-2880-h')['state'];
$nc->renderer->abandon('100-etag-2880-h');
usleep(100000);
$alive = proc_get_status($other)['running'];
proc_terminate($other);
return [$state, $alive];
""") == ["lost", True]


def test_the_render_itself_is_still_found_and_stopped(app):
    assert app("""
file_put_contents(dirname($nc->videos, 3) . '/bin/ffmpeg', "#!/bin/sh\\nsleep 5\\n");
$nc->renderer->startCut('100-etag-2880-h', "$nc->videos/100-etag-2880-h.mp4", 0.0, ['start' => 1.0, 'end' => 2.0]);
$name = '100-etag-2880-h.cutting';
for ($i = 0; $i < 100 && !@file_get_contents("$nc->videos/$name.pid"); ++$i) {
    usleep(20000);
}
$pid = (int)file_get_contents("$nc->videos/$name.pid");
$state = $nc->renderer->status($name)['state'];
$nc->renderer->abandon($name);
usleep(200000);
return [$state, is_dir("/proc/$pid")];
""") == ["running", False]
