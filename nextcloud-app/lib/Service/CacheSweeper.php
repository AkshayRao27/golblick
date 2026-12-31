<?php

declare(strict_types=1);

/**
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

namespace OCA\Golblick\Service;

use OCP\Files\IAppData;
use OCP\Files\NotFoundException;

/**
 * Removes what the app keeps about files that are gone: cached panoramas,
 * opening views, steadying tracks and stitched copies, all named after the
 * file's id. Deleting a file or an account leaves them behind otherwise, a
 * picture of something its owner has removed.
 *
 * Gone means gone from the file cache, so a file in the trash keeps its
 * entries until the trash is emptied. Only names of the shapes the app writes
 * are touched, and only inside its own folder in app data.
 */
final class CacheSweeper {
	/** Folder => what its entries are called; the first group is the file id. */
	private const APP_DATA = [
		'zoom' => '/^(\d+)-[^.\/]+-\d+(?:-[a-z])?\.jpg$/D',
		'views' => '/^(\d+)(?:\.default)?\.json$/D',
		'motion' => '/^(\d+)-[^.\/]+-v\d+\.json$/D',
	];

	/** A stitched copy and what is kept beside it (VideoStore), work directories included. */
	private const VIDEO = '/^(\d+)-[^.\/]+-\d+(?:-[a-z])?(?:\.cutting)?\.(?:mp4|mp4\.part|part\.mp4|part\.mp4\.tagging|beside|shutter|trimmed|range|log|status|pid|progress|tables|stitch|stitch\.part|bake|bake\.part)$/D';

	/** File ids per look-up. */
	private const BATCH = 1000;

	public function __construct(
		private IAppData $appData,
		private VideoStore $videos,
	) {
	}

	/**
	 * @param callable(list<int>): list<int> $existing which of these ids the file cache holds; throw if it can't say
	 * @param array{fileid: int, name: string}|null $current the video being worked on, which is left alone
	 * @return int how many entries were removed
	 */
	public function sweep(callable $existing, ?array $current = null): int {
		/** @var array<int, list<\Closure>> $removals file id => how to remove its entries */
		$removals = [];
		$this->collectAppData($removals);
		$this->collectVideos($removals, $current);

		// Every look-up first: if one fails, nothing has been deleted.
		$gone = [];
		foreach (array_chunk(array_keys($removals), self::BATCH) as $ids) {
			$gone = [...$gone, ...array_diff($ids, $existing($ids))];
		}

		$removed = 0;
		foreach ($gone as $id) {
			foreach ($removals[$id] as $remove) {
				$remove();
				++$removed;
			}
		}

		return $removed;
	}

	private function collectAppData(array &$removals): void {
		foreach (self::APP_DATA as $name => $pattern) {
			try {
				$entries = $this->appData->getFolder($name)->getDirectoryListing();
			} catch (NotFoundException $e) {
				continue;
			}
			foreach ($entries as $entry) {
				if (preg_match($pattern, $entry->getName(), $m)) {
					$removals[(int)$m[1]][] = static fn () => $entry->delete();
				}
			}
		}
	}

	/** Stitched copies are plain files in a plain directory, not IAppData (VideoStore). */
	private function collectVideos(array &$removals, ?array $current): void {
		$root = $this->videos->root();
		if ($root === null || !is_dir($root) || is_link($root)) {
			return;
		}
		foreach (scandir($root) ?: [] as $name) {
			$path = "$root/$name";
			if (!preg_match(self::VIDEO, $name, $m) || is_link($path)
				|| ($current !== null && ((int)$m[1] === $current['fileid'] || str_starts_with($name, $current['name'] . '.')))) {
				continue;
			}
			$removals[(int)$m[1]][] = static fn () => is_dir($path) ? VideoStore::removeDirectory($path) : @unlink($path);
		}
	}
}
