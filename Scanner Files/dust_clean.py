"""Repair localized defects in a visible FS-V4 scan using its infrared exposure."""
import sys

import cv2 as cv
import numpy as np


def local_loss(channel, kernel):
    smooth = cv.GaussianBlur(channel, (3, 3), 0.65)
    background = cv.morphologyEx(smooth, cv.MORPH_CLOSE, kernel)
    drop = cv.subtract(background, smooth)
    relative = np.rint(drop.astype(np.float32) * 255 / np.maximum(background, 1))
    return drop, relative.astype(np.uint8)


def dust_mask(infrared, visible, dpi):
    # Estimate intact film either side of scratches at a consistent physical scale.
    radius = max(3, round(dpi / 320))
    kernel = cv.getStructuringElement(cv.MORPH_ELLIPSE, (2 * radius + 1, 2 * radius + 1))
    ir_drop, ir_loss = local_loss(infrared, kernel)
    lit = ir_drop > 1024
    if not np.any(lit):
        return np.zeros(infrared.shape, np.uint8)

    luminance = cv.cvtColor(visible, cv.COLOR_BGR2GRAY)
    rgb_drop, rgb_loss = local_loss(luminance, kernel)
    otsu = cv.THRESH_BINARY | cv.THRESH_OTSU
    ir_cut, _ = cv.threshold(ir_loss[lit], 0, 255, otsu)
    rgb_cut, _ = cv.threshold(rgb_loss[::3, ::3].copy(), 0, 255, otsu)
    # Seed with a strong loss in both exposures. Only extend a seed along pixels
    # supported by both images, so fine photographic edges survive the repair.
    seeds = (lit & (ir_loss >= max(17, ir_cut)) & (rgb_drop > 160)
             & (rgb_loss >= max(13, rgb_cut / 2)) & (cv.add(luminance, rgb_drop) > 512))
    support = (ir_loss > max(12, ir_cut / 2)) & (rgb_loss > max(8, rgb_cut / 4)) & (rgb_drop > 96)
    cross = cv.getStructuringElement(cv.MORPH_ELLIPSE, (3, 3))
    mask = cv.dilate(seeds.astype(np.uint8), cross) & support.astype(np.uint8)
    if cv.countNonZero(mask) > mask.size / 2:
        raise ValueError("Infrared defects cover most of the picture. The two captures were kept for review.")
    return mask


def clean(rgb_path, ir_path, output, dpi, valid=None):
    rgb = cv.imread(str(rgb_path), cv.IMREAD_UNCHANGED)
    ir = cv.imread(str(ir_path), cv.IMREAD_UNCHANGED)
    if ir is not None and ir.ndim == 3 and ir.shape[2] == 3:
        ir = ir[:, :, 2]  # The scanner carries physical IR in red. OpenCV reads BGR.
    if (rgb is None or ir is None or rgb.ndim != 3 or rgb.shape[2] != 3 or
            ir.shape != rgb.shape[:2] or rgb.dtype != np.uint16 or ir.dtype != np.uint16):
        raise ValueError("Infrared cleaning needs matching 16-bit visible RGB and infrared captures.")
    mask = dust_mask(ir, rgb, dpi)
    if valid is not None:
        mask[~valid] = 0
    marked = cv.countNonZero(mask)
    if marked:
        radius = max(2, round(dpi / 900))
        for channel in range(3):
            rgb[:, :, channel] = cv.inpaint(rgb[:, :, channel], mask, radius, cv.INPAINT_TELEA)
    options = [cv.IMWRITE_TIFF_COMPRESSION, 1, cv.IMWRITE_TIFF_RESUNIT, 2,
               cv.IMWRITE_TIFF_XDPI, dpi, cv.IMWRITE_TIFF_YDPI, dpi]
    if not cv.imwrite(str(output), rgb, options):
        raise OSError("Could not write the cleaned RGB TIFF.")
    print(f"Infrared cleaning marked {marked:,} of {mask.size:,} RGB pixels for repair.", flush=True)


if __name__ == "__main__":
    try:
        clean(*sys.argv[1:4], int(sys.argv[4]))
    except (OSError, ValueError, cv.error) as error:
        sys.exit(f"Infrared cleaning: {error}")
