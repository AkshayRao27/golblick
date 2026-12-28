<?php

declare(strict_types=1);

/**
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

namespace OCA\Golblick\Service;

use OCA\Golblick\Insta360\FormatError;
use OCP\Files\File;
use OCP\IConfig;

/**
 * Stitched copies of Insta360 videos, one per file version and width.
 *
 * A plain directory in the app's data folder, not IAppData. ffmpeg writes
 * the file itself, which needs a real path, and playback seeks by byte range,
 * which needs a seekable local file; a stitched copy is hundreds of megabytes,
 * too much to pass through the storage layer in either direction. So this
 * needs the data directory on local disk, which isUsable() checks (an
 * object store as primary storage has no such directory). Nextcloud's file
 * cache doesn't know about these files, and nothing here relies on it.
 *
 * Names are <fileid>-<etag>-<width><VERSION>.mp4, so a changed file gets a
 * new entry, as the panorama cache does, and so does every clip when the
 * stitch itself changes. Work in progress sits next to them under the
 * same name with .part, .log, .status, .pid and a .tables directory, and a
 * copy stitched on the CPU keeps a .shutter beside it for the player
 * (VideoRenderer::writeShutter), also when the copy itself moves out.
 *
 * With "save next to the clip" on, a finished copy is moved out of here into
 * the clip's own folder as <clip>.360.mp4 (BESIDE), an ordinary file that
 * Memories and every other app can see, and an empty <name>.beside marker is
 * left here so the job knows that clip is done -- and doesn't make it again
 * if someone deletes the copy. A trimmed clip's copy there is cut to its trim
 * (VideoRenderer::startCut) and the full one stays in here, so the trim can
 * change; <name>.trimmed holds the trim it was cut to. A copy stitched from
 * only the trimmed part (VideoRenderer::start) has <name>.range while it's in here.
 */
final class VideoStore {
	public function __construct(
		private IConfig $config,
		private Settings $settings,
	) {
	}

	/** Whether the data directory is a local directory this can write into. */
	public function isUsable(): bool {
		if ($this->config->getSystemValue('objectstore', null) !== null) {
			return false;
		}
		$root = $this->root();

		return $root !== null && (is_dir($root) || @mkdir($root, 0770, true)) && is_writable($root);
	}

	public function root(): ?string {
		$data = rtrim((string)$this->config->getSystemValueString('datadirectory', ''), '/');
		$instance = $this->config->getSystemValueString('instanceid', '');
		if ($data === '' || $instance === '') {
			return null;
		}

		return "$data/appdata_$instance/golblick/videos";
	}

	/** What a copy saved next to its clip is called, after the clip's name. */
	public const BESIDE = '.360.mp4';

	public static function besideName(File $master): string {
		return pathinfo($master->getName(), PATHINFO_FILENAME) . self::BESIDE;
	}

	/** The copy saved next to $master, if there is one. */
	public static function beside(File $master): ?File {
		try {
			$node = $master->getParent()->get(self::besideName($master));
		} catch (\Throwable $e) {
			return null;
		}

		return $node instanceof File ? $node : null;
	}

	/**
	 * Whether $file is itself a 360 video: an MP4 marked as one, as the copies
	 * this app saves next to their clips are, and Insta360 Studio's exports.
	 */
	public static function isSphericalVideo(File $file): bool {
		return self::sphericalVideo($file) === true;
	}

	/** As isSphericalVideo, but null when the file couldn't be read. */
	public static function sphericalVideo(File $file): ?bool {
		if (!\in_array($file->getMimetype(), ['video/mp4', 'video/quicktime'], true)) {
			return false;
		}
		try {
			$handle = $file->fopen('r');
		} catch (\Throwable $e) {
			return null;
		}
		if ($handle === false) {
			return null;
		}
		try {
			return SphericalTag::spherical($handle, $file->getSize());
		} finally {
			fclose($handle);
		}
	}

