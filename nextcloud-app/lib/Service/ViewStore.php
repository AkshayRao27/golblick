<?php

declare(strict_types=1);

// SPDX-License-Identifier: AGPL-3.0-or-later

namespace OCA\Golblick\Service;

use OCA\Golblick\Insta360\FormatError;
use OCA\Golblick\Insta360\Imu;
use OCA\Golblick\Insta360\LensProfile;
use OCA\Golblick\Insta360\Protobuf;
use OCA\Golblick\Insta360\Trailer;
use OCA\Golblick\Render\Orientation;
use OCP\Files\File;
use OCP\Files\IAppData;
use OCP\Files\NotFoundException;
use OCP\Files\SimpleFS\ISimpleFolder;

/**
 * Where a sphere opens: the direction someone chose for a photo or a clip,
 * or else the middle of its panorama, which is the middle of Insta360
 * Studio's export of it. A clip's record also keeps its trim, the part of it
 * that plays (trim()).
 *
 * A view belongs to the photo, or to the clip for a video, so every file of a
 * clip and its stitched copy open the same way. It is kept in the app's data
 * as `views/<file id>.json`, never written into the original. Angles are in
 * the panorama's own terms, degrees: `longitude` from its middle column,
 * rising to the right, `latitude` up from its horizon, and `fov`, the
 * viewer's vertical field of view, or null for the viewer's default.
 *
 * A photo's panorama already faces Studio's way (Orientation::face), so its
 * default is the middle. A clip's stitched copy doesn't: changing the copy
 * would also change how its steadying track is read, and copies take hours
 * to make. So a clip's default is where its forward direction sits in the
 * copy, worked out from the same reading of gravity the copy was levelled
 * with, and kept too so it isn't read again from the clip.
 */
final class ViewStore {
	/**
	 * A clip's default has a file of its own, `views/<file id>.default.json`:
	 * working it out can take seconds, and writing it into the clip's record
	 * would undo a view or trim set meanwhile.
	 */
	private const DEFAULT = '.default';

	public function __construct(
		private IAppData $appData,
	) {
	}

	/**
	 * The view for $subject (a photo, or a clip's master file), and whether it
	 * was chosen rather than the default.
	 *
	 * @return array{longitude: float, latitude: float, fov: ?float, chosen: bool}
	 */
	public function get(File $subject, bool $video): array {
		$stored = $this->read($subject);
		if (isset($stored['view'])) {
			return $stored['view'] + ['chosen' => true];
		}
		if (!$video) {
			return ['longitude' => 0.0, 'latitude' => 0.0, 'fov' => null, 'chosen' => false];
		}
		// Up to 2026.12.2 the default was kept in the same file as the view.
		$default = $this->read($subject, self::DEFAULT) ?: ($stored['default'] ?? null);
		if (!\is_array($default) || ($default['etag'] ?? null) !== $subject->getEtag()
			|| ($default['rule'] ?? null) !== self::FORWARD_RULE) {
			$longitude = $this->clipForward($subject);
			if ($longitude === null) {
				return ['longitude' => 0.0, 'latitude' => 0.0, 'fov' => null, 'chosen' => false];
			}
			$default = ['etag' => $subject->getEtag(), 'rule' => self::FORWARD_RULE, 'longitude' => $longitude];
			$this->write($subject, $default, self::DEFAULT);
		}

		return ['longitude' => (float)$default['longitude'], 'latitude' => 0.0, 'fov' => null, 'chosen' => false];
	}

	public function set(File $subject, float $longitude, float $latitude, ?float $fov): void {
		$longitude = fmod(fmod($longitude + 180.0, 360.0) + 360.0, 360.0) - 180.0;
		if (!is_finite($longitude) || !is_finite($latitude) || abs($latitude) > 90.0
			|| ($fov !== null && (!is_finite($fov) || $fov < 10.0 || $fov > 120.0))) {
			throw new \InvalidArgumentException('longitude, latitude (-90 to 90) and fov (10 to 120, or none) must be numbers');
		}
		$this->write($subject, ['view' => ['longitude' => round($longitude, 2), 'latitude' => round($latitude, 2),
			'fov' => $fov === null ? null : round($fov, 1)]] + self::stamp($this->read($subject), 'view'));
	}

	/** Back to the default. */
	public function clear(File $subject): void {
		$stored = self::stamp($this->read($subject), 'view');
		unset($stored['view']);
		$this->write($subject, $stored);
	}

	/**
	 * The part of a clip that plays, in seconds of the clip: `start` is its
	 * first frame's time and `end` the time just after its last, as the
	 * desktop player keeps it (golblick.views). Null for the whole clip.
	 *
	 * @return array{start: float, end: float}|null
	 */
	public function trim(File $clip): ?array {
		$trim = $this->read($clip)['trim'] ?? null;
		if (!\is_array($trim) || !is_numeric($trim['start'] ?? null) || !is_numeric($trim['end'] ?? null)) {
			return null;
		}

		return ['start' => (float)$trim['start'], 'end' => (float)$trim['end']];
	}

