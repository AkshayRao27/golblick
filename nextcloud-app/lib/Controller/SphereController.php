<?php

declare(strict_types=1);

/**
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

namespace OCA\Golblick\Controller;

use OCA\Golblick\BackgroundJob\VideoRender;
use OCA\Golblick\Service\CameraReport;
use OCA\Golblick\Service\MotionStore;
use OCA\Golblick\Http\RangeFileResponse;
use OCA\Golblick\Service\PanoramaStore;
use OCA\Golblick\Service\Settings;
use OCA\Golblick\Service\VideoStore;
use OCA\Golblick\Service\ViewStore;
use OCP\AppFramework\Controller;
use OCP\AppFramework\Http;
use OCP\AppFramework\Http\Attribute\FrontpageRoute;
use OCP\AppFramework\Http\Attribute\NoAdminRequired;
use OCP\AppFramework\Http\Attribute\NoCSRFRequired;
use OCP\AppFramework\Http\DataDisplayResponse;
use OCP\AppFramework\Http\JSONResponse;
use OCP\AppFramework\Http\Response;
use OCP\Files\File;
use OCP\Files\IRootFolder;
use OCP\IRequest;
use OCP\IUserSession;

/**
 * What the sphere viewer and the report dialog in `src/` ask the server for.
 *
 * Only for a signed-in user's own files and files shared with them: the id is
 * resolved inside the user's folder, so an id from anywhere else is a 404.
 * Public share links go through PublicSphereController instead.
 */
final class SphereController extends Controller {
	public function __construct(
		string $appName,
		IRequest $request,
		private IRootFolder $rootFolder,
		private IUserSession $userSession,
		private PanoramaStore $store,
		private CameraReport $report,
		private VideoStore $videos,
		private MotionStore $motion,
		private ViewStore $views,
		private VideoRender $videoJob,
		private Settings $settings,
	) {
		parent::__construct($appName, $request);
	}

	/**
	 * Whether to offer the sphere button for this file. Cheap: it looks at
	 * the name only, so the viewers can ask on every slide.
	 */
	#[NoAdminRequired]
	#[NoCSRFRequired]
	#[FrontpageRoute(verb: 'GET', url: '/sphere/{fileId}/info', requirements: ['fileId' => '\d+'])]
	public function info(int $fileId): JSONResponse {
		$file = $this->file($fileId);
		$answer = self::describe($file, $this->videos);
		$subject = $file === null ? null : self::subjectOf($file);
		if ($subject !== null) {
			$answer['view'] = $this->views->get(...$subject);
			$answer['canSetView'] = $subject[0]->isUpdateable();
			$answer['viewAt'] = $this->views->changedAt($subject[0], 'view');
			if ($subject[1]) {
				$answer['trim'] = $this->views->trim($subject[0]);
				$answer['trimAt'] = $this->views->changedAt($subject[0], 'trim');
				$answer['copy'] = $this->videos->cutOf($file);
				if ($answer['canSetView'] && $this->settings->flag('video_beside')) {
					$answer['dropCut'] = $this->views->dropsCut($subject[0]);
				}
			}
		}

		return new JSONResponse($answer);
	}

	/**
	 * Make $longitude, $latitude and $fov the direction this photo, or every
	 * file of this clip, opens in. Anyone who can change the file can.
	 */
	#[NoAdminRequired]
	#[FrontpageRoute(verb: 'PUT', url: '/sphere/{fileId}/view', requirements: ['fileId' => '\d+'])]
	public function setView(int $fileId, float $longitude, float $latitude, ?float $fov = null): JSONResponse {
		$file = $this->file($fileId);
		$subject = $file === null ? null : self::subjectOf($file);
		if ($subject === null) {
			return new JSONResponse([], Http::STATUS_NOT_FOUND);
		}
		if (!$subject[0]->isUpdateable()) {
			return new JSONResponse(['error' => 'You can\'t change this file, so you can\'t set where it opens.'], Http::STATUS_FORBIDDEN);
		}
		try {
			$this->views->set($subject[0], $longitude, $latitude, $fov);
		} catch (\InvalidArgumentException $e) {
			return new JSONResponse(['error' => $e->getMessage()], Http::STATUS_BAD_REQUEST);
		}

		return new JSONResponse(['view' => $this->views->get(...$subject)]);
	}

