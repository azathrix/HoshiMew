"""Locate repeated labels on LaTale button sheets with variable state counts and weights."""

from collections import defaultdict

import numpy as np
from PIL import Image

from .atlas_labels import Label, components


def runs(vector, gap):
    indices = np.flatnonzero(vector)
    if len(indices):
        for run in np.split(indices, np.flatnonzero(np.diff(indices) > gap + 1) + 1):
            yield int(run[0]), int(run[-1]) + 1


def candidates(rgba, sprite):
    x, y, right, bottom = sprite
    w, h = right - x, bottom - y
    if not (55 <= w <= 480 and 21 <= h <= 102 and w >= h * 1.4):
        return
    # Ignore bevels and icon borders. A connected component may span several buttons.
    margin = max(5, w // 11)
    tile = rgba[y + 4 : bottom - 4, x + margin : right - margin]
    rgb = tile[:, :, :3].astype(np.int16)
    avg = rgb.mean(axis=2)
    # Use a narrower strip for detection to keep adjacent icons and highlights
    # out of the row estimate, then expand into the margins for the ink mask.
    inset = max(0, w // 8 - margin)
    stop = avg.shape[1] - inset
    row = np.median(avg[:, inset:stop], axis=1, keepdims=True)
    # Seed on contrast, then include antialiased strokes on dense rows.
    for sign in [1, -1]:
        strong = (sign * (avg - row) > 42) & (tile[:, :, 3] == 255)
        strong[:, :inset] = False
        strong[:, stop:] = False
        for first, last in runs(strong.sum(axis=1) >= 2, 1):
            if not 8 <= last - first <= 17:
                continue
            first = max(0, first - 1)
            last = min(len(tile), last + 1)
            for l, r in runs(strong[first:last].any(axis=0), 5):
                if r - l < 16:
                    continue
                part = strong[first:last, l:r]
                colours = rgb[first:last, l:r][part]
                colour = np.median(colours, axis=0)
                # A bold horizontal stroke can fill most of a row. It then becomes
                # the row median and protrudes beyond the initial contrast runs.
                l = max(0, l - 5)
                r = min(r + 5, tile.shape[1])
                mask = (
                    (sign * (avg[first:last, l:r] - np.median(avg)) > 30)
                    & (tile[first:last, l:r, 3] == 255)
                    & (np.abs(rgb[first:last, l:r] - colour).max(axis=2) < 49)
                )
                if mask.sum() < 45:
                    continue
                ys, xs = np.nonzero(mask)
                t, b = int(ys.min()), int(ys.max()) + 1
                a, c = int(xs.min()), int(xs.max()) + 1
                mask = mask[t:b, a:c]
                if not (
                    8 <= b - t <= 15
                    and 1.5 <= mask.shape[1] / mask.shape[0] <= 12
                    and 0.12 <= mask.mean() <= 0.61
                ):
                    continue
                x0, y0 = x + margin + l + a, y + 4 + first + t
                yield Label((x0, y0, x0 + c - a, y0 + b - t), sprite, tuple(map(int, colour)) + (255,), mask)


def similarity(a, b):
    w, h = 32, 12

    def stamp(item):
        return np.asarray(Image.fromarray(item.mask).convert('L').resize((w, h), Image.Resampling.BOX)) > 96

    x = stamp(a)
    y = np.pad(stamp(b), ((1, 1), (2, 2)))
    return max(
        2 * (x & y[j : j + h, i : i + w]).sum() / (x.sum() + y.sum()) for j in range(3) for i in range(5)
    )


def mixed(image):
    if image.width * image.height > 4194304 or image.width < 55 or image.height < 21:
        return []
    rgba = np.asarray(image.convert('RGBA'))
    buckets = defaultdict(list)
    for sprite in components(rgba[:, :, 3] > 0):
        for label in candidates(rgba, sprite):
            buckets[label.mask.shape, label.mask.tobytes()].append(label)
    if len(buckets) > 160 or any(len(group) > 16 for group in buckets.values()):
        return []
    groups = [g for g in buckets.values() if len(g) >= 2]
    # Variants share an x centre and follow the vertical rhythm of two identical states.
    for group in sorted(buckets.values(), key=len):
        if len(group) > 2:
            continue
        for label in group.copy():
            x, y, r, b = label.box
            matches = []
            for target in groups:
                if target is group or len(target) < 2:
                    continue
                for a in target:
                    ax, ay, ar, ab = a.box
                    if abs((ax + ar) - (x + r)) > 6 or abs((ar - ax) - (r - x)) > 8 or ab - ay != b - y:
                        continue
                    distance = abs(y - ay)
                    if not 18 <= distance <= 86:
                        continue
                    if any(
                        abs(ay - z.box[1] + ay - y) <= 6
                        and abs(ax - z.box[0]) <= 5
                        and abs(ar - z.box[2]) <= 5
                        for z in target
                    ):
                        if similarity(target[0], label) >= 0.72:
                            matches.append(target)
                        break
            if len(matches) == 1:
                matches[0].append(label)
                group[:] = [item for item in group if item is not label]
    # Ambiguous or incomplete layouts use the original full-image recognizer.
    groups = [g for g in buckets.values() if g]
    if len(groups) < 2 or any(not 3 <= len(g) <= 16 for g in groups):
        return []
    return [sorted(g, key=lambda item: item.box[1::-1]) for g in groups]
