<?php

declare(strict_types=1);

/**
 * What PanoramaStore and the photo preview provider touch of Nextcloud, with the app data in memory.
 */

namespace Psr\Log {
	interface LoggerInterface {
	}
}

namespace OCP {
	interface IAppConfig {
	}
	interface IConfig {
	}
	interface IImage {
	}
	class Image implements IImage {
		private ?\GdImage $image = null;
		public function loadFromData(string $data) {
			$this->image = imagecreatefromstring($data) ?: null;
		}
		public function valid(): bool {
			return $this->image !== null;
		}
		public function resource() {
			return $this->image;
		}
	}
}

namespace OCP\Preview {
	interface IProviderV2 {
	}
}

namespace OCP\Files {
	interface File {
	}
	interface IAppData {
	}
	class NotFoundException extends \Exception {
	}
}

namespace OCP\Files\SimpleFS {
	interface ISimpleFolder {
	}
}

namespace OCP\AppFramework {
	class App {
	}
}

namespace OCP\AppFramework\Bootstrap {
	interface IBootstrap {
	}
}

namespace OCP\Lock {
	interface ILockingProvider {
		public const LOCK_EXCLUSIVE = 2;
	}
	class LockedException extends \Exception {
	}
}
