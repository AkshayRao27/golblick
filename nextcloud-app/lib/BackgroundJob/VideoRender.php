<?php

declare(strict_types=1);

/**
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

namespace OCA\Golblick\BackgroundJob;

use OCA\Golblick\AppInfo\Application;
use OCA\Golblick\Insta360\FormatError;
use OCA\Golblick\Preview\Insta360Video;
use OCA\Golblick\Service\BakeQueue;
use OCA\Golblick\Service\Settings;
use OCA\Golblick\Service\StitchQueue;
use OCA\Golblick\Service\VideoRenderer;
use OCA\Golblick\Service\VideoStore;
use OCA\Golblick\Service\ViewStore;
use OCP\AppFramework\Utility\ITimeFactory;
use OCP\BackgroundJob\TimedJob;
use OCP\DB\QueryBuilder\IQueryBuilder;
use OCP\Files\Config\IUserMountCache;
use OCP\Files\File;
use OCP\Files\IMimeTypeLoader;
use OCP\Files\IRootFolder;
use OCP\IAppConfig;
use OCP\IDBConnection;
use OCP\IUser;
use Psr\Log\LoggerInterface;

/**
 * Renders stitched copies of Insta360 videos, one at a time, newest first.
 *
 * Off by default. A render takes hours for a long clip, far longer than a
 * cron run, so this only ever starts one (VideoRenderer runs ffmpeg detached
 * at the lowest priority) and on each later run checks whether it has
 * finished; then it moves the result into place and starts the next. What is
 * running is kept in app config, so a run picks up where the last one left
 * off; a render that disappeared without finishing (a restart) is tried once
 * more, and one that fails twice, or a file that can't be rendered at all,
 * is remembered and skipped until the cache is cleared.
 *
 * With a GPU worker that can stitch, the stitching itself goes to the worker
 * (VideoRenderer, StitchQueue); a clip the worker fails on is stitched again
 * here, on the CPU, rather than given up on.
 *
 * With stitching hours set, new clips start only within them, and copies
 * are only saved next to their clips within them: moving a copy writes up to
 * a few GB into the user's folder, the biggest burst of disk writes in the
 * whole job. Whatever is running when the hours end is still finished and
 * collected; its copy waits in the app's data until they come round again.
 *
 * A trimmed clip's copy next to it is cut to the trim, one clip per run, in
 * the same slot: the full copy stays in the app's data so the trim can
 * change, and a clip whose full copy is gone is stitched again (cutOne()).
 *
 * Only clips' first files: a OneR or X3 clip's _00_ file (its _10_ partner
 * is read alongside it), and an X5's only file. Proxies (LRV_) are skipped.
 * Files are opened through a user who has them mounted, as Prerender does.
 */
final class VideoRender extends TimedJob {
	private const MASTER = '/^VID_\d{8}_\d{6}_00_\d+(?:\(\d+\))?\.insv$/i';

	public function __construct(
		ITimeFactory $time,
		private Settings $settings,
		private VideoStore $store,
		private VideoRenderer $renderer,
		private ViewStore $views,
		private BakeQueue $bake,
		private StitchQueue $stitch,
		private IAppConfig $appConfig,
		private IDBConnection $db,
		private IMimeTypeLoader $mimeTypes,
		private IUserMountCache $mounts,
		private IRootFolder $rootFolder,
		private LoggerInterface $logger,
	) {
		parent::__construct($time);
		// Shorter than any cron's period, so every pass looks in: at the same
		// period as cron, passes get skipped and a finished bake waits.
		$this->setInterval(60);
		$this->setTimeSensitivity(self::TIME_INSENSITIVE);
	}

	protected function run($argument): void {
		$current = $this->current();
		if ($current !== null && !$this->collect($current)) {
			return;   // still rendering
		}
		if (!$this->settings->flag('video_render')) {
			$this->note('Stitching is off.');
			return;
		}
		if (!$this->store->isUsable()) {
			$this->note("The app's data folder can't be written to.");
			return;
		}
		if (!$this->settings->inVideoHours()) {
			$this->note('Outside the stitching hours.');
			return;
		}
		$this->startNext();
	}

