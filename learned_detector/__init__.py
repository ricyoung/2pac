"""
Learned steganalysis for RAT Finder.

RAT Finder's statistical tests measure LSB *replacement*: they look for the
pairs of values (2k, 2k+1) that replacement swaps. Data hidden by adding or
subtracting 1 (LSB matching, adaptive embedding) leaves no such trace. What
it does leave is a faint extra noise in the relationships between
neighbouring pixels, which a classifier trained on many photographs can
learn to recognise.

This module has the two halves of such a detector, in plain numpy:

* **Features.** A compact rich model in the style of Fridrich and Kodovský's
  spatial rich model (SRM, 2012). Several high-pass filters predict each
  pixel from its neighbours; the prediction errors (residuals) are
  quantised, truncated to -2..2, and counted as runs of four neighbouring
  residuals. Natural images produce characteristic counts; ±1 noise
  shifts them. 9 residual types x 625 run patterns = 5,625 numbers. Colour
  images add, per residual type, the 125 patterns of the red, green and
  blue residuals at one pixel (6,750 numbers in all), because ±1 changes
  made to each channel separately break the channels' shared noise.

* **Classifier.** An ensemble of Fisher linear discriminants on random
  feature subsets (Kodovský, Fridrich and Holub, "Ensemble Classifiers for
  Steganalysis of Digital Media", 2012). The score is how far, on average,
  the members' projections fall past their own thresholds; above 0 leans
  towards hidden data, and calibrated limits turn it into a verdict.

Two sets of weights ship: ``model_grey.npz`` for greyscale images, trained
on the BOSSbase 1.01 photo set, and ``model_colour.npz`` for colour images,
trained on photographs from Pexels (free to use and modify under the Pexels
licence), both with data hidden by 2PAC itself.
``benchmarks/train_learned_detector.py`` rebuilds them and
``benchmarks/README.md`` reports how well they work. A model trained on one
kind of photo misjudges another (the greyscale model flags nearly half of
clean colour photos), and like every learned detector these are least
reliable on screenshots, drawings and heavily edited images.

The colour model was learned from photos that had all been JPEGs, and it
flags most colour photos that never were. ``was_jpeg`` looks for the 8x8
grid of rounded-away frequencies a JPEG save leaves behind, so RAT Finder
can skip such photos instead of raising a false alarm.
"""
import os
from typing import Optional

import numpy as np

T = 2                          # residuals are truncated to -T..T
BINS = (2 * T + 1) ** 4        # patterns of four neighbouring residuals
MAX_VALUES = 4_000_000         # larger images are analysed on a centre crop
_HERE = os.path.dirname(os.path.abspath(__file__))
MODEL_PATHS = {'grey': os.path.join(_HERE, 'model_grey.npz'),
               'colour': os.path.join(_HERE, 'model_colour.npz')}

# Residual types: (name, quantisation step). The order defines the feature
# layout, so it is part of the model format.
SUBMODELS = (
    ('1st', 1.0),
    ('2nd', 2.0),
    ('3rd', 3.0),
    ('1st-min', 1.0),
    ('1st-max', 1.0),
    ('2nd-min', 2.0),
    ('2nd-max', 2.0),
    ('square3', 4.0),
    ('square5', 12.0),
)
DIMENSION = len(SUBMODELS) * BINS             # greyscale images
CROSS_BINS = (2 * T + 1) ** 3                  # red, green and blue residual at one pixel
COLOUR_DIMENSION = DIMENSION + len(SUBMODELS) * CROSS_BINS

_KB = np.array([[-1, 2, -1], [2, -4, 2], [-1, 2, -1]], dtype=np.float32)
_KV = np.array([[-1, 2, -2, 2, -1],
                [2, -6, 8, -6, 2],
                [-2, 8, -12, 8, -2],
                [2, -6, 8, -6, 2],
                [-1, 2, -2, 2, -1]], dtype=np.float32)


def _quantise(residual: np.ndarray, q: float) -> np.ndarray:
    return (np.clip(np.rint(residual / q), -T, T) + T).astype(np.int16)


def _runs(codes: np.ndarray, axis: int) -> np.ndarray:
    """Counts of the patterns formed by four consecutive codes along ``axis``."""
    if codes.shape[axis] < 4:
        return np.zeros(BINS, dtype=np.int64)
    n = codes.shape[axis] - 3
    take = lambda k: np.take(codes, np.arange(k, k + n), axis=axis)  # noqa: E731
    base = 2 * T + 1
    index = ((take(0) * base + take(1)) * base + take(2)) * base + take(3)
    return np.bincount(index.ravel(), minlength=BINS)