	/** Back to the default: the middle of the panorama. */
	#[NoAdminRequired]
	#[FrontpageRoute(verb: 'DELETE', url: '/sphere/{fileId}/view', requirements: ['fileId' => '\d+'])]
	public function clearView(int $fileId): JSONResponse {
		$file = $this->file($fileId);
		$subject = $file === null ? null : self::subjectOf($file);
		if ($subject === null) {
			return new JSONResponse([], Http::STATUS_NOT_FOUND);
		}
		if (!$subject[0]->isUpdateable()) {
			return new JSONResponse(['error' => 'You can\'t change this file, so you can\'t set where it opens.'], Http::STATUS_FORBIDDEN);
		}
		$this->views->clear($subject[0]);

		return new JSONResponse(['view' => $this->views->get(...$subject)]);
	}

	/**
	 * Play only $start to $end of this clip, in seconds (ViewStore::trim), on
	 * every file of it. Anyone who can change the clip can, as with its view.
	 * The copy saved next to it is cut to match by the stitching job.
	 */
	#[NoAdminRequired]
	#[FrontpageRoute(verb: 'PUT', url: '/sphere/{fileId}/trim', requirements: ['fileId' => '\d+'])]
	public function setTrim(int $fileId, float $start, float $end): JSONResponse {
		$clip = $this->clipToChange($fileId);
		if ($clip instanceof JSONResponse) {
			return $clip;
		}
		try {
			$this->views->setTrim($clip, $start, $end);
		} catch (\InvalidArgumentException $e) {
			return new JSONResponse(['error' => $e->getMessage()], Http::STATUS_BAD_REQUEST);
		}
		$this->videoJob->queueCut($clip->getId());

		return new JSONResponse(['trim' => $this->views->trim($clip)]);
	}

	/** The whole clip plays again. */
	#[NoAdminRequired]
	#[FrontpageRoute(verb: 'DELETE', url: '/sphere/{fileId}/trim', requirements: ['fileId' => '\d+'])]
	public function clearTrim(int $fileId): JSONResponse {
		$clip = $this->clipToChange($fileId);
		if ($clip instanceof JSONResponse) {
			return $clip;
		}
		$this->views->clearTrim($clip);
		$this->videoJob->queueCut($clip->getId());

		return new JSONResponse(['trim' => null]);
	}

	/**
	 * Whether the parts of this clip its trim leaves out may be deleted from
	 * the server (ViewStore::dropsCut) once its copy next to it is cut.
	 */
	#[NoAdminRequired]
	#[FrontpageRoute(verb: 'PUT', url: '/sphere/{fileId}/trim/drop', requirements: ['fileId' => '\d+'])]
	public function setDropCut(int $fileId, bool $drop): JSONResponse {
		$clip = $this->clipToChange($fileId);
		if ($clip instanceof JSONResponse) {
			return $clip;
		}
		try {
			$this->views->setDropsCut($clip, $drop);
		} catch (\InvalidArgumentException $e) {
			return new JSONResponse(['error' => $e->getMessage()], Http::STATUS_CONFLICT);
		}
		$this->videoJob->queueCut($clip->getId());

		return new JSONResponse(['dropCut' => $this->views->dropsCut($clip)]);
	}

	/** The clip $fileId belongs to, if this user may change it, or the answer saying why not. */
	private function clipToChange(int $fileId): File|JSONResponse {
		$file = $this->file($fileId);
		$subject = $file === null ? null : self::subjectOf($file);
		if ($subject === null || !$subject[1]) {
			return new JSONResponse([], Http::STATUS_NOT_FOUND);
		}
		if (!$subject[0]->isUpdateable()) {
			return new JSONResponse(['error' => 'You can\'t change this video, so you can\'t trim it.'], Http::STATUS_FORBIDDEN);
		}

		return $subject[0];
	}

	/**
	 * What a file's opening view belongs to (ViewStore): a photo itself, or
	 * for any file of a clip, and a copy saved next to one, the clip's master.
	 *
	 * @return array{File, bool}|null the subject, and whether it's a video
	 */
	public static function subjectOf(File $file): ?array {
		if (PanoramaStore::isCandidate($file)) {
			return [$file, false];
		}
		$clip = MotionStore::clipFor($file);

		return $clip === null ? null : [$clip, true];
	}

	/**
	 * What info answers: a photo is a sphere; a video is one too (its thumbnail,
	 * at least), and says whether its stitched copy is ready to play. Shared
	 * with PublicSphereController.
	 */
	public static function describe(?File $file, VideoStore $videos): array {
		if ($file !== null && strcasecmp($file->getExtension(), 'insv') === 0) {
			$master = VideoStore::master($file);
			$ready = $master === null ? null : $videos->ready($master);

			// Versioned by the copy itself, not by the clip: the copy is made
			// again at another size, or after the cache is cleared, while the
			// clip is unchanged, and the player's URL is cached for a day.
			return [
				'sphere' => true,
				'etag' => $file->getEtag(),
				'video' => $ready !== null,
				'videoEtag' => $ready === null ? null : substr(md5(basename($ready) . ':' . (int)@filemtime($ready)), 0, 16),
			];
		}

		if ($file !== null && VideoStore::isSphericalVideo($file)) {
			// A 360 MP4 plays itself; it's versioned by its own etag.
			return ['sphere' => true, 'etag' => $file->getEtag(), 'video' => true,
				'videoEtag' => substr(md5($file->getEtag()), 0, 16)];
		}

		return [
			'sphere' => $file !== null && PanoramaStore::isCandidate($file),
			'etag' => $file?->getEtag(),
		];
	}

