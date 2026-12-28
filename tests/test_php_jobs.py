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


@pytest.mark.parametrize("change", [
    "$nc->settings->setVideoWidth(3840);",
    "rename(\"$nc->videos/$name.trimmed\", \"$nc->videos/$old.trimmed\"); rename(\"$nc->videos/$name.beside\", \"$nc->videos/$old.beside\");",
], ids=["another size", "another version"])
def test_a_cut_copy_is_still_known_as_one_while_the_clip_waits_to_be_stitched_again(app, change):
    assert app(f"""
$clip = $nc->clip('VID_20260101_120000_00_001.insv', null, 'cut');
$name = $nc->store->nameOf($clip);
$old = substr($name, 0, -2) . '-g';
$nc->store->markTrimmed($name, ['start' => 1.0, 'end' => 2.0]);
{change}
return $nc->store->cutOf($clip);
""") == {"start": 1.0, "end": 2.0}


def test_a_cut_copy_is_still_known_as_one_when_its_trim_is_cleared_and_the_whole_is_gone(app):
    assert app("""
$clip = $nc->clip('VID_20260101_120000_00_001.insv', null, 'cut');
$nc->store->markTrimmed($nc->store->nameOf($clip), ['start' => 1.0, 'end' => 2.0]);
$nc->job->queueCut($clip->getId());
$nc->cron();
// Queued to be stitched again; the cut copy stays, and plays, until then.
return [$nc->beside($clip), isset($nc->store->finishedNames()[$nc->store->nameOf($clip)]), $nc->store->cutOf($clip)];
""") == ["cut", False, {"start": 1.0, "end": 2.0}]


def test_a_cut_copy_is_still_known_as_one_while_the_new_whole_copy_waits_to_replace_it(app):
    assert app("""
use OCA\\Golblick\\Service\\VideoStore;
$clip = $nc->clip('VID_20260101_120000_00_001.insv', null, 'cut');
$nc->store->markTrimmed($nc->store->nameOf($clip), ['start' => 1.0, 'end' => 2.0]);
$nc->settings->setVideoWidth(3840);
$new = $nc->store->nameOf($clip);
file_put_contents("$nc->videos/$new.part.mp4", 'whole');
$nc->renderer->finish($new, $clip->getId());
$waiting = [$nc->store->cutOf($clip), $nc->store->cutOf(VideoStore::beside($clip))];
$nc->renderer->publish($clip, $new);
return [...$waiting, $nc->store->cutOf(VideoStore::beside($clip))];
""") == [None, {"start": 1.0, "end": 2.0}, None]


def test_a_copy_that_cant_be_saved_doesnt_hold_up_the_others(app):
    assert app("""
$stuck = $nc->clip('VID_20260101_120000_00_001.insv', 'first');
$other = $nc->clip('VID_20260101_120000_00_002.insv', 'second');
Node::$broken = ['VID_20260101_120000_00_001.360.mp4'];
$nc->cron();
$nc->cron();
$nc->cron();
return [$nc->beside($stuck), $nc->beside($other), count(array_filter($nc->log->calls, fn ($call) => $call[0] === 'warning'))];
""") == [None, "second", 1]


def test_a_cut_that_cant_be_saved_is_tried_again_later_not_every_run(app):
    assert app("""
$clip = $nc->clip('VID_20260101_120000_00_001.insv', 'whole');
$nc->views->setTrim($clip, 1.0, 2.0);
$nc->job->queueCut($clip->getId());
Node::$broken = ['VID_20260101_120000_00_001.360.mp4'];
$busy = 0;
for ($i = 0; $i < 6; ++$i) {
    $nc->cron();
    $busy += $nc->current() === null ? 0 : 1;
}
Node::$broken = [];
$nc->config->values['video_kept'] = json_encode([$clip->getId() => time() - 1]);
$nc->cron();
$nc->cron();
return [$busy, $nc->beside($clip)];
""") == [1, "cut"]