def _directional(x: np.ndarray, kernel_1d) -> tuple:
    """A 1-D residual applied along rows (horizontal) and along columns (vertical)."""
    k = len(kernel_1d)
    h = sum(c * x[:, i:x.shape[1] - k + 1 + i] for i, c in enumerate(kernel_1d) if c)
    v = sum(c * x[i:x.shape[0] - k + 1 + i, :] for i, c in enumerate(kernel_1d) if c)
    return h, v


def _conv2(x: np.ndarray, kernel: np.ndarray) -> np.ndarray:
    k = kernel.shape[0]
    out = np.zeros((x.shape[0] - k + 1, x.shape[1] - k + 1), dtype=np.float32)
    for i in range(k):
        for j in range(k):
            if kernel[i, j]:
                out += kernel[i, j] * x[i:i + out.shape[0], j:j + out.shape[1]]
    return out


def _residual_maps(channel: np.ndarray) -> list:
    """The residuals of one channel, one entry per SUBMODELS row: a list of
    (residual, axis its runs are counted along) pairs."""
    x = channel.astype(np.float32)
    h1, v1 = _directional(x, (-1, 1))
    h2, v2 = _directional(x, (1, -2, 1))
    h3, v3 = _directional(x, (1, -3, 3, -1))

    # Four first-order residuals at each pixel (right, left, down, up).
    c = x[1:-1, 1:-1]
    four = np.stack([x[1:-1, 2:] - c, x[1:-1, :-2] - c, x[2:, 1:-1] - c, x[:-2, 1:-1] - c])
    lo1, hi1 = four.min(axis=0), four.max(axis=0)

    # Horizontal and vertical second-order residuals at each pixel.
    two = np.stack([h2[1:-1, :], v2[:, 1:-1]])
    lo2, hi2 = two.min(axis=0), two.max(axis=0)

    s3, s5 = _conv2(x, _KB), _conv2(x, _KV)
    # Horizontal residuals are counted along rows, vertical ones down columns;
    # the others both ways.
    return [[(h1, 1), (v1, 0)], [(h2, 1), (v2, 0)], [(h3, 1), (v3, 0)],
            [(lo1, 1), (lo1, 0)], [(hi1, 1), (hi1, 0)],
            [(lo2, 1), (lo2, 0)], [(hi2, 1), (hi2, 0)],
            [(s3, 1), (s3, 0)], [(s5, 1), (s5, 0)]]


def channel_counts(channel: np.ndarray, maps: Optional[list] = None) -> np.ndarray:
    """Unnormalised feature counts for one greyscale channel (uint8, 2-D)."""
    maps = maps if maps is not None else _residual_maps(channel)
    return np.concatenate([
        sum(_runs(_quantise(r, q), axis) for r, axis in pairs)
        for pairs, (_, q) in zip(maps, SUBMODELS)])


def colour_counts(maps_rgb: list) -> np.ndarray:
    """Unnormalised cross-channel counts: for each residual type, the patterns
    formed by the red, green and blue residuals at the same pixel.

    In a camera photo the three channels' noise is correlated (each was
    interpolated from the same sensor); ±1 changes made to each channel
    independently weaken that, which these counts measure (after the colour
    rich model of Goljan, Fridrich and Cogranne, 2014).
    """
    base = 2 * T + 1
    counts = []
    for k, (_, q) in enumerate(SUBMODELS):
        total = np.zeros(CROSS_BINS, dtype=np.int64)
        # Each distinct residual map once (some are listed twice, for two axes).
        positions = {id(r): i for i, (r, _) in enumerate(maps_rgb[0][k])}.values()
        for i in positions:
            r, g, b = (_quantise(m[k][i][0], q) for m in maps_rgb)
            total += np.bincount(((r * base + g) * base + b).ravel(), minlength=CROSS_BINS)
        counts.append(total)
    return np.concatenate(counts)


def _centre_crop(pixels: np.ndarray) -> np.ndarray:
    channels = 1 if pixels.ndim == 2 else pixels.shape[2]
    h, w = pixels.shape[:2]
    if h * w * channels <= MAX_VALUES:
        return pixels
    scale = (MAX_VALUES / (h * w * channels)) ** 0.5
    ch, cw = max(16, int(h * scale)), max(16, int(w * scale))
    top, left = (h - ch) // 2, (w - cw) // 2
    return pixels[top:top + ch, left:left + cw]


def features(pixels: np.ndarray) -> np.ndarray:
    """The features of an image (uint8, H x W or H x W x C).

    Greyscale: the 5,625 run counts. Colour: the run counts of the three
    channels added together, followed by 1,125 cross-channel counts (6,750
    in all). An alpha channel is ignored. Each residual type's counts are
    normalised to sum to 1.
    """
    pixels = _centre_crop(np.asarray(pixels))
    colour = pixels.ndim == 3 and pixels.shape[2] >= 3
    if not colour:
        plane = pixels if pixels.ndim == 2 else pixels[:, :, 0]
        return _normalise(channel_counts(plane), BINS)
    maps = [_residual_maps(pixels[:, :, i]) for i in range(3)]
    runs = sum(channel_counts(pixels[:, :, i], maps[i]) for i in range(3))
    return np.concatenate([_normalise(runs, BINS), _normalise(colour_counts(maps), CROSS_BINS)])


