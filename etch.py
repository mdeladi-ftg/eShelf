"""Turn a cover into something a screen can draw bit by bit."""
import time

import numpy as np
from PIL import Image, ImageFilter, ImageOps

# To add a style, name it here, then either draw it in draw() or add it to REVEALS.
STYLES = {"line": "One line", "sketch": "Sketch", "dots": "Dots", "curtain": "Top and bottom", "tiles": "Tiles",
          "spiral": "Spiral", "picture": "Just the picture", "random": "Random"}


def scatter(image, count, in_white=0.002):
    """Points packed tighter where the image is darker, by dithering. A few go in white areas, for a line to cross."""
    weight = (1 - np.asarray(image, float) / 255) ** 2.2 + in_white
    scale = count / weight.sum()
    for _ in range(20):  # nothing can be darker than all points used
        scale *= count / np.minimum(weight * scale, 0.9).sum()
    ink = Image.fromarray((255 - 255 * np.minimum(weight * scale, 0.9)).astype(np.uint8))
    ys, xs = np.nonzero(~np.asarray(ink.convert("1")))
    wobble = np.random.default_rng(1).uniform(-0.45, 0.45, (len(xs), 2))  # hides the grid
    return np.column_stack((xs, ys)) + 0.5 + wobble


def neighbors(points, k=9):
    """The k nearest points to each point, closest first."""
    cells = {}
    for i, (x, y) in enumerate((points // 8).astype(int).tolist()):
        cells.setdefault((x, y), []).append(i)
    found = []
    for i, (x, y) in enumerate((points // 8).astype(int).tolist()):
        reach, close = 1, []
        while len(close) <= k:
            close = [p for cx in range(x - reach, x + reach + 1) for cy in range(y - reach, y + reach + 1)
                     for p in cells.get((cx, cy), ())]
            reach += 1
        close = np.array(close)
        far = ((points[close] - points[i]) ** 2).sum(1)
        found.append([p for p in close[np.argsort(far)[:k + 1]].tolist() if p != i][:k])
    return found


def one_line(points, seconds):
    """Visit every point once with a short path: nearest neighbor, then uncross (2-opt)."""
    n = len(points)
    near = neighbors(points)
    left = np.ones(n, bool)
    here = int(points.sum(1).argmin())
    order = [here]
    left[here] = False
    for _ in range(n - 1):
        here = next((p for p in near[here] if left[p]), None)
        if here is None:
            rest = np.flatnonzero(left)
            here = int(rest[((points[rest] - points[order[-1]]) ** 2).sum(1).argmin()])
        left[here] = False
        order.append(here)
    at = [0] * n
    for i, p in enumerate(order):
        at[p] = i
    spots = [complex(x, y) for x, y in points]
    stop, idle = time.time() + seconds, 0
    while idle < 2 and time.time() < stop:
        order.reverse()  # looks at the other side of each point, which catches the last long strays
        for i, p in enumerate(order):
            at[p] = i
        idle += 1
        for a in range(n):
            i = at[a]
            if i + 1 >= n:
                continue
            b = order[i + 1]
            now = abs(spots[a] - spots[b])
            for c in near[a]:
                reach = abs(spots[a] - spots[c])
                if reach >= now:
                    break
                j = at[c]
                if j + 1 >= n:
                    continue
                d = order[j + 1]
                if reach + abs(spots[b] - spots[d]) < now + abs(spots[c] - spots[d]) - 1e-9:
                    lo, hi = min(i, j) + 1, max(i, j) + 1
                    order[lo:hi] = order[lo:hi][::-1]
                    for k in range(lo, hi):
                        at[order[k]] = k
                    idle = 0
                    break
    line = points[order]
    for _ in range(300):  # the search above only looks nearby, so fix the longest strays against the whole line
        steps = np.hypot(*np.diff(line, axis=0).T)
        fixed = False
        for i in np.argsort(-steps)[:20]:
            gain = steps[i] + steps - np.hypot(*(line[:-1] - line[i]).T) - np.hypot(*(line[1:] - line[i + 1]).T)
            j = int(gain.argmax())
            if gain[j] > 0.01:
                lo, hi = min(i, j) + 1, max(i, j) + 1
                line[lo:hi] = line[lo:hi][::-1].copy()
                fixed = True
                break
        if not fixed:
            break
    return line


def lift_pen(points, after):
    """Put a gap, as NaN, after each point where `after` is true."""
    return np.insert(points, np.flatnonzero(after) + 1, np.nan, axis=0)


# Reveals: these uncover the cover without drawing anything first. Each returns points for a cover of that size, with
# gaps, and every pixel shows up along with its nearest point. The order is backwards: the last point shows first.

def curtain(width, height):
    rows = sorted(range(height), key=lambda y: abs(2 * y - height + 1))
    return np.array([p for y in rows for p in ((0, y), (width - 1, y), (np.nan, np.nan))])


def tiles(width, height):
    size = max(width, height) // 16
    corners = [(x, y) for y in range(0, height, size) for x in range(0, width, size)]
    return np.array([p for x, y in np.random.default_rng().permutation(corners) for row in range(y, min(y + size, height))
                     for p in ((x, row), (min(x + size, width) - 1, row), (np.nan, np.nan))])


def spiral(width, height):
    apart = max(width, height) / 100
    turns = np.sqrt(np.arange(0, (np.hypot(width, height) / 2 / apart) ** 2, 0.02))[::-1]
    path = np.column_stack((np.cos(2 * np.pi * turns), np.sin(2 * np.pi * turns))) * (turns * apart)[:, None] + (width / 2, height / 2)
    path = path[((path >= 0) & (path < (width, height))).all(1)]
    return lift_pen(path, np.append(np.hypot(*np.diff(path, axis=0).T) > 2 * apart, True))


REVEALS = {"curtain": curtain, "tiles": tiles, "spiral": spiral}


def draw(cover, style, points=45000, seconds=300):
    """What to draw for a gray cover, in order, as an array of x, y points in the cover's own size.

    Each point is joined to the next, except across a gap (NaN)."""
    if style == "sketch":  # pencil strokes along the edges of things
        down, across = np.gradient(np.asarray(cover.filter(ImageFilter.GaussianBlur(1.2)), float))
        edges = np.hypot(down, across)
        edges = np.clip(edges / max(np.percentile(edges, 97), 1), 0, 1)
        path = one_line(scatter(Image.fromarray((255 - 255 * edges).astype(np.uint8)), points // 2, 0.0002), seconds)  # not 0, for covers without any edges
        steps = np.hypot(*np.diff(path, axis=0).T)
        return lift_pen(path, np.append(steps > 7, True))
    cover = Image.blend(cover, ImageOps.equalize(cover), 0.6)  # stronger contrast, so faces and titles show
    path = scatter(cover, points)
    if style == "dots":
        path = np.random.default_rng(1).permutation(path)
        return lift_pen(path, np.ones(len(path), bool))
    return one_line(path, seconds)