	/** A local path to $file's own bytes, or null if its storage isn't local. */
	public static function localPath(File $file): ?string {
		try {
			$storage = $file->getStorage();
			if (!$storage->isLocal()) {
				return null;
			}
			$local = $storage->getLocalFile($file->getInternalPath());
		} catch (\Throwable $e) {
			return null;
		}

		return \is_string($local) && is_file($local) ? $local : null;
	}

	/**
	 * The local path a player should stream for $file: a clip's stitched copy,
	 * or a 360 MP4's own bytes.
	 */
	public function playable(File $file): ?string {
		if (strcasecmp($file->getExtension(), 'insv') === 0) {
			$master = self::master($file);

			return $master === null ? null : $this->ready($master);
		}

		return self::isSphericalVideo($file) ? self::localPath($file) : null;
	}

	/**
	 * The trim the copy next to the clip was cut to, or null if it's the
	 * whole clip (or there's none).
	 *
	 * @return array{start: float, end: float}|null
	 */
	public function trimmedOf(string $name): ?array {
		$data = json_decode((string)@file_get_contents($this->root() . "/$name.trimmed"), true);
		if (!\is_array($data) || !is_numeric($data['start'] ?? null) || !is_numeric($data['end'] ?? null)) {
			return null;
		}

		return ['start' => (float)$data['start'], 'end' => (float)$data['end']];
	}

	/**
	 * Record the trim the copy just saved next to the clip was cut to. It
	 * replaces one recorded under another version's or width's name, and
	 * stands for as long as that copy does, also while the clip waits to be stitched again.
	 *
	 * @param array{start: float, end: float}|null $trim
	 */
	public function markTrimmed(string $name, ?array $trim): void {
		$root = $this->root();
		if ($root === null) {
			return;
		}
		$this->dropTrimmed((int)$name);
		if ($trim !== null) {
			@file_put_contents("$root/$name.trimmed", json_encode(['start' => $trim['start'], 'end' => $trim['end']]));
		}
	}

	/** Forgets the trim of $fileId's copy next to it, for when that copy goes. */
	public function dropTrimmed(int $fileId): void {
		foreach ($this->trimmedFiles($fileId) as $path) {
			@unlink($path);
		}
	}

	/** @return list<string> */
	private function trimmedFiles(int $fileId): array {
		return glob(($this->root() ?? '/nonexistent') . "/$fileId-*.trimmed") ?: [];
	}

	/**
	 * The part of the clip the copy <name>.mp4 in here holds, when it was
	 * stitched from only that part (VideoRenderer::start), or null for the
	 * whole clip. Written when the stitch starts, so a copy never outlives it.
	 *
	 * @return array{start: float, end: float}|null
	 */
	public function rangeOf(string $name): ?array {
		$data = json_decode((string)@file_get_contents($this->root() . "/$name.range"), true);
		if (!\is_array($data) || !is_numeric($data['start'] ?? null) || !is_numeric($data['end'] ?? null)) {
			return null;
		}

		return ['start' => (float)$data['start'], 'end' => (float)$data['end']];
	}

	/** @param array{start: float, end: float}|null $range */
	public function markRange(string $name, ?array $range): void {
		$root = $this->root();
		if ($root === null) {
			return;
		}
		if ($range === null) {
			@unlink("$root/$name.range");
		} elseif (@file_put_contents("$root/$name.range", json_encode(['start' => $range['start'], 'end' => $range['end']])) === false) {
			throw new FormatError('could not record the part of the clip being stitched');
		}
	}