	/**
	 * What the job decided on its recent runs, newest first. A run that
	 * starts nothing leaves no other trace, so without this a clip that
	 * waited a day for no visible reason can't be explained afterwards.
	 *
	 * @return list<array{at: int, what: string}>
	 */
	public function trace(): array {
		$trace = json_decode($this->appConfig->getValueString(Application::APP_ID, 'video_trace', '[]'), true);

		return \is_array($trace) ? array_values($trace) : [];
	}

	/**
	 * Adds to the trace only when the decision changes, so a job that runs
	 * every minute writes when something happens, not every minute.
	 * Returns whether it was new.
	 */
	private function note(string $what): bool {
		$trace = $this->trace();
		if (($trace[0]['what'] ?? null) === $what) {
			return false;
		}
		array_unshift($trace, ['at' => time(), 'what' => $what]);
		$this->appConfig->setValueString(Application::APP_ID, 'video_trace', json_encode(\array_slice($trace, 0, 20)));

		return true;
	}

	/** @return array{fileid: int, name: string, deadline: int, started?: int, attempts: int, guards?: bool, seam?: string, phase?: string, steadied?: bool, clip?: string, duration?: float}|null */
	public function current(): ?array {
		$state = json_decode($this->appConfig->getValueString(Application::APP_ID, 'video_current', ''), true);

		return \is_array($state) ? $state : null;
	}

	/** @return array<string, string> entry name => why it was given up on */
	public function failed(): array {
		$failed = json_decode($this->appConfig->getValueString(Application::APP_ID, 'video_failed', '{}'), true);

		return \is_array($failed) ? $failed : [];
	}

	/** Forget the failures, so they are tried again (the settings page does this when clearing). */
	public function forgetFailures(): void {
		$this->appConfig->deleteKey(Application::APP_ID, 'video_failed');
		$this->appConfig->deleteKey(Application::APP_ID, 'video_cpu');
		$this->appConfig->deleteKey(Application::APP_ID, 'video_kept');
	}

	/** How long to wait before saving a copy next to its clip again after it couldn't be, in seconds. */
	private const KEEP = 3600;

	/** @return array<int, int> clips' file ids => until when their copies stay in the app's data, for one that couldn't be saved */
	private function kept(): array {
		$kept = json_decode($this->appConfig->getValueString(Application::APP_ID, 'video_kept', '[]'), true);

		return \is_array($kept) ? array_filter($kept, static fn ($until): bool => \is_int($until) && $until > time()) : [];
	}

	/**
	 * $fileId's copy couldn't be saved next to it, say because the folder is
	 * read-only: leave it for a while, or every run would try it again, cut
	 * and all, and never get to the next one.
	 */
	private function keep(int $fileId, string $why): void {
		$this->appConfig->setValueString(Application::APP_ID, 'video_kept', json_encode([$fileId => time() + self::KEEP] + $this->kept()));
		$this->logger->warning("golblick: $why", ['app' => 'golblick']);
	}

	/** @return array<string, true> entries the GPU worker failed on, which are stitched on the CPU instead */
	private function cpuOnly(): array {
		$names = json_decode($this->appConfig->getValueString(Application::APP_ID, 'video_cpu', '[]'), true);

		return \is_array($names) ? array_fill_keys(array_filter($names, 'is_string'), true) : [];
	}

