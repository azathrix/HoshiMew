"""Prepare an opaque colour key for providers that paint transparency into RGB."""

import numpy as np
from PIL import Image, ImageFilter


class ImageQualityError(ValueError):
    """A completed generation cannot safely be mapped back onto the atlas."""


def key_colour(image):
    if image.getchannel('A').getextrema()[0] == 255:
        return None
    sample = np.asarray(image.resize((96, 96), Image.Resampling.NEAREST)).astype(np.int16)
    r, g, b, a = sample.transpose(2, 0, 1)
    green = g - np.maximum(r, b)
    magenta = np.minimum(r, b) - g
    return (
        (0, 255, 0) if ((green > 30) & (a > 32)).sum() < ((magenta > 30) & (a > 32)).sum() else (255, 0, 255)
    )


def reference(image, key):
    plate = Image.new('RGB', image.size, key)
    plate.paste(image, mask=image.getchannel('A'))
    return plate


def validate_layout(original, plate, result):
    alpha = original.getchannel('A')
    bounds = alpha.getbbox()
    if not bounds:
        raise ImageQualityError('原图没有可见像素')
    left, top, right, bottom = bounds
    bounds = (
        max(0, left - 12),
        max(0, top - 12),
        min(original.width, right + 12),
        min(original.height, bottom + 12),
    )
    # Test the occupied rectangle too: a tiny shifted button on a large empty
    # canvas would otherwise pass a whole-image average.
    a, b = plate.crop(bounds), result.crop(bounds)
    grid = tuple(max(1, min(32, n // 16)) for n in a.size)
    ref = np.asarray(a.resize(grid, Image.Resampling.BOX), dtype=np.int16)
    out = np.asarray(b.resize(grid, Image.Resampling.BOX), dtype=np.int16)
    delta = np.max(np.abs(ref - out), axis=2)
    # Two neighbouring cells can be the old and new strokes of a single word.
    if delta.mean() > 38 or np.count_nonzero(delta > 65) > max(2, 0.09 * delta.size):
        raise ImageQualityError('模型改变了图集布局或大面积重绘背景，未采用此译图')

    # Ignore the immediate vicinity of glyphs, which legitimately change shape.
    for clear, tolerance, limit in (
        (np.asarray(alpha.filter(ImageFilter.MaxFilter(9))) == 0, 48, 0.08),
        (np.asarray(alpha) == 0, 64, 0.45),
    ):
        if clear.sum() >= 16:
            pixels = np.asarray(result)[clear].astype(np.int16)
            expected = np.asarray(plate)[clear][0].astype(np.int16)
            if (np.abs(pixels - expected).max(axis=1) > tolerance).mean() > limit:
                raise ImageQualityError('模型改写了色键背景或将内容移出原位，未采用此译图')


def excess(rgb, key):
    r, g, b = rgb.transpose(2, 0, 1)
    return np.minimum(r, b) - g if key[0] else g - np.maximum(r, b)


def restore(original, generated, key):
    if generated.width * generated.height > 40_000_000:
        raise ImageQualityError('返回图像像素过多')
    if generated.width * original.height != generated.height * original.width:
        raise ImageQualityError('译图比例与原图不符')
    rgba = generated.convert('RGBA')
    if rgba.size != original.size:
        rgba = rgba.resize(original.size, Image.Resampling.LANCZOS)
    result = reference(rgba, key)
    overview = original.copy()
    overview.thumbnail((1024, 1024), Image.Resampling.BOX)
    validate_layout(overview, reference(overview, key), result.resize(overview.size, Image.Resampling.BOX))
    output = Image.new('RGBA', original.size)
    # Use a halo for the neighbourhood filters, keeping large atlases in the same
    # coordinate system without allocating full-canvas floating-point buffers.
    for y in range(0, original.height, 768):
        for x in range(0, original.width, 768):
            right, bottom = min(x + 768, original.width), min(y + 768, original.height)
            left, top = max(0, x - 18), max(0, y - 18)
            box = left, top, min(original.width, right + 18), min(original.height, bottom + 18)
            inner = x - left, y - top, right - left, bottom - top
            tile = restore_tile(original.crop(box), result.crop(box), key, inner)
            output.paste(tile.crop(inner), (x, y))
    return output


def restore_tile(original, result, key, inner):
    plate = reference(original, key)
    alpha = original.getchannel('A')
    silhouette = alpha.point(lambda v: 255 if v > 0 else 0)
    # Retain the exact outlines and gutters of solid sprites. Detached lettering
    # may change coverage in the neighbourhood of the original strokes.
    # A thick Hangul stroke can have a 7px solid interior too. Only protect the
    # rim around larger solid cores so the former glyph can be erased entirely.
    dense = silhouette.filter(ImageFilter.MinFilter(15)).filter(ImageFilter.MaxFilter(21))
    interior = silhouette.filter(ImageFilter.MinFilter(5))
    editable = (np.asarray(dense) == 0) | (np.asarray(interior) != 0)
    near = np.asarray(silhouette.filter(ImageFilter.MaxFilter(25))) != 0
    editable &= near
    # A single moved label can be tiny relative to the empty area of an atlas.
    # Reject coherent ink we'd otherwise cut off while preserving that area.
    signal = np.max(np.abs(np.asarray(result, dtype=np.int16) - np.array(key, dtype=np.int16)), axis=2)
    stray = Image.fromarray(((~near & (signal > 68)) * 255).astype(np.uint8))
    if stray.filter(ImageFilter.BoxBlur(3)).crop(inner).getextrema()[1] > 76:
        raise ImageQualityError('模型把文字或图标移出了原图单元，已拦截以免切掉笔画。可划分更小的文字区域')
    opaque = np.asarray(alpha.filter(ImageFilter.MinFilter(5))) == 255
    out = np.array(original)
    colour = np.array(key, dtype=np.float32)
    # Keep isolated texture noise and slight provider colour drift off the atlas.
    # A cluster of changed strokes opens a small area around the whole edit.
    difference = Image.new('L', original.size)
    for y in range(0, original.height, 128):
        rect = (0, y, original.width, min(y + 128, original.height))
        diff = np.abs(np.asarray(result.crop(rect), dtype=np.int16) - np.asarray(plate.crop(rect)))
        threshold = np.maximum(14, np.asarray(alpha.crop(rect)) * (34 / 255))
        difference.paste(Image.fromarray((diff.max(axis=2) > threshold).astype('uint8') * 255), rect)
    clusters = difference.filter(ImageFilter.BoxBlur(3)).point(lambda v: 255 if v > 78 else 0)
    editable &= np.asarray(clusters.filter(ImageFilter.MaxFilter(9))) != 0
    for y in range(0, original.height, 128):
        region = (0, y, original.width, min(y + 128, original.height))
        dest = out[y : region[3]]
        old = dest[:, :, :3].astype(np.float32)
        src_alpha = dest[:, :, 3].astype(np.float32) / 255
        candidate = np.asarray(result.crop(region), dtype=np.float32)
        baseline = np.asarray(plate.crop(region), dtype=np.float32)
        delta = np.max(np.abs(baseline - candidate), axis=2)
        # Estimate coverage from the key-channel excess. Use the original pixel
        # as the colour prior and neutral ink where the original was transparent.
        prior = np.where(src_alpha > 0.08, excess(old, key), 0)
        coverage = np.clip(
            src_alpha + (excess(baseline, key) - excess(candidate, key)) / np.maximum(255 - prior, 32), 0, 1
        )
        minimum = np.max(np.abs(candidate - colour), axis=2) / 255
        coverage = np.maximum(coverage, minimum)
        coverage[opaque[y : region[3]] & (excess(candidate, key) < 15)] = 1
        neutral_ink = np.ptp(candidate, axis=2) < 8
        coverage[neutral_ink] = 1 - np.clip(excess(candidate, key)[neutral_ink], 0, 255) / 255
        coverage[np.max(np.abs(candidate - colour), axis=2) < 12] = 0
        rgb = colour + (candidate - colour) / np.maximum(coverage[:, :, None], 1 / 255)
        changed = editable[y : region[3]] & (delta > 18)
        dest[:, :, 3][changed] = np.rint(255 * coverage[changed]).astype(np.uint8)
        dest[:, :, :3][changed] = np.rint(rgb[changed]).clip(0, 255).astype(np.uint8)
    return Image.fromarray(out)