	/**
	 * The part of the clip the copy playable() serves for $file holds, in
	 * seconds of the clip, when that copy is one cut to a trim: the copy next
	 * to the clip, played from Files once its full copy is gone, or opened
	 * itself. Null when it holds the whole clip.
	 *
	 * @return array{start: float, end: float}|null
	 */
	public function cutOf(File $file): ?array {
		$isClip = strcasecmp($file->getExtension(), 'insv') === 0;
		$master = $isClip ? self::master($file) : MotionStore::clipFor($file);
		if ($master === null) {
			return null;
		}
		if ($isClip) {
			$path = $this->ready($master);
			if ($path === null) {
				return null;
			}
			if (\dirname($path) === $this->root()) {
				return $this->rangeOf(basename($path, '.mp4'));
			}
		} elseif (self::beside($master)?->getId() !== $file->getId()) {
			return null;
		}

		// Under the name that copy had, which can be another version's or width's than the clip's now.
		$trimmed = $this->trimmedFiles($master->getId())[0] ?? null;

		return $trimmed === null ? null : $this->trimmedOf(basename($trimmed, '.trimmed'));
	}

	/** Whether $name's copy has been saved next to its clip (its full copy may still be in here too). */
	public function isBeside(string $name): bool {
		$root = $this->root();

		return $root !== null && is_file("$root/$name.beside");
	}

	/** Record that the copy called $name now lives next to its clip. */
	public function markBeside(string $name): void {
		$root = $this->root();
		if ($root !== null) {
			@touch("$root/$name.beside");
		}
	}

	public static function nameFor(int $fileId, string $etag, int $width): string {
		return "$fileId-$etag-$width" . self::VERSION;
	}

	/**
	 * Bump to stitch every clip again after a change to the geometry. Until a
	 * clip is remade, the old copy keeps playing (ready()). '-c' marked the
	 * sensor crop (Calibration::forVideo), '-d' the rolling shutter undone on
	 * the GPU (worker/stitch.cl), '-e' the X3's too and the 56-byte form's
	 * frames timed by field 28 (Imu::frameTimes), '-f' the two-band hand-over
	 * with no lens balance (RemapTables), the gyroscope read at its full scale,
	 * the X5's rolling shutter and the X5's lens curve from its calibration,
	 * '-g' an X5's tracks paired with its lenses by field 80 (VideoRenderer),
	 * '-h' the OneR's and X3's mounting turns (Imu::MOUNTING), which only their
	 * copies need: the rest are carried over (carryForward, RedoMountedLevelling);
	 * AGENT-NOTES.md, "Video spheres" (Re-stitching after a geometry change).
	 */
	public const VERSION = '-h';

	/** Earlier VERSIONs, newest first, whose copies still play until a clip is remade. */
	private const EARLIER = ['-g', '-f', '-e', '-d', '-c', ''];

	/** What a finished copy leaves in here under its name; anything else is work in progress. */
	private const FINISHED = ['mp4', 'beside', 'shutter', 'trimmed', 'range'];

	public function nameOf(File $file): string {
		return self::nameFor($file->getId(), $file->getEtag(), $this->settings->videoWidth());
	}

	/**
	 * The file a clip's stitched copy is keyed on: the clip's first file.
	 * A OneR or X3 clip's second-lens file (_10_) and any clip's low-resolution
	 * copy (LRV_..._11_) play the same video, so they are resolved to their
	 * VID_..._00_ partner in the same folder. Null if there is none.
	 */
	public static function master(File $file): ?File {
		$name = $file->getName();
		if (preg_match('/^VID_\d{8}_\d{6}_00_\d+(?:\(\d+\))?\.insv$/i', $name)) {
			return $file;
		}
		if (!preg_match('/^(?:VID|LRV)_(\d{8}_\d{6})_1[01]_(\d+)\.(?:insv|lrv)$/i', $name, $m)) {
			return null;
		}
		try {
			$partner = $file->getParent()->get('VID_' . $m[1] . '_00_' . $m[2] . '.insv');
		} catch (\Throwable $e) {
			return null;
		}

		return $partner instanceof File ? $partner : null;
	}

