"""The Nextcloud app's PHP against the library it is a port of, on the same input."""

import base64
import struct

import php_app
import pytest
from conftest import write_file

from golblick.errors import FormatError
from golblick.vendors.insta360 import calibration, imu, keyframe, metadata

REFUSED = """
use OCA\\Golblick\\Insta360\\FormatError;
use OCA\\Golblick\\Insta360\\Protobuf;
return array_map(static function (string $record) {
    try {
        Protobuf::fields(base64_decode($record));
        return 'read';
    } catch (FormatError $e) {
        return $e->getMessage();
    }
}, $in);
"""


def _varint(value: int) -> bytes:
    out = b""
    while value > 0x7F:
        out += bytes([value & 0x7F | 0x80])
        value >>= 7
    return out + bytes([value])


def _field(number: int, wire: int, value: bytes) -> bytes:
    return _varint(number << 3 | wire) + (_varint(len(value)) if wire == 2 else b"") + value


BROKEN = {
    # As a signed 64-bit number this length is -11: read as that, the reader goes back to the start for ever.
    "length past the integers": b"\x12\xf5" + b"\xff" * 8 + b"\x01",
    "truncated fixed32": b"\x0d\0\0",
    "truncated fixed64": b"\x09\0\0\0\0",
    "length past the end": b"\x12\x20abc",
}


@pytest.mark.parametrize("record", BROKEN.values(), ids=BROKEN)
def test_a_broken_metadata_record_is_refused_by_both(record):
    with pytest.raises(FormatError):
        metadata.parse(record)
    (answer,) = php_app.run(REFUSED, [base64.b64encode(record).decode()], memory="64M")
    assert answer != "read"


def test_a_calibration_that_isnt_numbers_is_refused_by_both():
    lens = "1520_1520_0_0_90"
    text = f"2_x_{lens}_1500_4560_1520_0_0_90_6080_3040_1"
    with pytest.raises(calibration.CalibrationError):
        calibration.parse(text, 5)
    assert php_app.run("""
use OCA\\Golblick\\Insta360\\Calibration;
use OCA\\Golblick\\Insta360\\FormatError;
$read = [Calibration::lensOffset('2_x' . str_repeat('_1', 32)), Calibration::radialCorrection('2_x' . str_repeat('_1', 38), 1.0, 100)];
try {
    $read[] = Calibration::parse($in)->lenses;
} catch (FormatError $e) {
    $read[] = null;
}
return $read;
""", text) == [None, None, None]


def test_a_keyframe_record_that_ends_at_its_start_code_is_refused():
    with pytest.raises(FormatError):
        keyframe.parse(b"\0" * 22 + b"\0\0\0\x01", None)


def test_the_seam_goes_the_same_way_where_every_way_costs_the_same():
    numpy = pytest.importorskip("numpy")
    from golblick import render

    # Clipped to white in both lenses, a patch of sky costs nothing anywhere.
    grid = numpy.random.default_rng(1).random((48, 256)) * 20
    grid[10:30, 40:90] = 0.0
    path = render._cheapest_cycle(grid)
    assert php_app.run("use OCA\\Golblick\\Render\\Seam;\nreturn Seam::cheapestCycle($in);",
                       grid.tolist()) == path.tolist()


@pytest.mark.parametrize("frames, skip, exposure, readout", [
    (30, 0, 0.001, 32.9),    # exposures growing by 1 ms a frame, so the frames' middles are closer than the log's stamps
    (4, 3, 0.0, 27.0),       # cut down to its last frame
])
def test_a_readout_is_held_against_the_frame_logs_own_spacing(tmp_path, frames, skip, exposure, readout):
    period = 1000 / 30
    record = b"".join(struct.pack("<q6d", i * 10, 1, 0, 0, 0, 0.5, 0) for i in range(200))
    log = b"".join(struct.pack("<qd", round(k * period), 0.0001 + exposure * k) for k in range(frames))
    fields = (_field(2, 2, b"Insta360 OneR") + _field(24, 0, _varint(0))
              + _field(25, 1, struct.pack("<d", readout)) + _field(28, 1, struct.pack("<d", 0.0)))
    records = [(0x0101, fields), (0x0300, record), (0x0400, log)]
    if skip:
        records.append((0x3D00, struct.pack("<4sHHII12x", b"TEO1", 1, 0, skip, 0)))
    clip = write_file(tmp_path / "VID_20260101_120000_00_001.insv", records, leading=b"\0\0\0\x20ftypisom0000")

    assert imu.motion(clip).readout == pytest.approx(readout / 1000)
    given = [base64.b64encode(part).decode() for part in (fields, log)]
    assert php_app.run("""
use OCA\\Golblick\\Insta360\\Imu;
use OCA\\Golblick\\Insta360\\Protobuf;
[$fields, $log] = array_map('base64_decode', $in);
return Imu::readout(Protobuf::fields($fields), 'Insta360 OneR', $log, 56);
""", given) == pytest.approx(readout / 1000)