	/** Returns whether the slot is free now. */
	private function collect(array $current): bool {
		if (($current['phase'] ?? 'render') === 'cut') {
			return $this->collectCut($current);
		}
		if (($current['phase'] ?? 'render') === 'bake') {
			return $this->collectBake($current);
		}
		if (($current['phase'] ?? 'render') === 'gpu') {
			return $this->collectStitch($current);
		}
		$status = $this->renderer->status($current['name']);
		if ($status['state'] === 'running') {
			if (time() <= $current['deadline']) {
				return false;
			}
			$this->renderer->abandon($current['name']);
			$status = ['state' => 'failed', 'detail' => 'took longer than its time limit and was stopped'];
		}

		if ($status['state'] === 'done') {
			try {
				$this->renderer->finish($current['name'], $current['fileid']);
				$this->logger->info('golblick: stitched video ' . $current['name']
					. (!empty($current['guards']) ? ' (lens guards detected)' : '')
					. (isset($current['seam']) ? ', seam: ' . $current['seam'] : ''), ['app' => 'golblick']);
				if ($this->startBake($current)) {
					return false;   // the slot stays taken until the worker is done
				}
				$this->besideClip($current['fileid'], $current['name']);
			} catch (FormatError $e) {
				$this->fail($current['name'], $e->getMessage());
			}
		} elseif ($status['state'] === 'lost' && $current['attempts'] < 2) {
			$this->renderer->abandon($current['name']);
			$this->appConfig->setValueString(Application::APP_ID, 'video_retry', $current['name']);
		} else {
			$this->renderer->abandon($current['name']);
			$this->fail($current['name'], $status['detail']);
		}
		$this->appConfig->deleteKey(Application::APP_ID, 'video_current');

		return true;
	}

	/**
	 * With baking on and a GPU worker there, hand it the finished copy and
	 * keep the slot for it. Returns whether a bake was started.
	 */
	private function startBake(array $current): bool {
		if (!$this->settings->flag('video_bake')) {
			return false;
		}
		$file = $this->open($current['fileid']);
		try {
			if ($file === null || !$this->bake->start($current['name'], $file, $this->settings->videoWidth(), $current['first'] ?? 0)) {
				return false;
			}
		} catch (FormatError $e) {
			$this->logger->warning('golblick: could not hand ' . $current['name'] . ' to the GPU worker: ' . $e->getMessage(), ['app' => 'golblick']);
			return false;
		}
		// As long again as the render was allowed, which is far more than a GPU needs.
		$span = max(3600, $current['deadline'] - ($current['started'] ?? $current['deadline']));
		$this->appConfig->setValueString(Application::APP_ID, 'video_current', json_encode(
			['phase' => 'bake', 'deadline' => time() + $span, 'baking' => time()] + $current));

		return true;
	}

	/**
	 * A bake that ends either way still leaves a playable copy: a failed one
	 * keeps the copy as rendered, which the player steadies itself.
	 */
	private function collectBake(array $current): bool {
		$name = $current['name'];
		$status = $this->bake->status($name);
		if ($status['state'] === 'running') {
			if (time() <= $current['deadline']) {
				return false;
			}
			$status = ['state' => 'failed', 'detail' => 'took longer than its time limit'];
		}
		if ($status['state'] === 'done') {
			try {
				$this->bake->finish($name);
				$this->logger->info("golblick: baked the steadying into $name", ['app' => 'golblick']);
			} catch (FormatError $e) {
				$this->bake->abandon($name);
				$this->logger->warning("golblick: kept $name unbaked: " . $e->getMessage(), ['app' => 'golblick']);
			}
		} else {
			$this->bake->abandon($name);
			$this->logger->warning("golblick: kept $name unbaked: " . $status['detail'], ['app' => 'golblick']);
		}
		$this->besideClip($current['fileid'], $name);
		$this->appConfig->deleteKey(Application::APP_ID, 'video_current');

		return true;
	}

	/**
	 * A stitch on the GPU worker. A finished one is steadied already when
	 * baking was on, so it goes straight to its clip's folder; one that failed
	 * is stitched again on the CPU, on a later run.
	 */
	private function collectStitch(array $current): bool {
		$name = $current['name'];
		$status = $this->stitch->status($name);
		if ($status['state'] === 'running') {
			if (time() <= $current['deadline']) {
				return false;
			}
			$status = ['state' => 'failed', 'detail' => 'took longer than its time limit'];
		}
		$this->appConfig->deleteKey(Application::APP_ID, 'video_current');
		if ($status['state'] === 'done') {
			try {
				$this->stitch->finish($name);
				$this->store->dropOthers($current['fileid'], $name);
				$this->logger->info("golblick: stitched video $name on the GPU"
					. (!empty($current['steadied']) ? ', steadied' : '')
					. (!empty($current['guards']) ? ' (lens guards detected)' : '')
					. (isset($current['seam']) ? ', seam: ' . $current['seam'] : ''), ['app' => 'golblick']);
				$this->besideClip($current['fileid'], $name);

				return true;
			} catch (FormatError $e) {
				$status['detail'] = $e->getMessage();
			}
		}
		$this->stitch->abandon($name);
		$cpu = array_keys($this->cpuOnly());
		$cpu[] = $name;
		$this->appConfig->setValueString(Application::APP_ID, 'video_cpu', json_encode(array_values(array_unique($cpu))));
		$this->logger->warning("golblick: the GPU worker couldn't stitch $name, so it will be stitched on the CPU: " . $status['detail'], ['app' => 'golblick']);

		return true;
	}

