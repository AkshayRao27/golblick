<?php

declare(strict_types=1);

/**
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

namespace OCA\Golblick\Insta360;

/**
 * Just enough protobuf wire format to read record 0x0101.
 *
 * Insta360 publishes no schema, so this deliberately does not model the
 * message: it walks the wire format and hands back fields by number. A
 * firmware revision that adds or renumbers fields then degrades to "that field
 * is missing" rather than failing to parse.
 */
final class Protobuf {
	public const SERIAL = 1;
	public const MODEL = 2;
	public const FIRMWARE = 3;
	public const CALIBRATION_EQUIDISTANT = 5;
	/** In a video, frame 0's timecode on the inertial clock. */
	public const FIRST_FRAME = 24;
	/** In a video, how long the sensor takes to read a frame, top row to bottom, in ms (a double). */
	public const READOUT = 25;
	/** In a video, ms from the frame clock to when a frame was seen, in the 56-byte inertial form (a double). */
	public const FRAME_OFFSET = 28;
	/** In a video, the part of each lens's sensor the frame keeps. */
	public const SENSOR_CROP = 27;
	/** The inertial sensors' ranges, {1: g, 2: degrees per second}, which the 20-byte form counts 1/32768ths of. */
	public const FULL_SCALE = 65;
	/** In a video with both lenses in one file, which lens the first track holds: 1 means lens 1. */
	public const TRACK_ORDER = 80;
	public const CALIBRATION_POLY = 53;
	public const CALIBRATION_MEI = 54;

	/**
	 * @return array<int, list<string|int>> field number => values, in order
	 */
	public static function fields(string $buffer): array {
		$out = [];
		$pos = 0;
		$length = \strlen($buffer);

		while ($pos < $length) {
			$key = self::varint($buffer, $pos);
			$number = $key >> 3;
			$wire = $key & 7;
			if ($number === 0) {
				throw new FormatError('field number 0 is not valid');
			}

			switch ($wire) {
				case 0:
					$value = self::varint($buffer, $pos);
					break;
				case 1:
					$value = self::take($buffer, $pos, 8);
					break;
				case 5:
					$value = self::take($buffer, $pos, 4);
					break;
				case 2:
					$value = self::take($buffer, $pos, self::varint($buffer, $pos));
					break;
				default:
					throw new FormatError("unsupported wire type {$wire}");
			}
			$out[$number][] = $value;
		}

		return $out;
	}

	/**
	 * The SENSOR_CROP submessage: source width and height, kept width and
	 * height, x and y, in calibration-reference pixels. A missing x or y reads
	 * as 0, as the OneR and X3 write it. Null if absent or not that shape.
	 * Port of metadata.sensor_crop() in the library.
	 *
	 * @return array{int, int, int, int, int, int}|null
	 */
	public static function sensorCrop(array $fields): ?array {
		foreach ($fields[self::SENSOR_CROP] ?? [] as $value) {
			if (!\is_string($value)) {
				continue;
			}
			try {
				$inner = self::fields($value);
			} catch (FormatError $e) {
				continue;
			}
			$crop = [];
			for ($number = 1; $number <= 6; ++$number) {
				$found = $inner[$number][0] ?? null;
				if ($found === null && $number >= 5) {
					$crop[] = 0;
				} elseif (\is_int($found)) {
					$crop[] = $found;
				} else {
					continue 2;
				}
			}

			return $crop;
		}

		return null;
	}

	/**
	 * The FULL_SCALE submessage as [g, degrees per second], as metadata.py's
	 * full_scale(); null if absent or not that shape.
	 *
	 * @return array{int, int}|null
	 */
	public static function fullScale(array $fields): ?array {
		foreach ($fields[self::FULL_SCALE] ?? [] as $value) {
			if (!\is_string($value)) {
				continue;
			}
			try {
				$inner = self::fields($value);
			} catch (FormatError $e) {
				continue;
			}
			$g = $inner[1][0] ?? null;
			$degrees = $inner[2][0] ?? null;
			if (\is_int($g) && \is_int($degrees) && $g > 0 && $degrees > 0) {
				return [$g, $degrees];
			}
		}

		return null;
	}

	public static function firstInt(array $fields, int $number): ?int {
		foreach ($fields[$number] ?? [] as $value) {
			if (\is_int($value)) {
				return $value;
			}
		}

		return null;
	}

	public static function firstText(array $fields, int $number): ?string {
		foreach ($fields[$number] ?? [] as $value) {
			if (\is_string($value)) {
				return $value;
			}
		}

		return null;
	}

	/** The next $size bytes. A length past PHP's integers comes out of varint() negative. */
	private static function take(string $buffer, int &$pos, int $size): string {
		if ($size < 0 || $size > \strlen($buffer) - $pos) {
			throw new FormatError('a field runs past the buffer');
		}
		$value = substr($buffer, $pos, $size);
		$pos += $size;

		return $value;
	}

	private static function varint(string $buffer, int &$pos): int {
		$result = 0;
		$shift = 0;
		$length = \strlen($buffer);
		while (true) {
			if ($pos >= $length) {
				throw new FormatError('truncated varint');
			}
			$byte = \ord($buffer[$pos]);
			++$pos;
			$result |= ($byte & 0x7F) << $shift;
			if (($byte & 0x80) === 0) {
				return $result;
			}
			$shift += 7;
			if ($shift > 63) {
				throw new FormatError('varint too long');
			}
		}
	}
}
