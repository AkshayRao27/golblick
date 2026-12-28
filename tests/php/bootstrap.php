<?php

declare(strict_types=1);

/**
 * Loads the Nextcloud app's classes without a Nextcloud, for the tests that run them (tests/php_app.py).
 */

error_reporting(E_ALL);
ini_set('serialize_precision', '17');
set_error_handler(static function (int $level, string $message, string $file, int $line): bool {
	if ((error_reporting() & $level) !== 0) {
		throw new ErrorException($message, 0, $level, $file, $line);
	}

	return false;
});
spl_autoload_register(static function (string $class): void {
	$app = 'OCA\\Golblick\\';
	if (str_starts_with($class, $app)) {
		require __DIR__ . '/../../nextcloud-app/lib/' . str_replace('\\', '/', substr($class, \strlen($app))) . '.php';
	}
});