	/**
	 * With "save next to the clip" on, move a finished copy into its clip's
	 * folder. A copy that can't go there stays in the app's data, still
	 * playable from Files, and the reason is logged.
	 */
	private function besideClip(int $fileId, string $name): void {
		// Outside the stitching hours the copy stays in the app's data, and
		// moveOneBeside() moves it once they begin.
		if (!$this->settings->flag('video_beside') || !$this->settings->inVideoHours()) {
			return;
		}
		$file = $this->open($fileId, $user);
		if ($file === null) {
			return;
		}
		$trim = $this->views->trim($file);
		$range = $this->store->rangeOf($name);
		if ($trim !== null && $range === null) {
			$this->queueCut($fileId);
			return;
		}
		try {
			$this->renderer->publish($file, $name, $user);
		} catch (FormatError $e) {
			$this->keep($fileId, "kept $name in app data: " . $e->getMessage());
			return;
		}
		// Stitched from the part kept, which has changed since.
		if ($range !== null && ($trim === null || !self::sameTrim($trim, $range))) {
			$this->queueCut($fileId);
		}
	}

	/**
	 * Copies made before "save next to the clip" was switched on, moved over
	 * one per run, current versions only. Returns whether one was moved.
	 */
	private function moveOneBeside(): bool {
		if (!$this->settings->flag('video_beside')) {
			return false;
		}
		$width = $this->settings->videoWidth();
		$root = $this->store->root();
		$kept = $this->kept();
		foreach (glob(($root ?? '/nonexistent') . "/*-$width" . VideoStore::VERSION . '.mp4') ?: [] as $path) {
			$name = basename($path, '.mp4');
			if (str_ends_with($name, '.part') || !preg_match('/^(\d+)-/', $name, $m)) {
				continue;
			}
			// A trimmed clip's full copy, kept in here next to its cut one.
			if ($this->store->isBeside($name) || isset($kept[(int)$m[1]])) {
				continue;
			}
			$file = $this->open((int)$m[1]);
			if ($file === null || VideoStore::nameFor($file->getId(), $file->getEtag(), $width) !== $name) {
				continue;
			}
			$this->besideClip($file->getId(), $name);

			return true;
		}

		return false;
	}

	private function startNext(): void {
		if ($this->cutOne()) {
			return;
		}
		$this->moveOneBeside();
		$finished = $this->store->finishedNames();
		$failed = $this->failed();
		$width = $this->settings->videoWidth();
		$retry = $this->appConfig->getValueString(Application::APP_ID, 'video_retry', '');
		$cpu = $this->cpuOnly();

		$unopened = [];
		foreach ($this->candidates() as $row) {
			$name = VideoStore::nameFor($row['fileid'], $row['etag'], $width);
			if (isset($finished[$name]) || isset($failed[$name])) {
				continue;
			}
			$file = $this->open($row['fileid']);
			if ($file === null) {
				$unopened[] = $row['name'] . ' (file id ' . $row['fileid'] . ')';
				continue;
			}
			try {
				$started = $this->renderer->start($file, !isset($cpu[$name]), $this->partToStitch($file));
			} catch (\Throwable $e) {
				$this->renderer->discard($name);
				$this->fail($name, self::reason($e), $e);
				continue;   // nothing was started; try the next one
			}
			$this->appConfig->setValueString(Application::APP_ID, 'video_current', json_encode([
				'phase' => $started['gpu'] ? 'gpu' : 'render',
				'steadied' => $started['steadied'],
				'fileid' => $row['fileid'],
				'name' => $started['name'],
				'deadline' => $started['deadline'],
				'started' => time(),
				'attempts' => $retry === $started['name'] ? 2 : 1,
				'guards' => $started['guards'],
				'seam' => $started['seam'],
				// For the settings page: which clip, and how long it is.
				'clip' => $file->getName(),
				'duration' => $started['duration'],
				'first' => $started['first'],
			]));
			$this->appConfig->deleteKey(Application::APP_ID, 'video_retry');
			$this->note('Started ' . $file->getName() . '.' . $this->skipped($unopened));

			return;
		}
		$this->note('Nothing left to stitch.' . $this->skipped($unopened));
	}