	/**
	 * A local path to the stitched copy, or null if there isn't one: the copy
	 * in here at the current width, or else the one saved next to the clip.
	 * That one is served only from local storage; on any other (object
	 * storage, encryption) getting a path would mean copying the whole video
	 * first, so it doesn't play from Files there, though it's still a normal
	 * file everywhere else.
	 */
	public function ready(File $file): ?string {
		$root = $this->root();
		if ($root === null) {
			return null;
		}
		// The current copy, or else one from before VERSION while it's remade.
		foreach ($this->candidates($file) as $candidate) {
			if (is_file("$root/$candidate.mp4")) {
				return "$root/$candidate.mp4";
			}
		}
		$beside = self::beside($file);

		return $beside === null ? null : self::localPath($beside);
	}

	/** The names $file's copy may have, newest first. @return list<string> */
	private function candidates(File $file): array {
		$name = $this->nameOf($file);
		$base = substr($name, 0, -\strlen(self::VERSION));

		return [$name, ...array_map(fn (string $earlier): string => $base . $earlier, self::EARLIER)];
	}

	/**
	 * A local path to what the player needs to undo the rolling shutter of
	 * the copy playable() serves for $file, or null: a copy stitched on the
	 * GPU has it undone already, and one from before the player could do it
	 * has nothing to undo it with.
	 */
	public function shutter(File $file): ?string {
		$root = $this->root();
		$isClip = strcasecmp($file->getExtension(), 'insv') === 0;
		$master = $isClip ? self::master($file) : MotionStore::clipFor($file);
		if ($root === null || $master === null) {
			return null;
		}
		$path = $isClip ? $this->ready($master) : null;
		$name = null;
		if ($path !== null && \dirname($path) === $root) {
			$name = basename($path, '.mp4');
		} elseif ($path !== null || !$isClip) {
			// The copy saved next to the clip: the newest one marked as such.
			foreach ($this->candidates($master) as $candidate) {
				if (is_file("$root/$candidate.beside")) {
					$name = $candidate;
					break;
				}
			}
		}

		return $name !== null && is_file("$root/$name.shutter") ? "$root/$name.shutter" : null;
	}

	/**
	 * Every finished entry's name, as a set, so the job can skip them without opening anything.
	 *
	 * @return array<string, true>
	 */
	public function finishedNames(): array {
		$names = [];
		foreach (glob(($this->root() ?? '/nonexistent') . '/*.mp4') ?: [] as $path) {
			$name = basename($path, '.mp4');
			if (!str_ends_with($name, '.part')) {
				$names[$name] = true;
			}
		}
		foreach (glob(($this->root() ?? '/nonexistent') . '/*.beside') ?: [] as $path) {
			$names[basename($path, '.beside')] = true;
		}

		return $names;
	}

	/** @return array{files: int, bytes: int, current: int} */
	public function stats(): array {
		$suffix = '-' . $this->settings->videoWidth() . self::VERSION;
		$files = $bytes = $current = 0;
		foreach (array_keys($this->finishedNames()) as $name) {
			$files++;
			// A copy saved next to its clip counts, but its size is the user's storage, not this cache.
			$bytes += (int)@filesize($this->root() . "/$name.mp4");
			if (str_ends_with($name, $suffix)) {
				$current++;
			}
		}

		return ['files' => $files, 'bytes' => $bytes, 'current' => $current];
	}

	/**
	 * Removes everything except a render in progress, whose files the job
	 * still needs, and the markers of copies saved next to their clips: those
	 * copies are users' files, which this doesn't touch, and dropping their
	 * markers would only have them made again on top of themselves.
	 */
	public function clear(?string $keep = null): int {
		$removed = 0;
		foreach (glob(($this->root() ?? '/nonexistent') . '/*') ?: [] as $path) {
			// Keep the GPU worker's heartbeat: without it the settings page
			// says no worker has been seen.
			if (($keep !== null && str_starts_with(basename($path), $keep . '.')) || str_ends_with($path, '.beside')
				|| str_ends_with($path, '.trimmed') || basename($path) === 'worker.json'
				|| (str_ends_with($path, '.shutter') && is_file(substr($path, 0, -\strlen('.shutter')) . '.beside'))) {
				continue;
			}
			if (is_dir($path)) {
				self::removeDirectory($path);
			} else {
				@unlink($path);
			}
			$removed += str_ends_with($path, '.mp4') && !str_ends_with($path, '.part.mp4') ? 1 : 0;
		}

		return $removed;
	}

