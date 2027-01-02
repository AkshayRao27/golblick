<?php

declare(strict_types=1);

/**
 * What MemoriesZoom touches of Nextcloud and of Memories.
 */

namespace OCP\AppFramework {
	class Controller {
	}
	class Middleware {
	}
	class Http {
		public const STATUS_OK = 200;
	}
}

namespace OCP\AppFramework\Http {
	class Response {
		public function getStatus(): int {
			return 200;
		}
		public function cacheFor(int $seconds, bool $public = false, bool $immutable = false) {
			return $this;
		}
	}
	class DataDownloadResponse extends Response {
		public function __construct(string $data, string $name, string $type) {
		}
	}
}

namespace OCA\Memories\Controller {
	class ImageController extends \OCP\AppFramework\Controller {
	}
}