	/**
	 * The part of $file to stitch: only its trim when that's all that will be
	 * kept, a trimmed clip whose owner let the rest go (ViewStore::dropsCut)
	 * with copies saved next to clips. Otherwise all of it, which a trim is
	 * then cut from, so the trim can still be made longer.
	 *
	 * @return array{start: float, end: float}|null
	 */
	private function partToStitch(File $file): ?array {
		return $this->settings->flag('video_beside') && $this->views->dropsCut($file) ? $this->views->trim($file) : null;
	}

	/** Have $fileId's copy next to it brought into line with its trim, on a coming run. */
	public function queueCut(int $fileId): void {
		$queue = $this->cutQueue();
		if (!\in_array($fileId, $queue, true)) {
			$queue[] = $fileId;
			$this->appConfig->setValueString(Application::APP_ID, 'video_cut', json_encode($queue));
		}
	}

	/** @return list<int> */
	private function cutQueue(): array {
		$queue = json_decode($this->appConfig->getValueString(Application::APP_ID, 'video_cut', '[]'), true);

		return \is_array($queue) ? array_values(array_filter($queue, 'is_int')) : [];
	}

	/**
	 * Bring the first queued clip's copy next to it into line with its trim:
	 * cut it from the full copy, or put the full copy back once the trim is
	 * cleared. Returns whether a cut was started, which takes the slot.
	 */
	private function cutOne(): bool {
		$queue = $this->cutQueue();
		$fileId = array_values(array_diff($queue, array_keys($this->kept())))[0] ?? null;
		// With saving next to the clips off they wait, for when it's on again.
		if ($fileId === null || !$this->settings->flag('video_beside')) {
			return false;
		}
		$this->appConfig->setValueString(Application::APP_ID, 'video_cut', json_encode(array_values(array_diff($queue, [$fileId]))));
		$file = $this->open($fileId, $user);
		$root = $this->store->root();
		if ($file === null || $root === null) {
			return false;
		}
		$name = $this->store->nameOf($file);
		$full = "$root/$name.mp4";
		if (!$this->store->isBeside($name) && !is_file($full)) {
			return false;   // not stitched at this size yet; besideClip() queues it again when it is
		}
		if (is_file($full) && $this->store->rangeOf($name) !== null) {
			// Stitched from the part kept and still in here: next to the clip, it's the cut copy.
			try {
				$this->renderer->publish($file, $name, $user);
			} catch (FormatError $e) {
				$this->queueCut($fileId);
				$this->keep($fileId, "kept $name in app data: " . $e->getMessage());
				return false;
			}
		}
		$trim = $this->views->trim($file);
		// What the copy next to the clip was cut to, unless that one is only waiting to be replaced.
		$cut = $this->store->isBeside($name) ? $this->store->trimmedOf($name) : null;
		try {
			if ($trim === null) {
				if (is_file($full)) {
					$this->renderer->publish($file, $name, $user);
					$this->note('Put the whole of ' . $file->getName() . ' back next to it.');
				} elseif ($cut !== null) {
					$this->stitchAgain($file, 'its trim was cleared and its full copy is gone');
				}
				return false;
			}
			if ($cut !== null && self::sameTrim($cut, $trim)) {
				$this->dropFull($file, $name);
				return false;
			}
			$offset = 0.0;
			if (!is_file($full)) {
				$beside = VideoStore::beside($file);
				$local = $beside === null ? null : VideoStore::localPath($beside);
				if ($local !== null && $cut === null) {
					// The copy next to the clip is still whole: keep it in here before cutting it.
					if (!@copy($local, "$full.part") || !@rename("$full.part", $full)) {
						@unlink("$full.part");
						throw new FormatError('could not keep the full copy in the app\'s data');
					}
				} elseif ($local !== null && $trim['start'] >= $cut['start'] && $trim['end'] <= $cut['end']) {
					$full = $local;
					$offset = $cut['start'];
				} else {
					$this->stitchAgain($file, 'its full copy is gone');
					return false;
				}
			}
			$this->renderer->startCut($name, $full, $offset, $trim);
		} catch (FormatError $e) {
			$this->logger->warning('golblick: could not cut ' . $file->getName() . ' to its trim: ' . $e->getMessage(), ['app' => 'golblick']);
			return false;
		}
		$retry = $this->appConfig->getValueString(Application::APP_ID, 'video_retry', '') === VideoRenderer::cutName($name);
		if ($retry) {
			$this->appConfig->deleteKey(Application::APP_ID, 'video_retry');
		}
		$length = $trim['end'] - $trim['start'];
		$this->appConfig->setValueString(Application::APP_ID, 'video_current', json_encode([
			'phase' => 'cut', 'fileid' => $fileId, 'name' => $name, 'trim' => $trim,
			// As a render, twelve times as long as the video, and at least half an hour.
			'deadline' => time() + max(1800, (int)(12 * $length)), 'started' => time(),
			'clip' => $file->getName(), 'duration' => $length,
			'attempts' => $retry ? 2 : 1,
		]));
		$this->note('Cutting the copy of ' . $file->getName() . ' to its trim.');

		return true;
	}

