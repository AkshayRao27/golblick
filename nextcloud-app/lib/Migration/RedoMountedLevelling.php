<?php

declare(strict_types=1);

/**
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

namespace OCA\Golblick\Migration;

use OCA\Golblick\AppInfo\Application;
use OCA\Golblick\Insta360\Protobuf;
use OCA\Golblick\Insta360\Trailer;
use OCA\Golblick\Service\PanoramaStore;
use OCA\Golblick\Service\VideoStore;
use OCP\Files\Config\IUserMountCache;
use OCP\Files\File;
use OCP\Files\IRootFolder;
use OCP\IAppConfig;
use OCP\IDBConnection;
use OCP\Migration\IOutput;
use OCP\Migration\IRepairStep;
use Psr\Container\ContainerInterface;
use Psr\Log\LoggerInterface;

/**
 * Once, on upgrading to the OneR's and X3's mounting turns (Imu::MOUNTING):
 * has those cameras' photos' and clips' previews and stitched copies made
 * again, and no other camera's, whose levelling didn't change.
 *
 * VideoStore::VERSION moved to '-h' for it, and every other clip's copy is
 * renamed to '-h' (VideoStore::carryForward), so the job stitches only OneR
 * and X3 clips again, their old copies playing meanwhile. Their thumbnails go
 * through Nextcloud's internal PreviewService, as in RefreshPhotoThumbnails,
 * and zoom panoramas through PanoramaStore. A file whose camera can't be read
 * is made again: that costs a re-stitch, where the other way round would keep
 * a wrong horizon.
 */
final class RedoMountedLevelling implements IRepairStep {
	private const DONE = 'mounting_turn';
	private const FROM = '-g';
	private const MODELS = ['Insta360 OneR', 'Insta360 X3'];

	/** @var array<int, bool> */
	private array $redo = [];

	public function __construct(
		private IDBConnection $db,
		private IAppConfig $appConfig,
		private ContainerInterface $container,
		private IUserMountCache $mounts,
		private IRootFolder $rootFolder,
		private VideoStore $videos,
		private PanoramaStore $panoramas,
		private LoggerInterface $logger,
	) {
	}

	public function getName(): string {
		return 'Make OneR and X3 previews and stitched videos again, now that their motion sensors are levelled more closely';
	}

	public function run(IOutput $output): void {
		if ($this->appConfig->getValueBool(Application::APP_ID, self::DONE)) {
			return;
		}
		try {
			$copies = $this->videos->carryForward(self::FROM, fn (int $id): bool => !$this->needsRedo($id));
			$output->info("golblick: kept {$copies['carried']} stitched copies of other cameras' clips; {$copies['kept']} OneR and X3 clips will be stitched again");
			[$previews, $files, $zoom] = $this->dropPreviews($output);
			$output->info("golblick: deleted $previews cached previews of $files OneR and X3 files and $zoom zoom panoramas");
		} catch (\Throwable $e) {
			// Left undone, so the next upgrade or repair tries again; until then every clip is stitched again.
			$this->logger->warning('golblick: could not sort OneR and X3 copies and previews from the rest', ['app' => 'golblick', 'exception' => $e]);
			$output->warning('golblick: could not sort OneR and X3 copies and previews from the rest: ' . $e->getMessage());
			return;
		}
		$this->appConfig->setValueBool(Application::APP_ID, self::DONE, true);
	}

	/** @return array{int, int, int} previews deleted, files they were of, zoom panoramas deleted */
	private function dropPreviews(IOutput $output): array {
		$candidates = [];
		foreach (array_keys($this->panoramas->cachedNames()) as $name) {
			$candidates[(int)strtok((string)$name, '-')] = true;
		}
		$class = 'OC\\Preview\\PreviewService';
		$service = class_exists($class) ? $this->container->get($class) : null;
		if ($service === null) {
			$output->info('golblick: no preview service to refresh thumbnails with; skipped');
		}
		$deleted = $files = 0;
		$redo = [];
		$qb = $this->db->getQueryBuilder();
		$qb->select('fileid')->from('filecache')->where($qb->expr()->orX(
			$qb->expr()->iLike('name', $qb->createNamedParameter('%.insp')),
			$qb->expr()->iLike('name', $qb->createNamedParameter('%.insv'))));
		$result = $qb->executeQuery();
		while (($id = $result->fetchOne()) !== false) {
			$id = (int)$id;
			// Only a file something was made of is opened, so a library never previewed costs nothing.
			// A generator on current servers: collected, so a file with none is skipped and nothing is deleted mid-read.
			$found = $service === null ? [] : $service->getAvailablePreviewsForFile($id);
			$previews = \is_array($found) ? $found : iterator_to_array($found, false);
			if (($previews === [] && !isset($candidates[$id])) || !$this->needsRedo($id)) {
				continue;
			}
			$redo[$id] = true;
			$files += $previews === [] ? 0 : 1;
			foreach ($previews as $preview) {
				$service->deletePreview($preview);
				$deleted++;
			}
		}
		$result->closeCursor();

		return [$deleted, $files, $this->panoramas->forget($redo)];
	}

	/** Whether $id's camera is a OneR or an X3, or can't be read; for a clip's other files, the camera of its _00_ file. */
	private function needsRedo(int $id): bool {
		if (!isset($this->redo[$id])) {
			$file = $this->open($id);
			$clip = $file !== null && strcasecmp($file->getExtension(), 'insv') === 0 ? VideoStore::master($file) : $file;
			$model = $clip === null ? null : self::model($clip);
			$this->redo[$id] = $model === null || \in_array($model, self::MODELS, true);
		}

		return $this->redo[$id];
	}

	private static function model(File $file): ?string {
		try {
			$handle = $file->fopen('r');
			if ($handle === false) {
				return null;
			}
			try {
				if (!Trailer::looksLikeOurs($handle)) {
					return null;
				}
				$metadata = Trailer::read($handle, [Trailer::METADATA])->get(Trailer::METADATA);
			} finally {
				fclose($handle);
			}

			return $metadata === null ? null : Protobuf::firstText(Protobuf::fields($metadata), Protobuf::MODEL);
		} catch (\Throwable $e) {
			return null;
		}
	}

	/** As VideoRender::open: the file with this id, through any user who can see it. */
	private function open(int $id): ?File {
		foreach ($this->mounts->getMountsForFileId($id) as $mount) {
			try {
				$node = $this->rootFolder->getUserFolder($mount->getUser()->getUID())->getFirstNodeById($id);
				if ($node instanceof File) {
					return $node;
				}
			} catch (\Throwable $e) {
			}
		}

		return null;
	}
}
