<?php

declare(strict_types=1);

/**
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

namespace OCA\Golblick\Controller;

use OCA\Golblick\Http\RangeFileResponse;
use OCA\Golblick\Service\MotionStore;
use OCA\Golblick\Service\PanoramaStore;
use OCA\Golblick\Service\VideoStore;
use OCA\Golblick\Service\ViewStore;
use OCA\Golblick\Service\Settings;
use OCP\AppFramework\Http;
use OCP\AppFramework\Http\Attribute\FrontpageRoute;
use OCP\AppFramework\Http\Attribute\NoCSRFRequired;
use OCP\AppFramework\Http\Attribute\PublicPage;
use OCP\AppFramework\Http\DataDisplayResponse;
use OCP\AppFramework\Http\JSONResponse;
use OCP\AppFramework\Http\Response;
use OCP\AppFramework\PublicShareController;
use OCP\Constants;
use OCP\Files\File;
use OCP\Files\Folder;
use OCP\Files\NotFoundException;
use OCP\IRequest;
use OCP\ISession;
use OCP\Share\Exceptions\ShareNotFound;
use OCP\Share\IManager;
use OCP\Share\IShare;

/**
 * SphereController's two answers for a public share link, for a file inside
 * the share behind `token`.
 *
 * Nextcloud's public-share middleware runs before every method here: it checks
 * the token, throttles guessing, and answers 404 for a password-protected share
 * that hasn't been unlocked in this browser. What is left is which file: the
 * shared file itself, or a file inside a shared folder, and only when the share
 * lets visitors see its content. That is the rule Nextcloud's own public
 * previews follow (`IShare::canSeeContent`: download allowed, or viewing
 * without download allowed by the admin), so a share that hides its files gets
 * no sphere either.
 */
final class PublicSphereController extends PublicShareController {
	private ?IShare $share = null;

	public function __construct(
		string $appName,
		IRequest $request,
		ISession $session,
		private IManager $shareManager,
		private PanoramaStore $store,
		private Settings $settings,
		private VideoStore $videos,
		private MotionStore $motion,
		private ViewStore $views,
	) {
		parent::__construct($appName, $request, $session);
	}

	#[\Override]
	protected function getPasswordHash(): ?string {
		return $this->share?->getPassword();
	}

	#[\Override]
	public function isValidToken(): bool {
		try {
			$this->share = $this->shareManager->getShareByToken($this->getToken());

			return true;
		} catch (ShareNotFound) {
			return false;
		}
	}

	#[\Override]
	protected function isPasswordProtected(): bool {
		// Not IShare::isPasswordProtected(): that arrived in Nextcloud 35.
		return $this->share?->getPassword() !== null;
	}

	/** As SphereController::info, plus the file's path in the share for its public preview. */
	#[PublicPage]
	#[NoCSRFRequired]
	#[FrontpageRoute(verb: 'GET', url: '/s/{token}/sphere/{fileId}/info', requirements: ['fileId' => '\d+'])]
	public function info(string $token, int $fileId): JSONResponse {
		[$file, $path] = $this->file($fileId);
		$answer = SphereController::describe($file, $this->videos);
		if (($answer['video'] ?? false) && !$this->mayPlay($file)) {
			$answer['video'] = false;
		}

		// Where it opens and the part that plays; a visitor can't change either.
		$subject = $file === null ? null : SphereController::subjectOf($file);
		if ($subject !== null) {
			$answer['view'] = $this->views->get(...$subject);
			if ($subject[1]) {
				$answer['trim'] = $this->views->trim($subject[0]);
				$answer['copy'] = $this->videos->cutOf($file);
			}
		}

		return new JSONResponse($answer + ['path' => $answer['sphere'] ? $path : null]);
	}

	#[PublicPage]
	#[NoCSRFRequired]
	#[FrontpageRoute(verb: 'GET', url: '/s/{token}/video/{fileId}', requirements: ['fileId' => '\d+'])]
	public function video(string $token, int $fileId): Response {
		[$file] = $this->file($fileId);
		$allowed = $file !== null && $this->mayPlay($file);
		$path = $allowed ? $this->videos->playable($file) : null;
		if ($path === null) {
			return new JSONResponse([], Http::STATUS_NOT_FOUND);
		}
		$response = new RangeFileResponse($path, 'video/mp4', $this->request->getHeader('Range') ?: null);
		$response->cacheFor(3600 * 24, false, false);

		return $response;
	}