	/** @param array{start: float, end: float} $a @param array{start: float, end: float} $b */
	private static function sameTrim(array $a, array $b): bool {
		return abs($a['start'] - $b['start']) < 0.0005 && abs($a['end'] - $b['end']) < 0.0005;
	}

	/**
	 * Delete $file's full copy from the app's data if its owner chose to let
	 * the parts its trim leaves out go (ViewStore::dropsCut). Widening the
	 * trim then stitches the clip again.
	 */
	private function dropFull(File $file, string $name): void {
		$full = $this->store->root() . "/$name.mp4";
		if ($this->views->dropsCut($file) && is_file($full) && @unlink($full)) {
			$this->note('Deleted the trimmed segments from ' . $file->getName() . '.');
		}
	}

	/** Forget $file's copy next to it, so the job stitches the clip again; that copy stays until the new one replaces it. */
	private function stitchAgain(File $file, string $why): void {
		$this->store->dropMarkers($file->getId());
		$this->logger->info('golblick: will stitch ' . $file->getName() . " again: $why", ['app' => 'golblick']);
	}

	private function collectCut(array $current): bool {
		$name = $current['name'];
		$work = VideoRenderer::cutName($name);
		$status = $this->renderer->status($work);
		if ($status['state'] === 'running') {
			if (time() <= $current['deadline']) {
				return false;
			}
			$status = ['state' => 'failed', 'detail' => 'took longer than its time limit'];
		}
		$file = $status['state'] === 'done' ? $this->open($current['fileid'], $user) : null;
		if ($file !== null) {
			try {
				$this->renderer->publishCut($file, $name, $current['trim'], $user);
				$this->logger->info("golblick: cut the copy of $name to its trim", ['app' => 'golblick']);
				$now = $this->views->trim($file);
				if ($now === null || !self::sameTrim($now, $current['trim'])) {
					$this->queueCut($current['fileid']);   // the trim changed while it was being cut
				} else {
					$this->dropFull($file, $name);
				}
			} catch (FormatError $e) {
				$status = ['state' => 'unsaved', 'detail' => $e->getMessage()];
			}
		}
		if ($status['state'] === 'lost' && ($current['attempts'] ?? 1) < 2) {
			$this->renderer->abandon($work);
			$this->appConfig->setValueString(Application::APP_ID, 'video_retry', $work);
			$this->queueCut($current['fileid']);
		} elseif ($status['state'] !== 'done' || $file === null) {
			$this->renderer->abandon($work);
			if ($status['state'] === 'unsaved') {
				$this->queueCut($current['fileid']);
			}
			$this->keep($current['fileid'], "could not cut the copy of $name to its trim: " . ($status['detail'] ?: 'the clip could not be opened'));
		}
		$this->appConfig->deleteKey(Application::APP_ID, 'video_current');

		return true;
	}

