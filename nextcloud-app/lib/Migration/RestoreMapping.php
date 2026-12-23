<?php

declare(strict_types=1);

/**
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

namespace OCA\Golblick\Migration;

use OCA\Golblick\Service\SetupCheck;
use OCP\Migration\IOutput;
use OCP\Migration\IRepairStep;
use Psr\Log\LoggerInterface;

/**
 * Puts the .insp and .insv mappings back after Nextcloud AIO deletes
 * config/mimetypemapping.json, which it does on every Nextcloud update. AIO
 * re-enables golblick and runs `occ maintenance:repair` before the server takes
 * requests again, and both run this step. Only an extension the admin
 * registered before is put back (SetupCheck::restore); AGENT-NOTES § Why
 * `image/jpeg`.
 */
final class RestoreMapping implements IRepairStep {
	public function __construct(
		private SetupCheck $check,
		private LoggerInterface $logger,
	) {
	}

	public function getName(): string {
		return 'Register .insp and .insv files again if config/mimetypemapping.json lost them';
	}

	public function run(IOutput $output): void {
		foreach (array_keys(SetupCheck::MAPPINGS) as $extension) {
			try {
				$restored = $this->check->restore($extension);
			} catch (\Throwable $e) {
				$this->logger->warning("golblick: could not register .$extension files again", ['app' => 'golblick', 'exception' => $e]);
				$output->warning("golblick: could not register .$extension files again: " . $e->getMessage());
				continue;
			}
			if ($restored !== null) {
				$this->logger->info("golblick: config/mimetypemapping.json had lost .$extension; registered it again and updated {$restored['rows']} files", ['app' => 'golblick']);
				$output->info("golblick: config/mimetypemapping.json had lost .$extension; registered it again and updated {$restored['rows']} files");
			}
		}
	}
}