	/** A video's stitched copy, with byte ranges so the player can seek. */
	#[NoAdminRequired]
	#[NoCSRFRequired]
	#[FrontpageRoute(verb: 'GET', url: '/video/{fileId}', requirements: ['fileId' => '\d+'])]
	public function video(int $fileId): Response {
		$file = $this->file($fileId);
		$path = $file === null ? null : $this->videos->playable($file);
		if ($path === null) {
			return new JSONResponse([], Http::STATUS_NOT_FOUND);
		}
		$response = new RangeFileResponse($path, 'video/mp4', $this->request->getHeader('Range') ?: null);
		$response->cacheFor(3600 * 24, false, false);

		return $response;
	}

	/**
	 * The rotation that steadies each frame of a video (MotionStore), for a
	 * clip or a copy saved next to one. 404 where there is none to give.
	 */
	#[NoAdminRequired]
	#[NoCSRFRequired]
	#[FrontpageRoute(verb: 'GET', url: '/motion/{fileId}', requirements: ['fileId' => '\d+'])]
	public function motion(int $fileId): JSONResponse {
		$file = $this->file($fileId);
		$clip = $file === null ? null : MotionStore::clipFor($file);
		$track = $clip === null ? null : $this->motion->track($clip);
		if ($track === null) {
			return new JSONResponse([], Http::STATUS_NOT_FOUND);
		}
		$response = new JSONResponse($track);
		$response->cacheFor(3600 * 24, false, false);

		return $response;
	}

	/**
	 * What the player needs to undo the rolling shutter of a copy stitched on
	 * the CPU (VideoStore::shutter). 404 for any other video: its copy is
	 * corrected already, or can't be. The client puts the copy's etag in the URL.
	 */
	#[NoAdminRequired]
	#[NoCSRFRequired]
	#[FrontpageRoute(verb: 'GET', url: '/shutter/{fileId}', requirements: ['fileId' => '\d+'])]
	public function shutter(int $fileId): Response {
		$file = $this->file($fileId);
		$path = $file === null ? null : $this->videos->shutter($file);
		$json = $path === null ? false : @file_get_contents($path);
		if ($json === false) {
			return new JSONResponse([], Http::STATUS_NOT_FOUND);
		}
		$response = new DataDisplayResponse($json, Http::STATUS_OK, ['Content-Type' => 'application/json']);
		$response->cacheFor(3600 * 24, false, false);

		return $response;
	}

	/** The full-size panorama, the same image Memories gets on zoom. */
	#[NoAdminRequired]
	#[NoCSRFRequired]
	#[FrontpageRoute(verb: 'GET', url: '/sphere/{fileId}', requirements: ['fileId' => '\d+'])]
	public function image(int $fileId): Response {
		$file = $this->file($fileId);
		$jpeg = $file === null ? null : $this->store->get($file);
		if ($jpeg === null) {
			return new JSONResponse([], Http::STATUS_NOT_FOUND);
		}

		// The client puts the etag in the URL, so a changed file is a new URL.
		$response = new DataDisplayResponse($jpeg, Http::STATUS_OK, ['Content-Type' => 'image/jpeg']);
		$response->cacheFor(3600 * 24, false, false);

		return $response;
	}

	/**
	 * The report for the Files action "Report to golblick": the same summary as the CLI's
	 * `golblick report`, without the file's name, folder or serial number.
	 */
	#[NoAdminRequired]
	#[FrontpageRoute(verb: 'GET', url: '/report/{fileId}', requirements: ['fileId' => '\d+'])]
	public function report(int $fileId): JSONResponse {
		$file = $this->file($fileId);
		if ($file === null) {
			return new JSONResponse([], Http::STATUS_NOT_FOUND);
		}

		return new JSONResponse($this->report->build($file));
	}

	private function file(int $id): ?File {
		$user = $this->userSession->getUser();
		if ($user === null) {
			return null;
		}
		$node = $this->rootFolder->getUserFolder($user->getUID())->getFirstNodeById($id);

		return $node instanceof File ? $node : null;
	}
}
