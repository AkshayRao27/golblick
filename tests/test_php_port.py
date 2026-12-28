"""The Nextcloud app's PHP against the library it is a port of, on the same input."""

import base64

import php_app
import pytest

from golblick.errors import FormatError
from golblick.vendors.insta360 import calibration, keyframe, metadata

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
