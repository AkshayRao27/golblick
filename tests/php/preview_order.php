<?php

declare(strict_types=1);

/**
 * The names of Nextcloud's that registering the app and asking its photo preview provider about a file touch.
 */

namespace OCP\AppFramework {
	class App {
		public function __construct(string $appName) {
		}
	}
}

namespace OCP\AppFramework\Bootstrap {
	interface IBootstrap {
	}
	interface IBootContext {
	}
	interface IRegistrationContext {
	}
}

namespace OCP\Preview {
	interface IProviderV2 {
	}
}

namespace OCP\Files {
	interface FileInfo {
	}
}
