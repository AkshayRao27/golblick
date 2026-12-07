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
 * Only clips' first files: a OneR or X3 clip's _00_ file (its _10_ partner
 * is read alongside it), and an X5's only file. Proxies (LRV_) are skipped.
 * Files are opened through a user who has them mounted, as Prerender does.
 */
final class VideoRender extends TimedJob {
	private const MASTER = '/^VID_\d{8}_\d{6}_00_\d+\.insv$/i';

	public function __construct(
		ITimeFactory $time,
		private Settings $settings,
		private VideoStore $store,
		private VideoRenderer $renderer,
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
	}

	/** @return array<string, true> entries the GPU worker failed on, which are stitched on the CPU instead */
	private function cpuOnly(): array {
		$names = json_decode($this->appConfig->getValueString(Application::APP_ID, 'video_cpu', '[]'), true);

		return \is_array($names) ? array_fill_keys(array_filter($names, 'is_string'), true) : [];
	}

	/** Returns whether the slot is free now. */
	private function collect(array $current): bool {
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
			if ($file === null || !$this->bake->start($current['name'], $file, $this->settings->videoWidth())) {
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
		try {
			$this->renderer->publish($file, $name, $user);
		} catch (FormatError $e) {
			$this->logger->warning("golblick: kept $name in app data: " . $e->getMessage(), ['app' => 'golblick']);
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
		foreach (glob(($root ?? '/nonexistent') . "/*-$width" . VideoStore::VERSION . '.mp4') ?: [] as $path) {
			$name = basename($path, '.mp4');
			if (str_ends_with($name, '.part') || !preg_match('/^(\d+)-/', $name, $m)) {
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
				$started = $this->renderer->start($file, !isset($cpu[$name]));
			} catch (\Throwable $e) {
				$this->fail($name, $e->getMessage());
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
			]));
			$this->appConfig->deleteKey(Application::APP_ID, 'video_retry');
			$this->note('Started ' . $file->getName() . '.' . $this->skipped($unopened));

			return;
		}
		$this->note('Nothing left to stitch.' . $this->skipped($unopened));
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

	private function fail(string $name, string $why): void {
		$failed = $this->failed();
		$failed[$name] = substr($why, 0, 300);
		$this->appConfig->setValueString(Application::APP_ID, 'video_failed', json_encode($failed));
		$this->logger->warning("golblick: could not stitch video $name: $why", ['app' => 'golblick']);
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
