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
 * Once, on upgrading to the OneR's mounting turn (Imu::MOUNTING): has OneR
 * photos' and clips' previews and stitched copies made again, and no other
 * camera's, whose levelling didn't change.
 *
 * VideoStore::VERSION moved to '-h' for it, and every other clip's copy is
 * renamed to '-h' (VideoStore::carryForward), so the job stitches only the
 * OneR clips again, their old copies playing meanwhile. OneR thumbnails go
 * through Nextcloud's internal PreviewService, as in RefreshPhotoThumbnails,
 * and zoom panoramas through PanoramaStore. A file whose camera can't be read
 * is taken for a OneR: that costs a re-stitch, where the other way round
 * would keep a wrong horizon.
 */
final class RedoOneRLevelling implements IRepairStep {
	private const DONE = 'oner_mounting_turn';
	private const FROM = '-g';

	/** @var array<int, bool> */
	private array $oneR = [];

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
		return 'Make OneR previews and stitched videos again, now that the OneR\'s motion sensor is levelled more closely';
	}

	public function run(IOutput $output): void {
		if ($this->appConfig->getValueBool(Application::APP_ID, self::DONE)) {
			return;
		}
		try {
			$copies = $this->videos->carryForward(self::FROM, fn (int $id): bool => !$this->isOneR($id));
			$output->info("golblick: kept {$copies['carried']} stitched copies of other cameras' clips; {$copies['kept']} OneR clips will be stitched again");
			[$previews, $files, $zoom] = $this->dropPreviews($output);
			$output->info("golblick: deleted $previews cached previews of $files OneR files and $zoom zoom panoramas");
		} catch (\Throwable $e) {
			// Left undone, so the next upgrade or repair tries again; until then every clip is stitched again.
			$this->logger->warning('golblick: could not sort OneR copies and previews from the rest', ['app' => 'golblick', 'exception' => $e]);
			$output->warning('golblick: could not sort OneR copies and previews from the rest: ' . $e->getMessage());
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
			$previews = $service === null ? [] : $service->getAvailablePreviewsForFile($id);
			if (($previews === [] && !isset($candidates[$id])) || !$this->isOneR($id)) {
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

	/** Whether $id's camera is a OneR, or can't be read; for a clip's other files, the camera of its _00_ file. */
	private function isOneR(int $id): bool {
		if (!isset($this->oneR[$id])) {
			$file = $this->open($id);
			$clip = $file !== null && strcasecmp($file->getExtension(), 'insv') === 0 ? VideoStore::master($file) : $file;
			$model = $clip === null ? null : self::model($clip);
			$this->oneR[$id] = $model === null || $model === 'Insta360 OneR';
		}

		return $this->oneR[$id];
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