def _normalise(counts: np.ndarray, bins: int) -> np.ndarray:
    blocks = counts.astype(np.float64).reshape(-1, bins)
    sums = blocks.sum(axis=1, keepdims=True)
    return (blocks / np.maximum(sums, 1)).reshape(-1).astype(np.float32)


# ----------------------------------------------------------------------
# Ensemble of Fisher linear discriminants
# ----------------------------------------------------------------------

class Ensemble:
    """Random-subspace ensemble of Fisher linear discriminants.

    ``subsets`` (L x d_sub) are feature indices, ``weights`` (L x d_sub) and
    ``thresholds`` (L) the members, ``spread`` (L) the spread of each
    member's projections, ``centre``/``scale`` the standardisation learned on
    the training features. ``info`` holds the training details and the
    calibrated score limits (``limits``: sensitivity -> score).
    """

    def __init__(self, subsets, weights, thresholds, spread, centre, scale, info=None):
        self.subsets = np.asarray(subsets, dtype=np.int32)
        self.weights = np.asarray(weights, dtype=np.float32)
        self.thresholds = np.asarray(thresholds, dtype=np.float32)
        self.spread = np.asarray(spread, dtype=np.float32)
        self.centre = np.asarray(centre, dtype=np.float32)
        self.scale = np.asarray(scale, dtype=np.float32)
        self.info = dict(info or {})

    @classmethod
    def train(cls, cover: np.ndarray, stego: np.ndarray, members: int = 51,
              subspace: int = 800, seed: int = 0, ridge: float = 1e-4):
        """Train on paired feature matrices (row i of each comes from the same photo)."""
        rng = np.random.default_rng(seed)
        both = np.vstack([cover, stego]).astype(np.float64)
        centre = both.mean(axis=0)
        scale = both.std(axis=0)
        scale[scale < 1e-12] = 1.0
        c = (cover - centre) / scale
        s = (stego - centre) / scale
        n, d = c.shape
        subsets, weights, thresholds, spread = [], [], [], []
        for _ in range(members):
            sub = np.sort(rng.choice(d, size=min(subspace, d), replace=False))
            pick = rng.integers(0, n, n)                       # bootstrap, pairs kept together
            c_l, s_l = c[pick][:, sub], s[pick][:, sub]
            mu_c, mu_s = c_l.mean(axis=0), s_l.mean(axis=0)
            scatter = np.cov(c_l, rowvar=False) + np.cov(s_l, rowvar=False)
            scatter += ridge * np.trace(scatter) / len(sub) * np.eye(len(sub))
            w = np.linalg.solve(scatter, mu_s - mu_c)
            # Threshold that best separates this member's own training sample.
            proj = np.concatenate([c_l @ w, s_l @ w])
            labels = np.concatenate([np.zeros(n), np.ones(n)])
            order = np.argsort(proj)
            # Errors if everything at or below position k is called cover.
            stego_below = np.cumsum(labels[order])
            cover_above = (n - np.cumsum(1 - labels[order]))
            k = int(np.argmin(stego_below + cover_above))
            nxt = proj[order[k + 1]] if k + 1 < len(order) else proj[order[k]] + 1
            subsets.append(sub)
            weights.append(w)
            thresholds.append((proj[order[k]] + nxt) / 2)
            spread.append(max(float(proj.std()), 1e-12))
        return cls(subsets, weights, thresholds, spread, centre, scale,
                   {'members': members, 'subspace': subspace, 'seed': seed, 'ridge': ridge})

    def _projections(self, feats: np.ndarray) -> np.ndarray:
        x = (np.atleast_2d(feats) - self.centre) / self.scale
        return np.einsum('nld,ld->nl', x[:, self.subsets], self.weights)

    def votes(self, feats: np.ndarray) -> np.ndarray:
        """Share of members voting "hidden data", per row of ``feats`` (N x 5625 or 5625)."""
        return (self._projections(feats) > self.thresholds).mean(axis=1)

    def scores(self, feats: np.ndarray) -> np.ndarray:
        """Continuous score per row: the members' mean distance past their own
        threshold, in units of their spread. Above 0 leans "hidden data"."""
        return ((self._projections(feats) - self.thresholds) / self.spread).mean(axis=1)

    def save(self, path: str) -> None:
        np.savez_compressed(path, subsets=self.subsets.astype(np.int16), weights=self.weights,
                            thresholds=self.thresholds, spread=self.spread, centre=self.centre,
                            scale=self.scale, info=np.array(repr(self.info)))

    @classmethod
    def load(cls, path: str) -> 'Ensemble':
        import ast
        with np.load(path, allow_pickle=False) as z:
            info = ast.literal_eval(str(z['info'])) if 'info' in z.files else {}
            return cls(z['subsets'], z['weights'], z['thresholds'], z['spread'],
                       z['centre'], z['scale'], info)