	public function setTrim(File $clip, float $start, float $end): void {
		if (!is_finite($start) || !is_finite($end) || $start < 0.0 || $end <= $start) {
			throw new \InvalidArgumentException('start and end must be seconds, with the start before the end');
		}
		$stored = $this->read($clip);
		$trim = ['start' => round($start, 3), 'end' => round($end, 3)];
		// A new trim of the same clip keeps the choice about the parts it leaves out.
		if (($stored['trim']['drop'] ?? false) === true) {
			$trim['drop'] = true;
		}
		$this->write($clip, ['trim' => $trim] + self::stamp($stored, 'trim'));
	}

	/**
	 * Whether the parts a trim leaves out may go from the server: the full
	 * stitched copy that the job otherwise keeps beside the cut one, so the
	 * trim can be widened without stitching the clip again. Per clip, and
	 * cleared with the trim.
	 */
	public function dropsCut(File $clip): bool {
		return $this->trim($clip) !== null && ($this->read($clip)['trim']['drop'] ?? false) === true;
	}

	/** @throws \InvalidArgumentException when the clip has no trim */
	public function setDropsCut(File $clip, bool $drop): void {
		$stored = $this->read($clip);
		if ($this->trim($clip) === null) {
			throw new \InvalidArgumentException('the video isn\'t trimmed');
		}
		if ($drop) {
			$stored['trim']['drop'] = true;
		} else {
			unset($stored['trim']['drop']);
		}
		$this->write($clip, $stored);
	}

	/** The whole clip plays again. */
	public function clearTrim(File $clip): void {
		$stored = self::stamp($this->read($clip), 'trim');
		unset($stored['trim']);
		$this->write($clip, $stored);
	}

	/**
	 * Where the clip's forward direction sits in its stitched copy: the copy
	 * is levelled from gravity at the start of the clip (VideoRenderer), and
	 * Studio's exports are centred on LensProfile::PHOTO_FORWARD. 0 when the
	 * clip carries no reading to work it out from; null when it couldn't be
	 * opened, which says nothing about it.
	 */
	/** Bumped when clipForward() changes, so stored defaults are worked out again. 3: an X5's tracks paired by field 80; 4: the OneR's and X3's mounting turns. */
	private const FORWARD_RULE = 4;

	private function clipForward(File $clip): ?float {
		try {
			$handle = $clip->fopen('r');
			if ($handle === false) {
				return null;
			}
			try {
				$trailer = Trailer::read($handle, [Trailer::METADATA, Trailer::IMU, Trailer::FRAMES, Trailer::CUT]);
			} finally {
				fclose($handle);
			}
			$metadata = $trailer->get(Trailer::METADATA);
			$record = $trailer->get(Trailer::IMU);
			$fields = $metadata === null ? [] : Protobuf::fields($metadata);
			$model = Protobuf::firstText($fields, Protobuf::MODEL);
			if ($record === null || $model === null) {
				return 0.0;
			}
			$from = Imu::openingSample($record, $fields, $trailer->get(Trailer::FRAMES), $trailer->get(Trailer::CUT));
			$m = Orientation::level(Imu::gravityUp($record, $model, Imu::OPENING_SAMPLES, $from));
		} catch (FormatError|\InvalidArgumentException $e) {
			return 0.0;
		}
		$f = LensProfile::PHOTO_FORWARD;
		$x = $m[0][0] * $f[0] + $m[0][1] * $f[1] + $m[0][2] * $f[2];
		$z = $m[2][0] * $f[0] + $m[2][1] * $f[1] + $m[2][2] * $f[2];

		return hypot($x, $z) < 0.2 ? 0.0 : round(rad2deg(atan2($x, $z)), 2);
	}

	/**
	 * When the view or the trim (`$kind`) last changed, set or cleared, in
	 * seconds since 1970; null if it never has since this was kept. A linked
	 * desktop compares it with its own changes, and the newer one wins.
	 */
	public function changedAt(File $subject, string $kind): ?float {
		$at = $this->read($subject)['changed'][$kind] ?? null;

		return is_numeric($at) ? (float)$at : null;
	}

	private static function stamp(array $stored, string $kind): array {
		$stored['changed'][$kind] = round(microtime(true), 3);

		return $stored;
	}

	private function read(File $subject, string $kind = ''): array {
		try {
			$data = json_decode($this->folder()->getFile($subject->getId() . "$kind.json")->getContent(), true);
		} catch (NotFoundException $e) {
			return [];
		}

		return \is_array($data) ? $data : [];
	}

	private function write(File $subject, array $data, string $kind = ''): void {
		$folder = $this->folder();
		$name = $subject->getId() . "$kind.json";
		if ($data === [] && $folder->fileExists($name)) {
			$folder->getFile($name)->delete();
			return;
		}
		try {
			$folder->getFile($name)->putContent(json_encode($data));
		} catch (NotFoundException $e) {
			$folder->newFile($name, json_encode($data));
		}
	}

	private function folder(): ISimpleFolder {
		try {
			return $this->appData->getFolder('views');
		} catch (NotFoundException $e) {
			return $this->appData->newFolder('views');
		}
	}
}
