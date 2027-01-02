<?php

declare(strict_types=1);

/**
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

namespace OCA\Golblick\BackgroundJob;

use OCA\Golblick\Service\CacheSweeper;
use OCP\AppFramework\Utility\ITimeFactory;
use OCP\BackgroundJob\TimedJob;
use OCP\DB\QueryBuilder\IQueryBuilder;
use OCP\IDBConnection;
use Psr\Log\LoggerInterface;

/** Once a day, removes what is cached for files that no longer exist (CacheSweeper). */
final class CacheCleanup extends TimedJob {
	public function __construct(
		ITimeFactory $time,
		private CacheSweeper $sweeper,
		private VideoRender $videoJob,
		private IDBConnection $db,
		private LoggerInterface $logger,
	) {
		parent::__construct($time);
		$this->setInterval(24 * 60 * 60);
		$this->setTimeSensitivity(self::TIME_INSENSITIVE);
		$this->setAllowParallelRuns(false);
	}

	protected function run($argument): void {
		$removed = $this->sweeper->sweep(fn (array $ids): array => $this->existing($ids), $this->videoJob->current());
		if ($removed > 0) {
			$this->logger->info("golblick: removed $removed cache entries of deleted files", ['app' => 'golblick']);
		}
	}

	/**
	 * @param list<int> $ids
	 * @return list<int>
	 */
	private function existing(array $ids): array {
		$qb = $this->db->getQueryBuilder();
		$qb->select('fileid')
			->from('filecache')
			->where($qb->expr()->in('fileid', $qb->createNamedParameter($ids, IQueryBuilder::PARAM_INT_ARRAY)));
		$result = $qb->executeQuery();
		$found = [];
		while ($row = $result->fetch()) {
			$found[] = (int)$row['fileid'];
		}
		$result->closeCursor();

		return $found;
	}
}