_MODELS: dict = {}


def kind_of(pixels: np.ndarray) -> str:
    """'grey' or 'colour': which model judges these pixels."""
    pixels = np.asarray(pixels)
    return 'colour' if pixels.ndim == 3 and pixels.shape[2] >= 3 else 'grey'


def model(kind: str = 'grey') -> Optional[Ensemble]:
    """The shipped model for 'grey' or 'colour' images, or None if its weights are missing."""
    if kind not in _MODELS:
        path = MODEL_PATHS[kind]
        _MODELS[kind] = Ensemble.load(path) if os.path.exists(path) else None
    return _MODELS[kind]


def score(pixels: np.ndarray) -> Optional[float]:
    """The score of the model for this kind of image (see ``Ensemble.scores``), or None."""
    m = model(kind_of(pixels))
    if m is None:
        return None
    return float(m.scores(features(pixels))[0])


def limit(sensitivity: str = 'medium', kind: str = 'grey') -> Optional[float]:
    """Score above which an image is flagged at this sensitivity.

    Each limit was set on photos held back from training so that a stated
    share of clean photos is flagged: see ``model(kind).info['limits']``.
    """
    m = model(kind)
    if m is None:
        return None
    limits = m.info.get('limits', {})
    return limits.get(sensitivity, limits.get('medium'))


# --- Has the photo been through a JPEG? ----------------------------------
#
# The colour model is reliable only on photos that were a JPEG at some point
# (benchmarks/README.md): on photos that never were, such as film scans, it
# flags most clean ones. A JPEG stores each 8 x 8 block of pixels as
# frequencies rounded to a step, and the fine-detail frequencies mostly to
# zero. Decoded back to pixels, the image still shows this: computed on the
# same 8 x 8 grid, many fine-detail values sit near zero; on any other grid
# position, few do. The score is how far the best of the 64 grid positions
# stands above the typical one.

def _dct_matrix() -> np.ndarray:
    k = np.arange(8)
    m = np.cos(np.pi * (2 * k[None, :] + 1) * k[:, None] / 16) * np.sqrt(2 / 8)
    m[0] /= np.sqrt(2)
    return m


_DCT8 = _dct_matrix()
_FINE = np.add.outer(np.arange(8), np.arange(8)) >= 5      # frequencies u + v >= 5
JPEG_GRID_SIDE = 512            # measured on the centre of the image
# Photos that never were a JPEG scored at most 0.009 (Kodak, DIV2K and
# BOSSbase); photos saved as a JPEG at quality 75 to 98, with or without data
# hidden afterwards, at least 0.027 (benchmarks/README.md).
JPEG_HISTORY_LIMIT = 0.02


def jpeg_grid_score(pixels: np.ndarray) -> float:
    """How strongly the image shows an 8 x 8 JPEG grid: about 0 for a photo
    that never was a JPEG, 0.03 to 0.6 for one that was."""
    y = np.asarray(pixels, dtype=np.float64)
    if y.ndim == 3:
        y = y[..., 0] * 0.299 + y[..., 1] * 0.587 + y[..., 2] * 0.114
    h, w = y.shape
    ch, cw = min(h, JPEG_GRID_SIDE + 8), min(w, JPEG_GRID_SIDE + 8)
    if ch < 32 or cw < 32:
        return 0.0
    y = y[(h - ch) // 2:(h - ch) // 2 + ch, (w - cw) // 2:(w - cw) // 2 + cw] - 128.0
    shares = np.empty(64)
    for n in range(64):
        oy, ox = divmod(n, 8)
        part = y[oy:, ox:]
        hb, wb = part.shape[0] // 8, part.shape[1] // 8
        blocks = part[:hb * 8, :wb * 8].reshape(hb, 8, wb, 8).transpose(0, 2, 1, 3)
        coeffs = np.einsum('ij,abjk,lk->abil', _DCT8, blocks, _DCT8)
        shares[n] = (np.abs(coeffs[..., _FINE]) < 0.5).mean()
    best = int(np.argmax(shares))
    return float(shares[best] - np.median(np.delete(shares, best)))


def was_jpeg(pixels: np.ndarray) -> bool:
    """True when the image shows the grid a JPEG leaves (``jpeg_grid_score``)."""
    return jpeg_grid_score(pixels) >= JPEG_HISTORY_LIMIT