	/** The clips this run passed over because no user could open them, logged once while it lasts. */
	private function skipped(array $unopened): string {
		$logged = $this->appConfig->getValueString(Application::APP_ID, 'video_unopened', '');
		if ($unopened === []) {
			if ($logged !== '') {
				$this->appConfig->deleteKey(Application::APP_ID, 'video_unopened');
			}
			return '';
		}
		$what = ' Passed over ' . \count($unopened) . " that no user's folder could open: " . implode(', ', \array_slice($unopened, 0, 5))
			. (\count($unopened) > 5 ? ', …' : '') . '.';
		$key = implode(',', $unopened);
		if ($logged !== $key) {
			$this->appConfig->setValueString(Application::APP_ID, 'video_unopened', $key);
			$this->logger->warning('golblick: ' . trim($what), ['app' => 'golblick']);
		}

		return $what;
	}

	/** $e, if given, goes to the log with its trace; $why is what the settings page shows. */
	private function fail(string $name, string $why, ?\Throwable $e = null): void {
		$failed = $this->failed();
		$failed[$name] = substr($why, 0, 300);
		$this->appConfig->setValueString(Application::APP_ID, 'video_failed', json_encode($failed));
		$this->logger->warning("golblick: could not stitch video $name: $why", ['app' => 'golblick'] + ($e === null ? [] : ['exception' => $e]));
	}

	/**
	 * $e's message or, since Nextcloud's file exceptions often carry none, its
	 * class and the line of this app that led to it.
	 */
	private static function reason(\Throwable $e): string {
		$message = trim($e->getMessage());
		if ($message !== '') {
			return $message;
		}
		[$file, $line] = [$e->getFile(), $e->getLine()];
		foreach ($e->getTrace() as $frame) {
			if (str_starts_with($frame['file'] ?? '', \dirname(__DIR__) . '/')) {
				[$file, $line] = [$frame['file'], $frame['line'] ?? 0];
				break;
			}
		}

		return (new \ReflectionClass($e))->getShortName() . ' with no message, from ' . basename($file) . ':' . $line;
	}

	/**
	 * The clips still to stitch at the current size, and their size on disk,
	 * both lens files counted: everything not done, given up on, or rendering.
	 *
	 * @return array{clips: int, bytes: int}
	 */
	public function queue(): array {
		$finished = $this->store->finishedNames();
		$failed = $this->failed();
		$current = $this->current()['name'] ?? null;
		$width = $this->settings->videoWidth();
		$clips = $bytes = 0;
		foreach ($this->candidates() as $row) {
			$name = VideoStore::nameFor($row['fileid'], $row['etag'], $width);
			if (isset($finished[$name]) || isset($failed[$name]) || $name === $current) {
				continue;
			}
			$clips++;
			$bytes += $row['size'];
		}

		return ['clips' => $clips, 'bytes' => $bytes];
	}