	/**
	 * Drops older versions or widths of the same file once a new one is
	 * finished. Not the trim of the copy next to the clip, which stays until
	 * the new one takes its place (markTrimmed).
	 */
	public function dropOthers(int $fileId, string $keep): void {
		foreach (glob(($this->root() ?? '/nonexistent') . "/$fileId-*.mp4") ?: [] as $path) {
			if (basename($path, '.mp4') !== $keep && !str_ends_with($path, '.part.mp4')) {
				@unlink($path);
			}
		}
		foreach (glob(($this->root() ?? '/nonexistent') . "/$fileId-*.beside") ?: [] as $path) {
			if (basename($path, '.beside') !== $keep) {
				@unlink($path);
			}
		}
		foreach (glob(($this->root() ?? '/nonexistent') . "/$fileId-*.shutter") ?: [] as $path) {
			if (basename($path, '.shutter') !== $keep) {
				@unlink($path);
			}
		}
		foreach (glob(($this->root() ?? '/nonexistent') . "/$fileId-*.range") ?: [] as $path) {
			if (basename($path, '.range') !== $keep) {
				@unlink($path);
			}
		}
	}

	/**
	 * After a bump that changes only some clips' copies: renames each finished
	 * copy marked $from, and what it left in here, to the current VERSION
	 * where $unchanged($fileId) says the clip's copy would come out the same,
	 * so the job doesn't stitch it again. The others keep $from and play until
	 * they are remade. Work in progress is left alone: a copy finished after
	 * this is stitched once more.
	 *
	 * @param callable(int): bool $unchanged
	 * @return array{carried: int, kept: int} copies renamed, copies left to be remade
	 */
	public function carryForward(string $from, callable $unchanged): array {
		$root = $this->root();
		$verdicts = [];
		foreach (self::FINISHED as $suffix) {
			foreach (glob(($root ?? '/nonexistent') . "/*$from.$suffix") ?: [] as $path) {
				$name = basename($path, ".$suffix");
				if (!preg_match('/^(\d+)-[^.]+-\d+' . preg_quote($from, '/') . '$/', $name, $m)) {
					continue;
				}
				$verdicts[$name] ??= $unchanged((int)$m[1]);
				$target = "$root/" . substr($name, 0, -\strlen($from)) . self::VERSION . ".$suffix";
				if ($verdicts[$name] && !file_exists($target)) {
					rename($path, $target);
				}
			}
		}
		$carried = \count(array_filter($verdicts));

		return ['carried' => $carried, 'kept' => \count($verdicts) - $carried];
	}

	/** How many copies are marked as saved next to their clips. */
	public function besideCount(): int {
		return \count(glob(($this->root() ?? '/nonexistent') . '/*.beside') ?: []);
	}

	/** Forgets that $fileId's copy was saved next to it, so it's made again. The trim it was cut to is dropTrimmed()'s. */
	public function dropMarkers(int $fileId): void {
		foreach (glob(($this->root() ?? '/nonexistent') . "/$fileId-*.beside") ?: [] as $path) {
			$base = substr($path, 0, -\strlen('.beside'));
			@unlink($path);
			// A trimmed clip's full copy is still in here, and still needs it.
			if (!is_file("$base.mp4")) {
				@unlink("$base.shutter");
			}
		}
	}

	public static function removeDirectory(string $path): void {
		foreach (glob("$path/*") ?: [] as $entry) {
			@unlink($entry);
		}
		@rmdir($path);
	}
}
