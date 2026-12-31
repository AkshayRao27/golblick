<?php

declare(strict_types=1);

/**
 * A stand-in for the parts of Nextcloud the app's jobs use: files in a real
 * directory, settings in memory, and an ffmpeg that writes what it is told.
 */

namespace OCP\BackgroundJob {
	abstract class TimedJob {
		public const TIME_INSENSITIVE = 0;

		public function __construct($time) {
		}

		public function setInterval(int $seconds): void {
		}

		public function setTimeSensitivity(int $sensitivity): void {
		}

		public function setAllowParallelRuns(bool $allow): void {
		}
	}
	abstract class QueuedJob {
		public function __construct($time) {
		}
	}
}

namespace OCP\AppFramework {
	class App {
	}
}

namespace OCP\EventDispatcher {
	class Event {
	}
}

namespace OCP\Files {
	class NotFoundException extends \Exception {
	}
}

namespace OCP\DB\QueryBuilder {
	interface IQueryBuilder {
		public const PARAM_INT_ARRAY = 101;
	}
}

namespace OCP\FilesMetadata {
	interface IFilesMetadataManager {
		public const PROCESS_LIVE = 1;
		public const PROCESS_BACKGROUND = 2;
		public const PROCESS_NAMED = 4;
	}
}

namespace OCP\FilesMetadata\Event {
	class MetadataLiveEvent extends \OCP\EventDispatcher\Event {
		public bool $requested = false;

		public function __construct(private $node, private $metadata = null) {
		}

		public function getNode() {
			return $this->node;
		}

		public function getMetadata() {
			return $this->metadata;
		}

		public function requestBackgroundJob(): void {
			$this->requested = true;
		}
	}
	class MetadataBackgroundEvent extends MetadataLiveEvent {
	}
	class MetadataNamedEvent extends MetadataLiveEvent {
		public function getName(): string {
			return 'golblick-sphere';
		}
	}
}

namespace {
	use OCA\Golblick\BackgroundJob\VideoRender;
	use OCA\Golblick\Service\BakeQueue;
	use OCA\Golblick\Service\MotionStore;
	use OCA\Golblick\Service\Settings;
	use OCA\Golblick\Service\StitchQueue;
	use OCA\Golblick\Service\VideoDecoder;
	use OCA\Golblick\Service\VideoRenderer;
	use OCA\Golblick\Service\VideoStore;
	use OCA\Golblick\Service\ViewStore;

	// Every other name of Nextcloud's or PSR's the app mentions is an interface here, with nothing in it.
	spl_autoload_register(static function (string $class): void {
		if (preg_match('/^(OCP|Psr)\\\\(.+\\\\)?(\w+)$/', $class, $m)) {
			eval('namespace ' . rtrim($m[1] . '\\' . $m[2], '\\') . "; interface {$m[3]} {}");
		}
	});

	/** A file or folder of a user's, really at $path. */
	abstract class Node {
		private static array $ids = [];
		/** Names that can't be written or opened. */
		public static array $broken = [];
		/** Called once before a file is opened. */
		public static ?Closure $onOpen = null;

		public function __construct(public string $path, public Nextcloud $nc) {
		}

		public function getId(): int {
			return self::$ids[$this->path] ??= 100 + \count(self::$ids);
		}

		public function getName(): string {
			return basename($this->path);
		}

		public function getPath(): string {
			return $this->path;
		}

		public function getInternalPath(): string {
			return $this->path;
		}

		public function getParent(): Folder {
			return new Folder(\dirname($this->path), $this->nc);
		}

		public function getStorage(): object {
			return new class {
				public function isLocal(): bool {
					return true;
				}

				public function getLocalFile(string $path): string {
					return $path;
				}
			};
		}
	}

	final class Folder extends Node implements OCP\Files\Folder {
		public function nodeExists(string $name): bool {
			return file_exists("$this->path/$name");
		}

		public function get(string $name): Node {
			if (!$this->nodeExists($name)) {
				throw new OCP\Files\NotFoundException($name);
			}

			return new File("$this->path/$name", $this->nc);
		}

		public function newFile(string $name, $content = null): File {
			$file = new File("$this->path/$name", $this->nc);
			$file->putContent($content);

			return $file;
		}
	}

	final class File extends Node implements OCP\Files\File {
		public function getEtag(): string {
			return 'etag';
		}

		public function getExtension(): string {
			return pathinfo($this->path, PATHINFO_EXTENSION);
		}

		public function getMimetype(): string {
			return str_ends_with($this->path, '.mp4') ? 'video/mp4' : 'video/x-insv';
		}

		public function getMTime(): int {
			return filemtime($this->path);
		}

		public function getSize(): int {
			return filesize($this->path);
		}

		public function getOwner(): object {
			return $this->nc->user;
		}

		public function isEncrypted(): bool {
			return false;
		}