def test_a_cut_that_a_restart_interrupts_is_started_again(app):
    # The full copy is in the app's data, and the one next to the clip was cut to an earlier trim.
    assert app("""
$clip = $nc->clip('VID_20260101_120000_00_001.insv', 'whole', 'cut before');
$nc->store->markTrimmed($nc->store->nameOf($clip), ['start' => 0.5, 'end' => 2.0]);
$nc->views->setTrim($clip, 1.0, 2.0);
$nc->job->queueCut($clip->getId());
$nc->cron();
$nc->interrupt($clip);
$nc->run();    // finds neither the process nor its result, and starts it again
$nc->cron();
return $nc->beside($clip);
""") == "cut"


def test_a_trim_changed_while_saving_next_to_clips_is_off_is_cut_once_it_is_on(app):
    assert app("""
$clip = $nc->clip('VID_20260101_120000_00_001.insv', null, 'whole');
$nc->settings->setFlag('video_beside', false);
$nc->views->setTrim($clip, 1.0, 2.0);
$nc->job->queueCut($clip->getId());
$nc->cron();
$nc->settings->setFlag('video_beside', true);
$nc->cron();
$nc->cron();
return $nc->beside($clip);
""") == "cut"


def test_a_clip_that_couldnt_be_opened_for_a_moment_isnt_remembered_as_unsteadyable(app):
    assert app("""
$clip = $nc->clip('VID_20260101_120000_00_001.insv');
Node::$broken = [$clip->getName()];
$first = $nc->motion->track($clip);
$cached = array_keys($nc->config->folders['motion']->files ?? []);
return [$first, $cached];
""") == [None, []]


def test_a_motion_track_whose_bytes_are_gone_is_worked_out_again(app):
    assert app("""
$clip = $nc->clip('VID_20260101_120000_00_001.insv');
$nc->motion->track($clip);
$folder = $nc->config->folders['motion'];
$name = array_key_first($folder->files);
$folder->files[$name] = new class {
    public function getContent(): string {
        throw new Exception();
    }
};
return [$nc->motion->track($clip), $folder->files[$name]->getContent()];
""") == [None, "{}"]


def test_a_view_set_while_a_clips_default_is_worked_out_is_kept(app):
    assert app("""
$clip = $nc->clip('VID_20260101_120000_00_001.insv');
Node::$onOpen = static fn () => $nc->views->set($clip, 30.0, 0.0, null);
$nc->views->get($clip, true);
Node::$onOpen = null;
return $nc->views->get($clip, true)['longitude'];
""") == 30


def test_a_view_set_just_as_a_clips_default_is_written_is_kept(app):
    assert app("""
$clip = $nc->clip('VID_20260101_120000_00_001.insv');
$nc->config->newFolder('views')->onWrite = static fn () => $nc->views->set($clip, 30.0, 0.0, null);
$nc->views->get($clip, true);
return $nc->views->get($clip, true)['longitude'];
""") == 30


def test_a_default_view_isnt_kept_when_the_clip_couldnt_be_opened(app):
    assert app("""
$clip = $nc->clip('VID_20260101_120000_00_001.insv');
Node::$broken = [$clip->getName()];
$nc->views->get($clip, true);
return $nc->config->folders['views']->files;
""") == []


def test_a_stitch_that_cant_start_leaves_no_work_files(app):
    assert app("""
$clip = $nc->clip('VID_20260101_120000_00_001.insv');
$name = $nc->store->nameOf($clip);
mkdir("$nc->videos/$name.tables");
file_put_contents("$nc->videos/$name.tables/x0.pgm", 'table');
$nc->store->markRange($name, ['start' => 1.0, 'end' => 2.0]);
$nc->cron();
return [array_keys($nc->job->failed()) === [$name], glob("$nc->videos/*")];
""") == [True, []]


def test_the_saved_copies_thumbnails_are_dropped_once_not_at_every_repair(app):
    assert app("""
use OCA\\Golblick\\Migration\\RefreshCopyThumbnails;
eval('namespace OC\\\\Preview; class PreviewService {}');
$service = new Anything(['getAvailablePreviewsForFile' => fn () => ['preview']]);
$copy = $nc->clip('VID_20260101_120000_00_001.insv', null, $nc->spherical());
$step = new RefreshCopyThumbnails($nc->job, $nc->config, new Anything(['get' => fn () => $service]), $nc->log);
$step->run(new Anything());
$step->run(new Anything());
return count(array_filter($service->calls, fn ($call) => $call[0] === 'deletePreview'));
""") == 1
