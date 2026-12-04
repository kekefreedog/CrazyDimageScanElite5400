"""Render scanner RGB for display using per-frame levels and a Little CMS ICC transform."""
import math
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2 as cv
import numpy as np

from scan_presets import SUPPORT, tool

SRGB = Path("/System/Library/ColorSync/Profiles/sRGB Profile.icc")
LINEAR_SRGB = SUPPORT / "Software" / "Linear sRGB.icc"  # macOS kCGColorSpaceLinearSRGB
PROFILES = SUPPORT / "Official Minolta" / "Profiles"


def auto_levels(image):
    height, width = image.shape[:2]
    # Meter the film interior. Area averaging keeps individual dust or noise pixels
    # from setting the black point and gives different scan DPIs comparable metering.
    x, y = width // 20, height // 20
    sample = image[y:height-y, x:width-x]
    scale = min(1.0, 640 / max(sample.shape[:2]))
    if scale < 1:
        size = (max(1, round(sample.shape[1] * scale)), max(1, round(sample.shape[0] * scale)))
        sample = cv.resize(sample, size, interpolation=cv.INTER_AREA)
    # VueScan documents black/white histogram clipping of 0% / 1% and a 95% white target.
    black, white = np.percentile(sample, [0, 99], axis=(0, 1))
    peak = np.iinfo(image.dtype).max
    span = white - black
    if np.max(span) <= peak / 255:
        return False
    if np.min(span) <= peak / 255:
        # A nearly constant channel provides no reliable white balance. Keep its ratios.
        black = np.full(3, np.min(black))
        white = np.full(3, np.max(white))

    ramp = np.arange(peak + 1, dtype=np.float64)
    for channel in range(3):
        levels = np.clip(ramp, black[channel], white[channel])
        table = cv.normalize(levels, None, 0, peak * 0.95, cv.NORM_MINMAX).ravel()
        image[:, :, channel] = np.rint(table).astype(image.dtype)[image[:, :, channel]]
    return True


def convert(source, output, input_profile, output_profile, bits):
    # With no -n switch, Little CMS gives an embedded source ICC precedence.
    result = subprocess.run([tool("tificc"), f"-w{bits}", "-t1", "-e", f"-i{input_profile}",
                             f"-o{output_profile}", source, output], capture_output=True, text=True)
    if result.returncode:
        raise ValueError(f"Little CMS could not convert the scan. {result.stderr.strip()}")


def render(source, output, bits, dpi, ev=0.0, auto=True, optical=False):
    if bits not in (8, 16):
        raise ValueError("Auto tone needs an 8- or 16-bit RGB output.")
    profile = PROFILES / ("MLTF5400p.icc" if bits == 16 else "MLTF5400.icc")
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".levels-") as directory:
        stage = Path(directory)
        linear = stage / "linear.tif"
        convert(source, linear, profile if auto else SRGB, LINEAR_SRGB, 16)
        image = cv.imread(str(linear), cv.IMREAD_UNCHANGED)
        if image is None or image.ndim != 3 or image.shape[2] != 3 or image.dtype != np.uint16:
            raise ValueError(f"Could not read the color-managed RGB from {source}.")
        normalized = auto and auto_levels(image)
        # Metering normalizes the capture exposure. Restore the user's EV after
        # that step, or simulate it when working with an unadjusted capture.
        if ev and (normalized or not optical):
            gain = 2 ** ev
            cv.multiply(image, (gain, gain, gain, 0), dst=image)
        levels = stage / "leveled.tif"
        # tificc copies strip geometry. Whole strips avoid padding the final TIFF.
        rows = math.gcd(image.shape[0], 64)
        options = [cv.IMWRITE_TIFF_COMPRESSION, 1, cv.IMWRITE_TIFF_ROWSPERSTRIP, rows,
                   cv.IMWRITE_TIFF_RESUNIT, 2,
                   cv.IMWRITE_TIFF_XDPI, dpi, cv.IMWRITE_TIFF_YDPI, dpi]
        if not cv.imwrite(str(levels), image, options):
            raise OSError("Could not save the leveled image for color conversion.")
        convert(levels, output, LINEAR_SRGB, SRGB, bits)


if __name__ == "__main__":
    try:
        render(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]),
               float(sys.argv[5]) if len(sys.argv) > 5 else 0.0,
               "--manual" not in sys.argv[6:], "--optical" in sys.argv[6:])
    except (OSError, ValueError, subprocess.CalledProcessError, cv.error) as error:
        sys.exit(f"Auto tone: {error}")