		public function fopen(string $mode) {
			[$then, self::$onOpen] = [self::$onOpen, null];
			if ($then !== null) {
				$then();
			}

			return \in_array($this->getName(), self::$broken, true) ? false : fopen($this->path, $mode);
		}

		public function putContent($content): void {
			if (\in_array($this->getName(), self::$broken, true)) {
				throw new Exception('not permitted');
			}
			file_put_contents($this->path, $content);
		}

		public function delete(): void {
			unlink($this->path);
		}
	}

	/** One of the app's own data folders. */
	final class AppFolder implements OCP\Files\SimpleFS\ISimpleFolder {
		public array $files = [];
		/** Called once before a file is written. */
		public ?Closure $onWrite = null;

		public function fileExists(string $name): bool {
			return isset($this->files[$name]);
		}

		public function getDirectoryListing(): array {
			return array_map(fn (string $name): object => new class($this, $name) {
				public function __construct(private AppFolder $folder, private string $name) {
				}

				public function getName(): string {
					return $this->name;
				}

				public function delete(): void {
					unset($this->folder->files[$this->name]);
				}
			}, array_keys($this->files));
		}

		public function getFile(string $name): object {
			return $this->files[$name] ?? throw new OCP\Files\NotFoundException($name);
		}

		public function newFile(string $name, string $content): void {
			[$then, $this->onWrite] = [$this->onWrite, null];
			if ($then !== null) {
				$then();
			}
			$this->files[$name] = new class($content) {
				public function __construct(public string $content) {
				}

				public function getContent(): string {
					return $this->content;
				}

				public function putContent(string $content): void {
					$this->content = $content;
				}
			};
		}
	}

	/** Takes any call and does nothing, or what $on says for it. */
	final class Anything implements OCP\AppFramework\Utility\ITimeFactory, OCP\IDBConnection, OCP\Files\IMimeTypeLoader,
		OCP\Files\Config\IUserMountCache, OCP\Files\IRootFolder, Psr\Log\LoggerInterface, OCP\IUserSession, OCP\IUser,
		OCP\IBinaryFinder, OCP\ITempManager, OCP\BackgroundJob\IJobList, OCP\FilesMetadata\IFilesMetadataManager,
		Psr\Container\ContainerInterface, OCP\Migration\IOutput {
		public array $calls = [];

		public function __construct(private array $on = []) {
		}

		public function __call(string $name, array $arguments) {
			$this->calls[] = [$name, ...$arguments];

			return isset($this->on[$name]) ? $this->on[$name](...$arguments) : null;
		}
	}

	final class Config implements OCP\IAppConfig, OCP\IConfig, OCP\Files\IAppData {
		public array $values = [];
		public array $folders = [];

		public function __construct(private array $system) {
		}

		public function getValueString(string $app, string $key, string $default = ''): string {
			return $this->values[$key] ?? $default;
		}

		public function setValueString(string $app, string $key, string $value): void {
			$this->values[$key] = $value;
		}

		public function getValueBool(string $app, string $key, bool $default = false): bool {
			return $this->values[$key] ?? $default;
		}

		public function setValueBool(string $app, string $key, bool $value): void {
			$this->values[$key] = $value;
		}

		public function deleteKey(string $app, string $key): void {
			unset($this->values[$key]);
		}

		public function getSystemValue(string $key, $default = null) {
			return $this->system[$key] ?? $default;
		}

		public function getSystemValueString(string $key, string $default = ''): string {
			return $this->system[$key] ?? $default;
		}

		public function getFolder(string $name): AppFolder {
			return $this->folders[$name] ?? throw new OCP\Files\NotFoundException($name);
		}

		public function newFolder(string $name): AppFolder {
			return $this->folders[$name] = new AppFolder();
		}
	}

	final class Nextcloud {
		public Config $config;
		public Settings $settings;
		public VideoStore $store;
		public ViewStore $views;
		public MotionStore $motion;
		public VideoRenderer $renderer;
		public VideoRender $job;
		public Anything $log;
		public Anything $user;
		public Anything $mounts;
		public Anything $root;
		public Folder $folder;
		public string $videos;
		/** Clips in the file cache, for the job to find. */
		public array $clips = [];