	/**
	 * Every clip's first file, newest first. Only under files/, as in Prerender.
	 * `size` adds the second lens file of a OneR or X3 clip, which is half of it.
	 *
	 * @return list<array{fileid: int, etag: string, size: int, name: string}>
	 */
	public function candidates(): array {
		$qb = $this->db->getQueryBuilder();
		$qb->select('fileid', 'etag', 'name', 'size', 'parent')
			->from('filecache')
			->where($qb->expr()->iLike('name', $qb->createNamedParameter('%.insv')))
			->andWhere($qb->expr()->like('path', $qb->createNamedParameter('files/%')))
			->andWhere($qb->expr()->in('mimetype', $qb->createNamedParameter($this->insvTypes(), IQueryBuilder::PARAM_INT_ARRAY)))
			->orderBy('mtime', 'DESC')
			->addOrderBy('fileid', 'DESC');
		$result = $qb->executeQuery();
		$rows = $partners = [];
		while ($row = $result->fetch()) {
			$name = (string)$row['name'];
			if (preg_match(self::MASTER, $name)) {
				$rows[] = ['fileid' => (int)$row['fileid'], 'etag' => (string)$row['etag'], 'size' => (int)$row['size'], 'name' => $name,
					'key' => $row['parent'] . '/' . strtolower(preg_replace('/_00_/', '_', $name, 1))];
			} elseif (preg_match('/^VID_\d{8}_\d{6}_10_\d+\.insv$/i', $name)) {
				$partners[$row['parent'] . '/' . strtolower(preg_replace('/_10_/', '_', $name, 1))] = (int)$row['size'];
			}
		}
		$result->closeCursor();

		return array_map(static function (array $row) use ($partners): array {
			$row['size'] += $partners[$row['key']] ?? 0;
			unset($row['key']);

			return $row;
		}, $rows);
	}

	/**
	 * The ids of the .insv types already in the database. getId() would add
	 * a type that isn't, so another app's type is only looked up.
	 *
	 * @return list<int>
	 */
	private function insvTypes(): array {
		$ids = [$this->mimeTypes->getId(Insta360Video::MIME)];
		foreach (array_slice(Insta360Video::MIMES, 1) as $mime) {
			if ($this->mimeTypes->exists($mime)) {
				$ids[] = $this->mimeTypes->getId($mime);
			}
		}

		return $ids;
	}

	/**
	 * Deletes the copies saved next to their clips, through the Files API so
	 * they go to the trash bin where there is one, and drops their markers, so
	 * with stitching and saving on they're made again. Only a <clip>.360.mp4
	 * next to a clip that is marked as 360° video goes: a file of the user's
	 * own that happens to have that name and isn't one is left alone.
	 *
	 * The copies exist only because Memories lists nothing else; see
	 * AGENT-NOTES.md on pulsejet/memories#1739 before building on this.
	 *
	 * @return array{removed: int, bytes: int}
	 */
	public function deleteBeside(): array {
		$removed = $bytes = 0;
		foreach ($this->besideCopies() as $fileId => $copy) {
			$size = $copy->getSize();
			try {
				$copy->delete();
			} catch (\Throwable $e) {
				$this->logger->warning('golblick: could not delete ' . $copy->getPath() . ': ' . $e->getMessage(), ['app' => 'golblick']);
				continue;
			}
			$removed++;
			$bytes += $size;
			$this->store->dropMarkers($fileId);
			$this->store->dropTrimmed($fileId);
		}

		return ['removed' => $removed, 'bytes' => $bytes];
	}

	/**
	 * Each registered clip's copy saved next to it, if it's marked as 360°
	 * video, keyed by the clip's file id.
	 *
	 * @return \Generator<int, File>
	 */
	public function besideCopies(): \Generator {
		foreach ($this->candidates() as $row) {
			$clip = $this->open($row['fileid']);
			$copy = $clip === null ? null : VideoStore::beside($clip);
			if ($copy !== null && VideoStore::isSphericalVideo($copy)) {
				yield $row['fileid'] => $copy;
			}
		}
	}

	/** The file $id, as the first user it's mounted for sees it; $user is set to that user. */
	private function open(int $id, ?IUser &$user = null): ?File {
		foreach ($this->mounts->getMountsForFileId($id) as $mount) {
			try {
				$node = $this->rootFolder->getUserFolder($mount->getUser()->getUID())->getFirstNodeById($id);
				if ($node instanceof File) {
					$user = $mount->getUser();
					return $node;
				}
			} catch (\Throwable $e) {
			}
		}

		return null;
	}
}