	/**
	 * The steadying track (MotionStore), wherever the share plays the video:
	 * the same rule as video(). A copy shared on its own is steadied from the
	 * clip beside it in the owner's files, which reveals only how the camera
	 * turned while filming.
	 */
	#[PublicPage]
	#[NoCSRFRequired]
	#[FrontpageRoute(verb: 'GET', url: '/s/{token}/motion/{fileId}', requirements: ['fileId' => '\d+'])]
	public function motion(string $token, int $fileId): JSONResponse {
		[$file] = $this->file($fileId);
		$allowed = $file !== null && $this->mayPlay($file);
		$clip = $allowed ? MotionStore::clipFor($file) : null;
		$track = $clip === null ? null : $this->motion->track($clip);
		if ($track === null) {
			return new JSONResponse([], Http::STATUS_NOT_FOUND);
		}
		$response = new JSONResponse($track);
		$response->cacheFor(3600 * 24, false, false);

		return $response;
	}

	/** What the player needs to undo a copy's rolling shutter (VideoStore::shutter), by the same rule as video(). */
	#[PublicPage]
	#[NoCSRFRequired]
	#[FrontpageRoute(verb: 'GET', url: '/s/{token}/shutter/{fileId}', requirements: ['fileId' => '\d+'])]
	public function shutter(string $token, int $fileId): Response {
		[$file] = $this->file($fileId);
		$allowed = $file !== null && $this->mayPlay($file);
		$path = $allowed ? $this->videos->shutter($file) : null;
		$json = $path === null ? false : @file_get_contents($path);
		if ($json === false) {
			return new JSONResponse([], Http::STATUS_NOT_FOUND);
		}
		$response = new DataDisplayResponse($json, Http::STATUS_OK, ['Content-Type' => 'application/json']);
		$response->cacheFor(3600 * 24, false, false);

		return $response;
	}

	#[PublicPage]
	#[NoCSRFRequired]
	#[FrontpageRoute(verb: 'GET', url: '/s/{token}/sphere/{fileId}', requirements: ['fileId' => '\d+'])]
	public function image(string $token, int $fileId): Response {
		[$file] = $this->file($fileId);
		$jpeg = $file === null ? null : $this->store->get($file);
		if ($jpeg === null) {
			return new JSONResponse([], Http::STATUS_NOT_FOUND);
		}

		// One day, as Nextcloud caches public previews; the client puts the etag in the URL.
		$response = new DataDisplayResponse($jpeg, Http::STATUS_OK, ['Content-Type' => 'image/jpeg']);
		$response->cacheFor(3600 * 24, false, false);

		return $response;
	}

	/**
	 * Whether the share may play $file's video: a 360 MP4 is its own video,
	 * already reached through the share; a clip needs its _00_ file shared too.
	 */
	private function mayPlay(File $file): bool {
		return strcasecmp($file->getExtension(), 'insv') !== 0 || $this->masterShared($file);
	}

	/**
	 * Whether the clip's first file, which its stitched copy is made from, is in
	 * the share too. A share of one lens file must not play a video made from
	 * the other.
	 */
	private function masterShared(File $file): bool {
		$master = VideoStore::master($file);

		return $master !== null && ($master->getId() === $file->getId() || $this->file($master->getId())[0] !== null);
	}

	/** @return array{0: ?File, 1: ?string} the file and its path inside the share */
	private function file(int $id): array {
		$share = $this->share;
		if ($share === null || !$this->settings->flag('sphere_public')
			|| ($share->getPermissions() & Constants::PERMISSION_READ) === 0 || !$share->canSeeContent()) {
			return [null, null];
		}
		try {
			$node = $share->getNode();
		} catch (NotFoundException) {
			return [null, null];
		}
		if ($node instanceof File) {
			return $node->getId() === $id ? [$node, '/'] : [null, null];
		}
		// Looked up inside the shared folder only, so an id from elsewhere in the owner's files is a 404.
		$file = $node instanceof Folder ? $node->getFirstNodeById($id) : null;

		return $file instanceof File ? [$file, $node->getRelativePath($file->getPath())] : [null, null];
	}
}