		public function __construct(string $dir) {
			mkdir("$dir/files");
			mkdir("$dir/bin");
			$this->videos = "$dir/appdata_test/golblick/videos";
			mkdir($this->videos, 0770, true);
			// ffmpeg writes "cut" to its last argument, a cut's work file; ffprobe describes any copy the same.
			file_put_contents("$dir/bin/ffmpeg", "#!/bin/sh\nfor out; do :; done\nprintf cut > \"\$out\"\n");
			file_put_contents("$dir/bin/ffprobe", "#!/bin/sh\necho '{\"streams\":[{\"codec_type\":\"video\",\"r_frame_rate\":\"30/1\",\"width\":2880}]}'\n");
			chmod("$dir/bin/ffmpeg", 0755);
			chmod("$dir/bin/ffprobe", 0755);
			$this->user = new Anything(['getUID' => fn () => 'alex']);
			$this->folder = new Folder("$dir/files", $this);
			$this->config = new Config(['datadirectory' => $dir, 'instanceid' => 'test', 'preview_ffmpeg_path' => "$dir/bin/ffmpeg"]);
			$this->settings = new Settings($this->config, $this->config);
			foreach (['video_render', 'video_beside'] as $flag) {
				$this->settings->setFlag($flag, true);
			}
			$this->log = new Anything();
			$decoder = new VideoDecoder($this->config, new Anything(), new Anything());
			$this->store = new VideoStore($this->config, $this->settings);
			$this->views = new ViewStore($this->config);
			$this->motion = new MotionStore($this->config, $this->log, $decoder);
			$bake = new BakeQueue($this->store, $this->motion);
			$stitch = new StitchQueue($this->store, $bake, $this->config);
			$this->renderer = new VideoRenderer($decoder, $this->store, $this->settings, new Anything(), $this->log, $stitch, $this->motion);
			$this->mounts = new Anything(['getMountsForFileId' => fn (int $id) => isset($this->clips[$id])
				? [new Anything(['getUser' => fn () => $this->user])] : []]);
			$this->root = new Anything(['getUserFolder' => fn () => new Anything(['getFirstNodeById' => fn (int $id) => $this->clips[$id] ?? null])]);
			$this->job = new VideoRender(new Anything(), $this->settings, $this->store, $this->renderer, $this->views, $bake, $stitch,
				$this->config, $this->database(), new Anything(['getId' => fn () => 1, 'exists' => fn () => false]), $this->mounts, $this->root, $this->log);
		}

		/** A clip of the user's, with $copy as its finished copy in the app's data and $beside as the one next to it. */
		public function clip(string $name, ?string $copy = null, ?string $beside = null): File {
			$clip = $this->folder->newFile($name, 'clip');
			$this->clips[$clip->getId()] = $clip;
			$entry = $this->store->nameOf($clip);
			if ($copy !== null) {
				file_put_contents("$this->videos/$entry.mp4", $copy);
			}
			if ($beside !== null) {
				$this->folder->newFile(VideoStore::besideName($clip), $beside);
				$this->store->markBeside($entry);
			}

			return $clip;
		}

		/** The smallest MP4 that Google's tag marks as a 360° video. */
		public function spherical(): string {
			$uuid = 'uuid' . hex2bin('ffcc8263f8554a938814587a02521fdd') . 'equirectangular';
			$tag = pack('N', 4 + \strlen($uuid)) . $uuid;

			return pack('N', 8 + \strlen($tag)) . 'moov' . $tag;
		}

		/** Ends the cut that is running for $clip the way a restart does: no process, and no word of it. */
		public function interrupt(File $clip): void {
			$work = "$this->videos/" . VideoRenderer::cutName($this->store->nameOf($clip));
			for ($i = 0; $i < 250 && !is_file("$work.status"); ++$i) {
				usleep(20000);
			}
			unlink("$work.status");
		}

		/** What the copy next to $clip holds. */
		public function beside(File $clip): ?string {
			return VideoStore::beside($clip) === null ? null : file_get_contents(VideoStore::beside($clip)->path);
		}

		/** One run of the job by cron, first letting what the last one started finish. */
		public function cron(): void {
			$name = $this->current()['name'] ?? null;
			for ($i = 0; $i < 250 && $name !== null && !is_file("$this->videos/" . VideoRenderer::cutName($name) . '.status'); ++$i) {
				usleep(20000);
			}
			$this->run();
		}

		/** One run of the job, at once. */
		public function run(): void {
			(new ReflectionMethod($this->job, 'run'))->invoke($this->job, null);
		}

		public function current(): ?array {
			return $this->job->current();
		}

		/** The clips as rows of the file cache, whatever the query. */
		private function database(): Anything {
			$query = new class($this) implements OCP\DB\QueryBuilder\IQueryBuilder {
				public function __construct(private Nextcloud $nc) {
				}

				public function __call(string $name, array $arguments) {
					if ($name !== 'executeQuery') {
						return $this;
					}
					$rows = array_map(static fn (File $clip): array => ['fileid' => $clip->getId(), 'etag' => $clip->getEtag(),
						'name' => $clip->getName(), 'size' => $clip->getSize(), 'parent' => 1], array_values($this->nc->clips));

					return new Anything(['fetch' => static function () use (&$rows) {
						return array_shift($rows) ?? false;
					}]);
				}
			};

			return new Anything(['getQueryBuilder' => static fn () => $query]);
		}
	}
}
