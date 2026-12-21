#!/usr/bin/env python3
"""
RAT Finder - Beta steganography detection tool for 2PAC

This tool is designed to detect potential steganography in images.
It's part of the 2PAC toolkit but focused on security aspects.

Author: Richard Young
License: 2PAC OpenRAIL-S (see LICENSE)
"""

import os
import sys
import argparse
import concurrent.futures
import logging
import io
import numpy as np
from pathlib import Path
from PIL import Image
from scipy import stats
from scipy.ndimage import convolve
import colorama
from tqdm import tqdm
from twopac_utils import setup_logging

# Initialize colorama
colorama.init()

# Version
VERSION = "0.4.0"

def print_banner():
    """Print RAT Finder themed ASCII art banner"""
    banner = r"""
    ██████╗  █████╗ ████████╗   ███████╗██╗███╗   ██╗██████╗ ███████╗██████╗ 
    ██╔══██╗██╔══██╗╚══██╔══╝   ██╔════╝██║████╗  ██║██╔══██╗██╔════╝██╔══██╗
    ██████╔╝███████║   ██║█████╗█████╗  ██║██╔██╗ ██║██║  ██║█████╗  ██████╔╝
    ██╔══██╗██╔══██║   ██║╚════╝██╔══╝  ██║██║╚██╗██║██║  ██║██╔══╝  ██╔══██╗
    ██║  ██║██║  ██║   ██║      ██║     ██║██║ ╚████║██████╔╝███████╗██║  ██║
    ╚═╝  ╚═╝╚═╝  ╚═╝   ╚═╝      ╚═╝     ╚═╝╚═╝  ╚═══╝╚═════╝ ╚══════╝╚═╝  ╚═╝
    ╔═══════════════════════════════════════════════════════════════════════╗
    ║ Steganography Detection Tool (v0.3.0) - Part of the 2PAC toolkit       ║
    ║ "What the eyes see and the ears hear, the mind believes"               ║
    ╚═══════════════════════════════════════════════════════════════════════╝
    """
    
    if 'colorama' in sys.modules:
        banner_lines = banner.strip().split('\n')
        colored_banner = []
        
        # Color the RAT part in red, the FINDER part in blue
        for i, line in enumerate(banner_lines):
            if i < 6:  # The logo lines
                # Add the RAT part in red
                part1 = line[:24]
                # Add the FINDER part in blue
                part2 = line[24:]
                colored_line = f"{colorama.Fore.RED}{part1}{colorama.Fore.BLUE}{part2}{colorama.Style.RESET_ALL}"
                colored_banner.append(colored_line)
            elif i >= 6 and i <= 9:  # The box with text
                colored_banner.append(f"{colorama.Fore.YELLOW}{line}{colorama.Style.RESET_ALL}")
            else:
                colored_banner.append(f"{colorama.Fore.WHITE}{line}{colorama.Style.RESET_ALL}")
        
        print('\n'.join(colored_banner))
    else:
        print(banner)
    print()

#------------------------------------------------------------------------------
# STEGANOGRAPHY DETECTION TECHNIQUES
#------------------------------------------------------------------------------

def perform_ela_analysis(image_path, quality=75):
    """
    Performs Error Level Analysis (ELA) to detect manipulated areas in an image.
    
    ELA works by intentionally resaving an image at a known quality level and
    analyzing the differences between the original and resaved versions.
    Areas that have been manipulated often show up as having different error levels.
    
    Args:
        image_path: Path to the image
        quality: JPEG quality level to use for recompression (default: 75)
        
    Returns:
        (is_suspicious, confidence, details)
    """
    try:
        # Only perform ELA on JPEG images
        if not image_path.lower().endswith(('.jpg', '.jpeg', '.jfif')):
            return False, 0, {"error": "ELA is only effective for JPEG images"}
            
        with Image.open(image_path) as original_img:
            # Convert to RGB if needed
            if original_img.mode != 'RGB':
                original_img = original_img.convert('RGB')
                
            # Recompress in memory (no temp file)
            buf = io.BytesIO()
            original_img.save(buf, 'JPEG', quality=quality)
            buf.seek(0)

            # Read the resaved image
            with Image.open(buf) as resaved_img:
                # Convert both to numpy arrays
                original_array = np.array(original_img).astype('int32')
                resaved_array = np.array(resaved_img).astype('int32')
                
                # Calculate absolute difference
                diff = np.abs(original_array - resaved_array)
                
                # Calculate statistics from the difference
                mean_diff = np.mean(diff)
                std_diff = np.std(diff)
                max_diff = np.max(diff)
                
                # Scale the differences to make them more visible (for visualization)
                diff_scaled = diff * 10
                
                # Look for suspicious patterns
                # 1. High variance in error levels can indicate manipulation
                # 2. Localized areas with significantly different error levels are suspicious
                # 3. Unnaturally low error in complex areas can indicate steganography
                
                # Calculate local variation using sliding window approach
                # We're looking for areas where the difference between neighboring pixels
                # has unusually high or low variance
                
                # Use a simple method - check variance in blocks
                block_size = 8  # 8x8 blocks, common in JPEG
                shape = diff.shape
                block_variance = []
                
                # Sample blocks throughout the image
                for i in range(0, shape[0] - block_size, block_size):
                    for j in range(0, shape[1] - block_size, block_size):
                        # Extract block for each channel
                        for c in range(3):  # RGB channels
                            block = diff[i:i+block_size, j:j+block_size, c]
                            block_var = np.var(block)
                            if block_var > 0:  # Avoid divisions by zero
                                block_variance.append(block_var)
                
                if not block_variance:
                    return False, 0, {"error": "Could not calculate block variance"}
                    
                # Calculate statistics on block variances
                mean_block_var = np.mean(block_variance)
                max_block_var = np.max(block_variance)
                std_block_var = np.std(block_variance)
                
                # What we're looking for:
                # 1. Unusually high block variance in some areas (significantly above the mean)
                # 2. Unusually consistent error levels (too perfect - could indicate manipulation)
                
                # Determine suspiciousness based on these factors
                # Calculate a normalized ratio of max variance to mean variance
                if mean_block_var > 0:
                    var_ratio = max_block_var / mean_block_var
                else:
                    var_ratio = 0
                    
                # Calculate coefficient of variation for block variances
                if mean_block_var > 0:
                    coeff_var = std_block_var / mean_block_var
                else:
                    coeff_var = 0
                
                # Heuristics based on ELA characteristics
                # Unusually high variation ratio can indicate manipulation
                is_suspicious_var_ratio = var_ratio > 50
                
                # High coefficient of variation indicates inconsistent error levels
                is_suspicious_coeff_var = coeff_var > 2.0
                
                # Unusually high mean difference can indicate manipulation
                is_suspicious_mean_diff = mean_diff > 15
                
                # Combine factors
                is_suspicious = (is_suspicious_var_ratio or 
                                is_suspicious_coeff_var or 
                                is_suspicious_mean_diff)
                
                # Calculate confidence based on these factors
                confidence = 0
                if is_suspicious_var_ratio:
                    # Scale based on how extreme the ratio is
                    confidence += min(40, var_ratio / 2)
                if is_suspicious_coeff_var:
                    # Scale based on coefficient of variation
                    confidence += min(30, coeff_var * 10)
                if is_suspicious_mean_diff:
                    # Scale based on mean difference
                    confidence += min(30, mean_diff)
                    
                # Cap confidence at 90%
                confidence = min(confidence, 90)
                
                # Save results for return
                details = {
                    "mean_diff": float(mean_diff),
                    "max_diff": float(max_diff),
                    "var_ratio": float(var_ratio),
                    "coeff_var": float(coeff_var),
                    "diff_image": diff_scaled.astype(np.uint8),  # For visualization
                    "quality_used": quality
                }
                
                return is_suspicious, confidence, details
                
    except Exception as e:
        logging.debug(f"Error performing ELA on {image_path}: {str(e)}")
        return False, 0, {"error": str(e)}

# Analyse at most this many pixels (top-left crop: sequential embedding
# starts there). Structural LSB estimators need no more for a stable answer.
MAX_ANALYSIS_PIXELS = 4_000_000
MIN_ANALYSIS_PIXELS = 64 * 64

# Embedding-rate thresholds per sensitivity: 'high' flags smaller payloads.
RATE_THRESHOLDS = {'low': 0.10, 'medium': 0.05, 'high': 0.03}
# Minimum sequential run (fraction of the image) for the chi-square attack.
CHI_SQUARE_MIN_RUN = {'low': 0.25, 'medium': 0.15, 'high': 0.10}

_KB_PREDICTOR = np.array([[-1, 2, -1], [2, 0, 2], [-1, 2, -1]], dtype=np.float64) / 4


def _load_rgb_array(image_path):
    """Load an image as uint8 RGB, cropped to MAX_ANALYSIS_PIXELS."""
    with Image.open(image_path) as img:
        if img.mode != 'RGB':
            img = img.convert('RGB')
        arr = np.asarray(img, dtype=np.uint8)
    h, w = arr.shape[:2]
    if h * w > MAX_ANALYSIS_PIXELS:
        side = int(np.sqrt(MAX_ANALYSIS_PIXELS))
        arr = arr[:min(h, side), :min(w, side)]
    return arr


def _rate_to_confidence(rate, offset=0.01, scale=0.04):
    """Map an estimated embedding rate (0..1) to a 0-95 suspicion score."""
    excess = max(0.0, rate - offset)
    return float(min(95.0, 100.0 * (1.0 - np.exp(-excess / scale))))


def _chi_square_stat(hist):
    """Pairs-of-values statistic and the number of usable pairs."""
    even, odd = hist[0::2], hist[1::2]
    expected = (even + odd) / 2.0
    usable = expected >= 5
    k = int(usable.sum())
    if k < 2:
        return 0.0, k
    chi = np.sum((even[usable] - expected[usable]) ** 2 / expected[usable])
    return float(chi), k


def _chi_square_pov(hist):
    """Westfeld-Pfitzmann pairs-of-values test; returns P(embedding)."""
    chi, k = _chi_square_stat(hist)
    if k < 2:
        return 0.0
    return float(stats.chi2.sf(chi, k - 1))


def _consistent_with_embedding(chi, k):
    """
    True when the statistic is what full LSB replacement would produce.

    With random message bits each pair count is Binomial(n, 1/2), so the
    statistic follows chi2(k)/2: mean k/2, SD sqrt(k/2). A clean prefix
    gives about k or (usually far) more. The cut sits 3 SD above the
    embedded mean, about midway between the two for typical k; the classic
    P > 0.95 cut is only ~2.3 SD out, so ordinary fluctuations broke the
    run estimate about once in a few hundred images.
    """
    if k < 2:
        return False
    return chi < k / 2.0 + 3.0 * np.sqrt(k / 2.0)


def check_lsb_anomalies(image_path, threshold=0.03, steps=100, sensitivity='medium'):
    """
    Chi-square attack on LSB replacement (Westfeld & Pfitzmann, 1999).

    LSB replacement makes the counts of each pair of values (2k, 2k+1)
    converge. The test measures how equal those pairs are, over growing
    prefixes of the image in embedding order (row-major, channels
    interleaved, exactly how 2PAC and most simple tools write). A long run
    of prefixes whose statistic matches full embedding means a sequential
    payload of about that fraction of the image. ``threshold`` is kept for API
    compatibility.

    Returns:
        (is_suspicious, confidence, details)
    """
    try:
        flat = _load_rgb_array(image_path).reshape(-1)
        edges = np.linspace(0, flat.size, steps + 1).astype(int)
        cumulative = np.zeros(256)
        p_values = []
        hits = np.zeros(steps, dtype=bool)
        for i in range(steps):
            cumulative += np.bincount(flat[edges[i]:edges[i + 1]], minlength=256)
            chi, k = _chi_square_stat(cumulative)
            p_values.append(float(stats.chi2.sf(chi, k - 1)) if k >= 2 else 0.0)
            hits[i] = _consistent_with_embedding(chi, k)

        # Longest prefix where >=80% of the checkpoints look embedded.
        # Small prefixes are noisy, so isolated misses are allowed.
        run = 0
        for i in range(1, steps + 1):
            if hits[i - 1] and hits[:i].mean() >= 0.8:
                run = i
        sequential_fraction = run / steps
        full_p = p_values[-1] if p_values else 0.0

        min_run = CHI_SQUARE_MIN_RUN.get(sensitivity, 0.15)
        confidence = 0.0
        if sequential_fraction == 1.0:  # every prefix looks embedded
            confidence = 90.0
        elif sequential_fraction >= min_run:
            confidence = min(95.0, 50.0 + sequential_fraction * 150.0)
        is_suspicious = confidence > 0

        details = {
            "method": "Chi-square attack (Westfeld & Pfitzmann 1999)",
            "sequential_payload_fraction": sequential_fraction,
            "full_image_p_value": full_p,
            "p_value_curve": [round(p, 4) for p in p_values[::10]],
        }
        return is_suspicious, confidence, details
    except Exception as e:
        logging.debug(f"Error analyzing LSB in {image_path}: {str(e)}")
        return False, 0, {"error": str(e)}


def _rs_counts(groups, mask):
    def smoothness(x):
        return np.abs(np.diff(x, axis=1)).sum(axis=1)

    f0 = smoothness(groups)
    pos = groups.copy()
    pos[:, mask] ^= 1                                  # F1:  2n <-> 2n+1
    neg = groups.copy()
    neg[:, mask] = ((groups[:, mask] + 1) ^ 1) - 1     # F-1: 2n-1 <-> 2n
    fp, fn = smoothness(pos), smoothness(neg)
    n = len(groups)
    return ((fp > f0).sum() / n, (fp < f0).sum() / n,
            (fn > f0).sum() / n, (fn < f0).sum() / n)


def _rs_estimate(channel):
    """Fridrich-Goljan-Du RS estimate of the LSB embedding rate."""
    ch = channel.astype(np.int32)
    h4, w4 = ch.shape[0] // 4 * 4, ch.shape[1] // 4 * 4
    groups = np.concatenate([ch[:, :w4].reshape(-1, 4), ch[:h4, :].T.reshape(-1, 4)])
    mask = np.array([False, True, True, False])
    r, s, rn, sn = _rs_counts(groups, mask)
    r1, s1, rn1, sn1 = _rs_counts(groups ^ 1, mask)
    d0, d1, dn0, dn1 = r - s, r1 - s1, rn - sn, rn1 - sn1
    a = 2 * (d1 + d0)
    b = dn0 - dn1 - d1 - 3 * d0
    c = d0 - dn0
    counts = {'R_M': r, 'S_M': s, 'R_-M': rn, 'S_-M': sn}
    no_real_root = False
    if abs(a) < 1e-12:
        z = -c / b if b else 0.0
    else:
        disc = b * b - 4 * a * c
        if disc < 0:
            # No real root: happens near full embedding. Take the real
            # part (the vertex) instead of reporting 0.
            z = -b / (2 * a)
            no_real_root = True
        else:
            roots = ((-b + np.sqrt(disc)) / (2 * a), (-b - np.sqrt(disc)) / (2 * a))
            z = min(roots, key=abs)
    rate = float(z / (z - 0.5)) if z != 0.5 else 1.0
    if no_real_root:
        rate = float(np.clip(rate, 0.0, 1.0))
    return rate, counts


def _spa_estimate(channel):
    """Dumitrescu-Wu-Wang sample pair analysis estimate of the embedding rate."""
    ch = channel.astype(np.int32)
    u = np.concatenate([ch[:, :-1].ravel(), ch[:-1, :].ravel()])
    v = np.concatenate([ch[:, 1:].ravel(), ch[1:, :].ravel()])
    pairs = u.size
    v_even = (v & 1) == 0
    x = int(np.sum((v_even & (u < v)) | (~v_even & (u > v))))
    y = int(np.sum((v_even & (u > v)) | (~v_even & (u < v))))
    k = int(np.sum((u >> 1) == (v >> 1)))
    a, b, c = 2.0 * k, 2.0 * (2 * x - pairs), float(y - x)
    if a == 0:
        return 0.0
    disc = b * b - 4 * a * c
    if disc < 0:
        # No real root (near full embedding): use the real part.
        return float(np.clip(-b / a, 0.0, 1.0))
    beta = min((-b + np.sqrt(disc)) / (2 * a), (-b - np.sqrt(disc)) / (2 * a))
    return float(2 * beta)


def _ws_estimate(channel):
    """Weighted-stego estimate (Fridrich-Goljan 2004, Ker-Bohme 2008 predictor)."""
    x = channel.astype(np.float64)
    if x.shape[0] < 3 or x.shape[1] < 3:
        return 0.0
    pred = convolve(x, _KB_PREDICTOR, mode='reflect')[1:-1, 1:-1]
    neighbours = np.stack([x[i:i + x.shape[0] - 2, j:j + x.shape[1] - 2]
                           for i in range(3) for j in range(3) if (i, j) != (1, 1)])
    local_var = neighbours.var(axis=0)
    centre = x[1:-1, 1:-1]
    usable = (centre > 0) & (centre < 255)   # saturated pixels bias the estimate
    if usable.sum() < 100:
        return 0.0
    weights = 1.0 / (5.0 + local_var[usable])
    weights /= weights.sum()
    sign = 2 * (channel[1:-1, 1:-1][usable].astype(np.int32) & 1) - 1   # s - s_flipped
    return float(2 * np.sum(weights * sign * (centre[usable] - pred[usable])))


def check_weighted_stego(image_path, sensitivity='medium'):
    """
    Weighted Stego (WS) analysis: estimates the fraction of pixels carrying
    LSB-replacement payload. Fridrich & Goljan 2004, with the Ker & Bohme
    2008 pixel predictor and variance weighting. The most accurate of the
    classic structural detectors: about 0 on clean photos, and it tracks
    the true rate whether the payload is sequential or scattered.

    Returns:
        (is_suspicious, confidence, details)
    """
    try:
        arr = _load_rgb_array(image_path)
        h, w = arr.shape[:2]
        rates = {name: _ws_estimate(arr[:, :, c]) for c, name in enumerate(['red', 'green', 'blue'])}
        rate = float(np.mean(list(rates.values())))
        confidence = _rate_to_confidence(rate)
        too_small = h * w < MIN_ANALYSIS_PIXELS
        if too_small:
            confidence *= 0.5
        threshold = RATE_THRESHOLDS.get(sensitivity, 0.05)
        is_suspicious = rate > threshold and not too_small
        capacity_bytes = h * w * 3 // 8
        details = {
            "method": "Weighted Stego (Fridrich & Goljan 2004; Ker & Bohme 2008)",
            "estimated_rate": rate,
            "estimated_payload_bytes": int(max(0.0, min(rate, 1.0)) * capacity_bytes),
            "channels": rates,
            "threshold": threshold,
        }
        if too_small:
            details["note"] = "Image is small; estimate is noisy"
        return is_suspicious, confidence, details
    except Exception as e:
        logging.debug(f"Error in WS analysis on {image_path}: {str(e)}")
        return False, 0, {"error": str(e)}


def check_file_size_anomalies(image_path):
    """
    Check if file size is suspicious compared to image dimensions.
    
    Args:
        image_path: Path to the image
        
    Returns:
        (is_suspicious, confidence, details)
    """
    try:
        # Get file size
        file_size = os.path.getsize(image_path)
        
        with Image.open(image_path) as img:
            width, height = img.size
            pixel_count = width * height
            
            # Calculate expected file size range based on image type
            expected_size = 0
            if image_path.lower().endswith('.png'):
                # PNG files have variable compression but generally follow a pattern
                # This is a very rough estimate
                expected_min = pixel_count * 0.1  # Minimum expected size
                expected_max = pixel_count * 3    # Maximum expected size
            elif image_path.lower().endswith(('.jpg', '.jpeg')):
                # JPEG files are typically smaller due to compression
                expected_min = pixel_count * 0.05  # Minimum for very compressed JPEG
                expected_max = pixel_count * 1.5   # Maximum for high quality JPEG
            else:
                # For other formats, use a more generic range
                expected_min = pixel_count * 0.1
                expected_max = pixel_count * 4
            
            # Check if file size is within expected range
            is_too_small = file_size < expected_min
            is_too_large = file_size > expected_max
            is_suspicious = is_too_small or is_too_large
            
            # Calculate confidence
            confidence = 0
            if is_too_large:
                # More likely to contain hidden data if too large
                ratio = file_size / expected_max
                confidence = min(int((ratio - 1) * 100), 90)  # Cap at 90%
            elif is_too_small:
                # Less likely but still suspicious if too small
                ratio = expected_min / file_size
                confidence = min(int((ratio - 1) * 50), 70)   # Cap at 70%
            
            details = {
                "file_size": file_size,
                "expected_min": expected_min,
                "expected_max": expected_max,
                "pixel_count": pixel_count,
                "width": width,
                "height": height
            }
            
            return is_suspicious, confidence, details
    except Exception as e:
        logging.debug(f"Error analyzing file size in {image_path}: {str(e)}")
        return False, 0, {"error": str(e)}

def check_histogram_anomalies(image_path):
    """
    Analyze image histogram for unusual patterns that might indicate steganography.
    
    Args:
        image_path: Path to the image
        
    Returns:
        (is_suspicious, confidence, details)
    """
    try:
        with Image.open(image_path) as img:
            # Convert to RGB
            if img.mode != 'RGB':
                img = img.convert('RGB')
                
            # Get image data as numpy array
            img_array = np.array(img)
            
            # Calculate histograms for each color channel
            hist_r = np.histogram(img_array[:,:,0], bins=256, range=(0, 256))[0]
            hist_g = np.histogram(img_array[:,:,1], bins=256, range=(0, 256))[0]
            hist_b = np.histogram(img_array[:,:,2], bins=256, range=(0, 256))[0]
            
            # Normalize histograms
            pixel_count = img_array.shape[0] * img_array.shape[1]
            hist_r = hist_r / pixel_count
            hist_g = hist_g / pixel_count
            hist_b = hist_b / pixel_count
            
            # Analyze histogram characteristics
            # 1. Check for comb patterns (alternating peaks/valleys) which can indicate LSB steganography
            comb_pattern_r = np.sum(np.abs(np.diff(np.diff(hist_r))))
            comb_pattern_g = np.sum(np.abs(np.diff(np.diff(hist_g))))
            comb_pattern_b = np.sum(np.abs(np.diff(np.diff(hist_b))))
            
            # 2. Check for unusual peaks at specific values
            # LSB steganography often causes unusual spikes at even or odd values
            even_odd_ratio_r = np.sum(hist_r[::2]) / np.sum(hist_r[1::2]) if np.sum(hist_r[1::2]) > 0 else 1
            even_odd_ratio_g = np.sum(hist_g[::2]) / np.sum(hist_g[1::2]) if np.sum(hist_g[1::2]) > 0 else 1
            even_odd_ratio_b = np.sum(hist_b[::2]) / np.sum(hist_b[1::2]) if np.sum(hist_b[1::2]) > 0 else 1
            
            # Calculate an evenness score - how far from 1.0 (perfect balance) are we?
            even_odd_deviation = max(
                abs(even_odd_ratio_r - 1.0),
                abs(even_odd_ratio_g - 1.0),
                abs(even_odd_ratio_b - 1.0)
            )
            
            # 3. Calculate histogram smoothness (natural images tend to have smoother histograms)
            smoothness_r = np.mean(np.abs(np.diff(hist_r)))
            smoothness_g = np.mean(np.abs(np.diff(hist_g)))
            smoothness_b = np.mean(np.abs(np.diff(hist_b)))
            
            # Suspicious if large even/odd ratio deviation or high comb pattern values
            is_suspicious_comb = max(comb_pattern_r, comb_pattern_g, comb_pattern_b) > 0.015
            is_suspicious_even_odd = even_odd_deviation > 0.1
            is_suspicious_smoothness = max(smoothness_r, smoothness_g, smoothness_b) > 0.01
            
            is_suspicious = is_suspicious_comb or is_suspicious_even_odd or is_suspicious_smoothness
            
            # Calculate confidence
            confidence = 0
            if is_suspicious_comb:
                confidence += 30
            if is_suspicious_even_odd:
                confidence += 40
            if is_suspicious_smoothness:
                confidence += 20
                
            # Cap confidence at 90%
            confidence = min(confidence, 90)
            
            details = {
                "comb_pattern_values": [comb_pattern_r, comb_pattern_g, comb_pattern_b],
                "even_odd_ratios": [even_odd_ratio_r, even_odd_ratio_g, even_odd_ratio_b],
                "smoothness_values": [smoothness_r, smoothness_g, smoothness_b],
                "even_odd_deviation": even_odd_deviation
            }
            
            return is_suspicious, confidence, details
    except Exception as e:
        logging.debug(f"Error analyzing histogram in {image_path}: {str(e)}")
        return False, 0, {"error": str(e)}

def check_metadata_anomalies(image_path):
    """
    Look for unusual metadata or metadata inconsistencies that could indicate steganography.
    
    Args:
        image_path: Path to the image
    
    Returns:
        (is_suspicious, confidence, details)
    """
    try:
        with Image.open(image_path) as img:
            # Extract metadata (EXIF, etc)
            metadata = {}
            if hasattr(img, '_getexif') and img._getexif() is not None:
                metadata = {k: v for k, v in img._getexif().items()}
                
            # Check for known steganography software markers
            steganography_markers = [
                'outguess', 'stegano', 'steghide', 'jsteg', 'f5', 'secret',
                'hidden', 'conceal', 'invisible', 'steganography'
            ]
            
            found_markers = []
            for key, value in metadata.items():
                if isinstance(value, str):
                    value_lower = value.lower()
                    for marker in steganography_markers:
                        if marker in value_lower:
                            found_markers.append((key, marker, value))
            
            # Check for unusual metadata structure
            is_suspicious = len(found_markers) > 0
            confidence = min(len(found_markers) * 30, 90) if is_suspicious else 0
            
            # Check for metadata size anomalies
            if len(metadata) > 30:  # Unusually large metadata
                is_suspicious = True
                confidence = max(confidence, 50)
                
            details = {
                "metadata_count": len(metadata),
                "suspicious_markers": found_markers
            }
            
            return is_suspicious, confidence, details
    except Exception as e:
        logging.debug(f"Error analyzing metadata in {image_path}: {str(e)}")
        return False, 0, {"error": str(e)}

def check_trailing_data(image_path):
    """Detect suspicious data appended after the official end markers."""
    try:
        with open(image_path, 'rb') as f:
            data = f.read()

        appended_bytes = 0
        lower = image_path.lower()

        if lower.endswith(('.jpg', '.jpeg', '.jfif')):
            marker = data.rfind(b'\xFF\xD9')
            if marker != -1 and marker < len(data) - 2:
                appended_bytes = len(data) - marker - 2
        elif lower.endswith('.png'):
            marker = data.rfind(b'\x00\x00\x00\x00IEND\xAEB\x60\x82')
            if marker != -1 and marker < len(data) - 12:
                appended_bytes = len(data) - marker - 12
        else:
            return False, 0, {"error": "unsupported format"}

        is_suspicious = appended_bytes > 0
        confidence = 0
        if is_suspicious:
            ratio = appended_bytes / len(data)
            confidence = min(95, 50 + int(ratio * 500))

        details = {
            "appended_bytes": appended_bytes
        }

        return is_suspicious, confidence, details
    except Exception as e:
        logging.debug(f"Error analyzing trailing data in {image_path}: {str(e)}")
        return False, 0, {"error": str(e)}

def check_visual_noise_anomalies(image_path):
    """
    Analyze visual noise patterns to detect potential steganography.
    
    Args:
        image_path: Path to the image
    
    Returns:
        (is_suspicious, confidence, details)
    """
    try:
        with Image.open(image_path) as img:
            # Convert to RGB
            if img.mode != 'RGB':
                img = img.convert('RGB')
                
            # Resize if image is too large for faster processing
            width, height = img.size
            if width > 1000 or height > 1000:
                ratio = min(1000 / width, 1000 / height)
                new_width = int(width * ratio)
                new_height = int(height * ratio)
                img = img.resize((new_width, new_height))
            
            # Get image data as numpy array
            img_array = np.array(img)
            
            # Apply noise detection
            # Calculate noise in each channel by looking at differences between adjacent pixels
            red_noise = np.mean(np.abs(np.diff(img_array[:,:,0], axis=0))) + np.mean(np.abs(np.diff(img_array[:,:,0], axis=1)))
            green_noise = np.mean(np.abs(np.diff(img_array[:,:,1], axis=0))) + np.mean(np.abs(np.diff(img_array[:,:,1], axis=1)))
            blue_noise = np.mean(np.abs(np.diff(img_array[:,:,2], axis=0))) + np.mean(np.abs(np.diff(img_array[:,:,2], axis=1)))
            
            # Calculate noise ratio between channels
            # In natural images, noise should be roughly similar across channels
            # Large differences might indicate steganographic content
            avg_noise = (red_noise + green_noise + blue_noise) / 3
            noise_diffs = [abs(red_noise - avg_noise), abs(green_noise - avg_noise), abs(blue_noise - avg_noise)]
            max_diff_ratio = max(noise_diffs) / avg_noise if avg_noise > 0 else 0
            
            # Suspicious if significant differences between channels
            is_suspicious = max_diff_ratio > 0.2
            confidence = min(int(max_diff_ratio * 100), 90) if is_suspicious else 0
            
            details = {
                "red_noise": red_noise,
                "green_noise": green_noise,
                "blue_noise": blue_noise,
                "max_diff_ratio": max_diff_ratio
            }
            
            return is_suspicious, confidence, details
    except Exception as e:
        logging.debug(f"Error analyzing visual noise in {image_path}: {str(e)}")
        return False, 0, {"error": str(e)}

def check_rs_analysis(image_path, sensitivity='medium'):
    """
    RS analysis (Fridrich, Goljan & Du 2001).

    Pixels are taken in groups of four and flipped with the mask [0,1,1,0]
    using both F1 (2n<->2n+1) and the shifted F-1 (2n-1<->2n). For a clean
    image the regular/singular counts under the two flips match. LSB
    replacement pushes them apart in a predictable way, so solving the
    RS quadratic gives the embedding rate. Natural images (especially
    JPEG-origin ones) show a small positive bias, so the score is offset.

    Returns:
        (is_suspicious, confidence, details)
    """
    try:
        arr = _load_rgb_array(image_path)
        channel_results = {}
        rates = []
        for c, name in enumerate(['red', 'green', 'blue']):
            rate, counts = _rs_estimate(arr[:, :, c])
            rates.append(rate)
            channel_results[name] = {**counts, 'estimated_rate': rate}
        rate = float(np.median(rates))
        confidence = _rate_to_confidence(rate, offset=0.10, scale=0.05)
        threshold = RATE_THRESHOLDS.get(sensitivity, 0.05) + 0.10
        details = {
            "method": "RS analysis (Fridrich, Goljan & Du 2001)",
            "estimated_rate": rate,
            "channels": channel_results,
        }
        return rate > threshold, confidence, details
    except Exception as e:
        logging.debug(f"Error in RS analysis on {image_path}: {str(e)}")
        return False, 0, {"error": str(e)}


def check_sample_pair_analysis(image_path, sensitivity='medium'):
    """
    Sample Pair Analysis (Dumitrescu, Wu & Wang 2003).

    Counts adjacent pixel pairs by how their values relate to the LSB
    structure (the X, Y and C0 trace sets) and solves the SPA quadratic
    for the embedding rate. Like RS, it reads slightly high on natural
    images, so the score is offset.

    Returns:
        (is_suspicious, confidence, details)
    """
    try:
        arr = _load_rgb_array(image_path)
        channel_results = {name: _spa_estimate(arr[:, :, c])
                           for c, name in enumerate(['red', 'green', 'blue'])}
        rate = float(np.median(list(channel_results.values())))
        confidence = _rate_to_confidence(rate, offset=0.10, scale=0.05)
        threshold = RATE_THRESHOLDS.get(sensitivity, 0.05) + 0.10
        details = {
            "method": "Sample Pair Analysis (Dumitrescu, Wu & Wang 2003)",
            "estimated_rate": rate,
            "channels": channel_results,
        }
        return rate > threshold, confidence, details
    except Exception as e:
        logging.debug(f"Error in SPA on {image_path}: {str(e)}")
        return False, 0, {"error": str(e)}


# ---------------------------------------------------------------------------
# Known-tool signatures
# ---------------------------------------------------------------------------
# The statistical tests above estimate *whether* LSBs were replaced. These
# look for the fixed structures that specific tools leave behind, which is a
# yes/no question with a negligible false-positive rate.

# Scatter-order probe: building the public (no-password) order needs one
# index per channel value, so it is skipped above this many values.
# Modes 2PAC hides in without converting (steg_embedder.NATIVE_MODES).
NATIVE_MODES = ('L', 'RGB', 'RGBA')
MAX_SCATTER_PROBE_VALUES = 8_000_000
LSB_TEXT_MIN_RUN = 20       # printable bytes in a row (chance: ~0.37^20)
LSB_TEXT_MIN_DISTINCT = 8   # rules out periodic bit patterns in flat areas
_PAYLOAD_KINDS = {0: 'unencrypted text', 1: 'text behind the legacy XOR "encryption"',
                  2: 'AES-GCM encrypted payload with a visible marker (pre-release format)',
                  3: 'unencrypted file or compressed text'}


def _printable_run(data):
    """Length of the leading run of printable ASCII (tab/CR/LF allowed)."""
    n = 0
    for byte in data:
        if 32 <= byte < 127 or byte in (9, 10, 13):
            n += 1
        else:
            break
    return n


def _lsb_plane_text(rgb):
    """Readable text at the start of the LSB plane, as naive LSB tools write it.

    ``rgb`` is (rows, width, channels). Tries the usual channel orders and
    both bit orders. Returns (description, preview) or None.
    """
    n_ch = rgb.shape[2]
    flat = rgb.reshape(-1, n_ch)
    layouts = {'RGB': [0, 1, 2], 'BGR': [2, 1, 0], 'R': [0], 'G': [1], 'B': [2]}
    if n_ch == 4:
        layouts.update({'RGBA': [0, 1, 2, 3], 'A': [3]})
    best = None
    for name, chans in layouts.items():
        bits = (flat[:, chans] & 1).reshape(-1)[:1024]
        bits = bits[:bits.size - bits.size % 8]
        for order in ('big', 'little'):
            data = np.packbits(bits, bitorder=order).tobytes()
            run = _printable_run(data)
            text = data[:run].decode('ascii')
            if run >= LSB_TEXT_MIN_RUN and len(set(text)) >= LSB_TEXT_MIN_DISTINCT:
                pass
            elif not _length_prefixed(text, run == len(data)):
                continue
            if best is None or run > best[0]:
                bit_order = 'most' if order == 'big' else 'least'
                best = (run, f"readable text in the lowest bit of {name} ({bit_order} significant bit first)",
                        ' '.join(text[:120].split()))
    return (best[1], best[2]) if best else None


def _length_prefixed(text, ran_to_end):
    """``"<length>:<text>"``, the layout the Stegano library and its imitators use."""
    head, sep, body = text.partition(':')
    if not sep or not head.isdigit() or len(head) > 7 or not int(head):
        return False
    declared = int(head)
    # Either the whole declared message is printable, or we ran out of
    # bytes we read while it still was.
    return len(body) >= min(declared, 8) and (len(body) >= declared or ran_to_end)


def _open_header(read_bytes, magic):
    """Parse a 2PAC open-format header; returns a description or None."""
    import stego_payload as sp
    try:
        flag, length, _ = sp.parse_header(read_bytes(sp.HEADER_BYTES), magic)
    except sp.PayloadError:
        return None
    kind = _PAYLOAD_KINDS.get(flag, f'unknown payload type {flag}')
    return f"{kind}, {length:,} bytes"


def check_tool_signatures(image_path):
    """Look for the fixed marks specific steganography tools leave.

    * 2PAC payloads hidden **without a password** (and all payloads from
      older 2PAC versions): the ``2PAC`` / ``DPAC`` marker, for 1-4 bits per
      channel, in sequential order and in the public scatter order.
    * 2PAC reversible (RDH) images: the ``rdh_peak`` / ``rdh_zero`` chunks.
    * Naive LSB tools: readable text at the start of the lowest bit plane.

    A 2PAC payload hidden with a password has no marker and is not found
    here; see ``check_dct_lattice`` and the statistical tests.
    """
    try:
        found = []
        preview = None
        with Image.open(image_path) as img:
            info = dict(getattr(img, 'info', {}) or {})
            mode = img.mode
            width, height = img.size

            if 'rdh_peak' in info and 'rdh_zero' in info:
                found.append("2PAC reversible data hiding: 'rdh_peak'/'rdh_zero' PNG chunks "
                             "(the original image can be restored with '2pac extract --method rdh')")

            # First rows, in the file's own channel layout (what 2PAC writes to).
            rows = min(height, max(1, -(-2048 // max(1, width))))
            native = np.asarray(img.crop((0, 0, width, rows)))
            head = native if mode in ('RGB', 'RGBA') else np.asarray(
                img.crop((0, 0, width, rows)).convert('RGB'))

            full = None
            n_values = width * height * len(mode)
            if mode in NATIVE_MODES and n_values <= MAX_SCATTER_PROBE_VALUES:
                full = np.asarray(img).reshape(-1)

            dct_rows = None
            if width >= 8 and height >= 8:
                # Enough block rows for the header (3 bits per 8x8 block).
                need = -(-17 * 8 // (3 * (width // 8)))
                if need * 8 <= height:
                    dct_rows = np.asarray(img.crop((0, 0, width, need * 8)).convert('RGB'))

        try:
            import stego_payload as sp
            from steg_embedder import StegEmbedder
            lsb = StegEmbedder()
        except ImportError:                      # rat_finder used on its own
            sp = lsb = None

        if lsb is not None and mode in NATIVE_MODES:
            flat = native.reshape(-1)
            scatter_order = None
            for k in (1, 2, 3, 4):
                def read(n, values=flat, order=None, k=k):
                    if values.size * k < n * 8:
                        return b''
                    return np.packbits(lsb._read_bits(values, order, n * 8, k)).tobytes()
                what = _open_header(read, lsb.MAGIC_NUMBER)
                if what:
                    found.append(f"2PAC LSB payload, {k} bit(s)/channel: {what}")
                if full is not None:
                    if scatter_order is None:
                        scatter_order = lsb._pixel_order(full.size, None, True)[:sp.HEADER_BYTES * 8]
                    what = _open_header(lambda n: read(n, full, scatter_order), lsb.MAGIC_NUMBER)
                    if what:
                        found.append(f"2PAC LSB payload, {k} bit(s)/channel, scattered without a password: {what}")

        if dct_rows is not None and sp is not None:
            import dct_steg
            by, bx = dct_rows.shape[0] // 8, dct_rows.shape[1] // 8
            bits = dct_steg._bits_from_coeffs(dct_steg._read_coeffs(dct_rows, by, bx)).reshape(-1)
            what = _open_header(lambda n: np.packbits(bits[:n * 8]).tobytes() if bits.size >= n * 8 else b'',
                                dct_steg.MAGIC_NUMBER)
            if what:
                found.append(f"2PAC DCT payload: {what}")

        text = _lsb_plane_text(head)
        if text:
            found.append(text[0])
            preview = text[1]

        details = {'signatures': found}
        if preview:
            details['lsb_text_preview'] = preview
        if full is None and mode in NATIVE_MODES and n_values > MAX_SCATTER_PROBE_VALUES:
            details['note'] = 'scatter-order probe skipped (image too large)'
        return bool(found), 99.0 if found else 0.0, details
    except Exception as e:
        logging.debug(f"Error checking tool signatures in {image_path}: {str(e)}")
        return False, 0, {"error": str(e)}


# 2PAC's DCT mode moves three luminance coefficients per 8x8 block onto a
# lattice (multiples of 12). Encrypting the payload hides what the bits say,
# not that the coefficients sit on the lattice.
DCT_LATTICE_TOLERANCE = 1.0     # "on the lattice": within this of a multiple of 12
DCT_LATTICE_MAX_OFF = 0.35      # share of coefficients allowed outside it
DCT_LATTICE_MAX_FAR = 0.02      # share allowed beyond the embedder's own margin (3.0)
DCT_LATTICE_MIN_COEFFS = 16     # non-zero coefficients needed per position
DCT_LATTICE_ONES_RANGE = (0.35, 0.65)


def check_dct_lattice(image_path):
    """Detect 2PAC DCT-mode payloads, with or without a password.

    Photos have no reason to keep these coefficients on multiples of 12, so
    a run of blocks from the top of the image where nearly all non-zero ones
    do is the embedder's footprint. Two things keep ordinary JPEGs out:

    * each of the three coefficient positions must pass by itself. A JPEG
      quantised with step 11-13 at one position has other steps at the
      others (standard tables never give 12 at all three);
    * the bits read back must look like data (about half ones). A smooth
      JPEG that did use step 12 everywhere would give mostly zeros.

    Measured on 4,550 clean JPEGs (10 photos x quality 10-100, also
    re-saved at 85-98): no false positives. Detection holds for PNG output
    and usually survives a JPEG re-save; it is not a general JPEG-domain
    steganalyser (F5, J-UNIWARD etc. leave no such lattice).
    """
    try:
        import dct_steg
    except ImportError:
        return False, 0, {"error": "dct_steg module not available"}
    try:
        with Image.open(image_path) as img:
            width, height = img.size
            rows = min(height, max(8, MAX_ANALYSIS_PIXELS // max(1, width)))
            rows -= rows % 8
            if width < 8 or rows < 8:
                return False, 0, {"error": "image too small"}
            # Rows only: the payload runs block by block across the full width.
            rgb = np.asarray(img.crop((0, 0, width, rows)).convert('RGB'))

        half = dct_steg._HALF
        by, bx = rgb.shape[0] // 8, rgb.shape[1] // 8
        coeffs = dct_steg._read_coeffs(rgb, by, bx)
        index = np.round(coeffs / half)
        off = np.abs(coeffs - index * half)
        nonzero = index != 0

        seen = np.cumsum(nonzero, axis=0)
        loose = np.cumsum(nonzero & (off > DCT_LATTICE_TOLERANCE), axis=0)
        far = np.cumsum(nonzero & (off > 3.0), axis=0)
        ok = ((seen >= DCT_LATTICE_MIN_COEFFS)
              & (loose <= DCT_LATTICE_MAX_OFF * seen)
              & (far <= DCT_LATTICE_MAX_FAR * seen)).all(axis=1)
        details = {"blocks_on_lattice": 0, "blocks_examined": int(by * bx)}
        if not ok.any():
            return False, 0, details

        # A payload is about half ones. Past its end the bits fall back to
        # the image's own (mostly zero), so look for the longest stretch
        # from the top that still reads like data.
        ones = np.cumsum((index.astype(np.int64) & 1).sum(axis=1)) / (
            coeffs.shape[1] * np.arange(1, by * bx + 1))
        data_like = ok & (ones >= DCT_LATTICE_ONES_RANGE[0]) & (ones <= DCT_LATTICE_ONES_RANGE[1])
        details["blocks_on_lattice"] = int(np.nonzero(ok)[0][-1]) + 1
        if not data_like.any():
            details["note"] = "coefficients sit on the lattice but do not look like data"
            return False, 0, details

        run = int(np.nonzero(data_like)[0][-1]) + 1
        details.update({
            "payload_blocks": run,
            "ones_fraction": round(float(ones[run - 1]), 3),
            "estimated_payload_bytes": run * coeffs.shape[1] // 8,
        })
        return True, 95.0, details
    except Exception as e:
        logging.debug(f"Error in DCT lattice check for {image_path}: {str(e)}")
        return False, 0, {"error": str(e)}


def check_learned(image_path, sensitivity='medium'):
    """The learned detector (``learned_detector``): a classifier trained on
    photographs to tell ±1 noise (LSB matching, adaptive embedding) from a
    camera's own. Flags an image when its score passes the limit set for this
    sensitivity on clean photos it never saw in training.

    JPEG files are skipped: data hidden in a JPEG's coefficients needs a
    detector trained in that domain. Colour images that show no sign of
    ever having been a JPEG (``learned_detector.was_jpeg``) are skipped too:
    the colour model flags most clean photos of that kind.
    """
    try:
        import learned_detector as ld
    except ImportError:
        return False, 0.0, {'note': 'learned detector not installed'}
    try:
        with Image.open(image_path) as img:
            if img.format == 'JPEG':
                return False, 0.0, {'note': 'not run on JPEG files (trained on pixel-domain hiding)'}
            grey = img.mode in ('L', 'LA', 'I', 'I;16', '1')
            kind = 'grey' if grey else 'colour'
            if ld.model(kind) is None:
                return False, 0.0, {'note': f'learned detector weights for {kind} images not installed'}
            pixels = np.asarray(img.convert('L' if grey else 'RGB'))
        if kind == 'colour' and not ld.was_jpeg(pixels):
            # The colour model flags most clean photos that never were a JPEG
            # (film scans, photos saved straight from a raw file), so it only
            # judges photos that were.
            return False, 0.0, {'note': 'not run: the photo was never a JPEG, and the colour '
                                        'model is only reliable on photos that were',
                                'jpeg_grid': round(ld.jpeg_grid_score(pixels), 3)}
        score = ld.score(pixels)
        limit = ld.limit(sensitivity, kind)
        suspicious = score > limit
        # 50 at the limit, rising to 99 about two units past it.
        confidence = float(np.clip(50 + 25 * (score - limit), 0, 99))
        return suspicious, confidence, {'score': round(score, 3), 'limit': round(limit, 3)}
    except Exception as e:
        logging.debug(f"Learned detector failed on {image_path}: {str(e)}")
        return False, 0.0, {'error': str(e)}


# Detectors whose score can on its own make an image suspicious.
STRONG_SIGNALS = ('weighted_stego_analysis', 'lsb_analysis', 'trailing_data_analysis',
                  'tool_signature_analysis', 'dct_lattice_analysis')
# Corroborating structural estimators (biased on natural images).
STRUCTURAL_SIGNALS = ('rs_analysis', 'sample_pair_analysis')
# The learned detector: the only test that sees ±1 embedding, but trained on
# one kind of photo and wrong about 2 in 100 clean ones even there, so it
# raises the score (to 'inconclusive' when it reacts strongly) and never
# decides on its own.
LEARNED_SIGNALS = ('learned_analysis',)
# Heuristics: shown to the user but only nudge the overall score.
HEURISTIC_SIGNALS = ('histogram_analysis', 'visual_noise_analysis', 'file_size_analysis',
                     'metadata_analysis', 'ela_analysis')


def analyze_image(image_path, sensitivity='medium', learned=False):
    """
    Run every detector on one image.

    ``sensitivity``: 'high' flags smaller payloads (more detections, more
    false positives), 'low' only flags strong evidence.

    ``learned``: also run the learned detector (``check_learned``). It is
    the only test that sees ±1 embedding, but it is reliable only on photos
    like those it was trained on, so it is opt-in and never decides.

    Verdict: suspicious when a strong detector fires at this sensitivity
    (the WS payload estimate, the chi-square attack, appended data, a known
    tool's signature, or the 2PAC DCT lattice).
    Score: the strongest signal. RS/SPA count at half weight, the learned
    detector at 0.6 and the older heuristics at 0.3, because they misfire on
    ordinary photos.

    Returns:
        (is_suspicious, overall_confidence, detection_details)
    """
    if sensitivity not in RATE_THRESHOLDS:
        sensitivity = 'medium'

    try:
        checks = {
            'weighted_stego_analysis': lambda: check_weighted_stego(image_path, sensitivity),
            'lsb_analysis': lambda: check_lsb_anomalies(image_path, sensitivity=sensitivity),
            'rs_analysis': lambda: check_rs_analysis(image_path, sensitivity),
            'sample_pair_analysis': lambda: check_sample_pair_analysis(image_path, sensitivity),
            'trailing_data_analysis': lambda: check_trailing_data(image_path),
            'tool_signature_analysis': lambda: check_tool_signatures(image_path),
            'dct_lattice_analysis': lambda: check_dct_lattice(image_path),
            'metadata_analysis': lambda: check_metadata_anomalies(image_path),
            'file_size_analysis': lambda: check_file_size_anomalies(image_path),
            'visual_noise_analysis': lambda: check_visual_noise_anomalies(image_path),
            'histogram_analysis': lambda: check_histogram_anomalies(image_path),
        }
        if learned:
            checks['learned_analysis'] = lambda: check_learned(image_path, sensitivity)
        if image_path.lower().endswith(('.jpg', '.jpeg', '.jfif')):
            checks['ela_analysis'] = lambda: perform_ela_analysis(image_path)

        results = {}
        for key, run in checks.items():
            suspicious, confidence, details = run()
            if isinstance(details, dict):
                # Keep details JSON-friendly: drop image arrays (e.g. the ELA map)
                details = {k: v for k, v in details.items() if not isinstance(v, np.ndarray)}
            results[key] = {
                'suspicious': bool(suspicious),
                'confidence': float(confidence),
                'details': details,
            }

        def best(keys):
            return max((results[k]['confidence'] for k in keys if k in results), default=0.0)

        overall_confidence = max(
            best(STRONG_SIGNALS),
            0.5 * best(STRUCTURAL_SIGNALS),
            0.6 * best(LEARNED_SIGNALS),
            0.3 * best(HEURISTIC_SIGNALS),
        )
        # The verdict comes from the sensitivity-aware strong detectors only;
        # the others shape the score but can't flag an image by themselves.
        is_suspicious = any(results[k]['suspicious'] for k in STRONG_SIGNALS if k in results)
        return is_suspicious, float(overall_confidence), results
    except Exception as e:
        logging.debug(f"Error analyzing {image_path}: {str(e)}")
        return False, 0, {"error": str(e)}


def process_file(args):
    """Process a single image file."""
    image_path, sensitivity, output_dir, *rest = args
    learned = bool(rest and rest[0])

    try:
        is_suspicious, confidence, details = analyze_image(image_path, sensitivity, learned)
        
        result = {
            'path': image_path,
            'suspicious': is_suspicious,
            'confidence': confidence,
            'details': details
        }
        
        # Create visual report if output directory is specified
        if output_dir and is_suspicious:
            create_visual_report(image_path, confidence, details, output_dir)
        
        return result
    except Exception as e:
        logging.debug(f"Error processing {image_path}: {str(e)}")
        return {
            'path': image_path,
            'suspicious': False,
            'confidence': 0,
            'details': {'error': str(e)}
        }

def create_visual_report(image_path, confidence, details, output_dir):
    """
    Create a visual report showing the analysis of a suspicious image.
    
    Args:
        image_path: Path to the analyzed image
        confidence: Detection confidence
        details: Analysis details
        output_dir: Directory to save report
    """
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt

        # Create output directory if it doesn't exist
        os.makedirs(output_dir, exist_ok=True)
        
        # Create a figure with 3x3 subplots to accommodate ELA visualization
        fig, axs = plt.subplots(3, 3, figsize=(15, 15))
        fig.suptitle(f"Steganography Analysis: {os.path.basename(image_path)}\nConfidence: {confidence:.1f}%", fontsize=16)
        
        # Original image
        with Image.open(image_path) as img:
            axs[0, 0].imshow(img)
            axs[0, 0].set_title("Original Image")
            axs[0, 0].axis('off')
            
            # LSB visualization
            img_array = np.array(img.convert('RGB'))
            lsb_img = np.zeros_like(img_array)
            
            # Amplify LSB data by 255 for visibility
            lsb_img[:,:,0] = (img_array[:,:,0] % 2) * 255
            lsb_img[:,:,1] = (img_array[:,:,1] % 2) * 255
            lsb_img[:,:,2] = (img_array[:,:,2] % 2) * 255
            
            axs[0, 1].imshow(lsb_img)
            axs[0, 1].set_title("LSB Visualization")
            axs[0, 1].axis('off')
            
            # ELA visualization (NEW)
            if 'ela_analysis' in details and 'details' in details['ela_analysis']:
                ela_data = dict(details['ela_analysis']['details'])
                if 'diff_image' not in ela_data and 'error' not in ela_data:
                    ela_data.update(perform_ela_analysis(image_path)[2])
                if 'diff_image' in ela_data and 'error' not in ela_data:
                    # Display the ELA image
                    axs[0, 2].imshow(ela_data['diff_image'])
                    axs[0, 2].set_title("Error Level Analysis (ELA)")
                    axs[0, 2].axis('off')
                    
                    # Add annotation with key metrics
                    metrics = []
                    if 'var_ratio' in ela_data:
                        metrics.append(f"Variance ratio: {ela_data['var_ratio']:.2f}")
                    if 'coeff_var' in ela_data:
                        metrics.append(f"Coefficient of var: {ela_data['coeff_var']:.2f}")
                    if 'mean_diff' in ela_data:
                        metrics.append(f"Mean diff: {ela_data['mean_diff']:.2f}")
                    
                    if metrics:
                        axs[0, 2].text(0.05, 0.05, "\n".join(metrics), transform=axs[0, 2].transAxes, 
                                      fontsize=9, verticalalignment='bottom', 
                                      bbox=dict(boxstyle='round,pad=0.5', 
                                               facecolor='white', alpha=0.7))
                else:
                    axs[0, 2].text(0.5, 0.5, "ELA data not available", 
                                 horizontalalignment='center', verticalalignment='center')
                    axs[0, 2].axis('off')
            else:
                axs[0, 2].text(0.5, 0.5, "ELA analysis not available", 
                             horizontalalignment='center', verticalalignment='center')
                axs[0, 2].axis('off')
                
            # Histogram visualization
            if 'histogram_analysis' in details:
                # Create histograms for each channel
                hist_r = np.histogram(img_array[:,:,0], bins=256, range=(0, 256))[0]
                hist_g = np.histogram(img_array[:,:,1], bins=256, range=(0, 256))[0]
                hist_b = np.histogram(img_array[:,:,2], bins=256, range=(0, 256))[0]
                
                # Plot the histograms
                bin_edges = np.arange(0, 257)
                axs[1, 0].plot(bin_edges[:-1], hist_r, color='red', alpha=0.7)
                axs[1, 0].plot(bin_edges[:-1], hist_g, color='green', alpha=0.7)
                axs[1, 0].plot(bin_edges[:-1], hist_b, color='blue', alpha=0.7)
                axs[1, 0].set_title("Color Channel Histograms")
                axs[1, 0].set_xlabel("Pixel Value")
                axs[1, 0].set_ylabel("Frequency")
                axs[1, 0].legend(['Red', 'Green', 'Blue'])
                
                # Show odd/even distribution analysis
                histogram_data = details['histogram_analysis']['details']
                
                # Get even/odd ratio values
                if 'even_odd_ratios' in histogram_data:
                    even_odd_ratios = histogram_data['even_odd_ratios']
                    
                    # Plot as bar chart
                    axs[1, 1].bar(['Red', 'Green', 'Blue'], even_odd_ratios, 
                                 color=['red', 'green', 'blue'], alpha=0.7)
                    axs[1, 1].axhline(y=1.0, linestyle='--', color='gray')
                    axs[1, 1].set_title("Even/Odd Value Ratios")
                    axs[1, 1].set_ylabel("Ratio (1.0 = balanced)")
                    
                    # Annotate with explanatory text
                    deviation = histogram_data.get('even_odd_deviation', 0)
                    assessment = "SUSPICIOUS" if deviation > 0.1 else "NORMAL"
                    axs[1, 1].annotate(f"Deviation: {deviation:.3f}\nAssessment: {assessment}", 
                                     xy=(0.05, 0.05), xycoords='axes fraction')
                else:
                    axs[1, 1].text(0.5, 0.5, "Histogram ratio data not available", 
                                  horizontalalignment='center', verticalalignment='center')
                    axs[1, 1].axis('off')
            else:
                axs[1, 0].text(0.5, 0.5, "Histogram analysis not available", 
                             horizontalalignment='center', verticalalignment='center')
                axs[1, 0].axis('off')
                axs[1, 1].axis('off')
            
            # Noise visualization
            if 'visual_noise_analysis' in details:
                noise_data = details['visual_noise_analysis']['details']
                noise_values = [noise_data.get('red_noise', 0), 
                                noise_data.get('green_noise', 0), 
                                noise_data.get('blue_noise', 0)]
                
                axs[1, 2].bar(['Red', 'Green', 'Blue'], noise_values, color=['red', 'green', 'blue'])
                axs[1, 2].set_title("Noise Levels by Channel")
                axs[1, 2].set_ylabel("Noise Level")
            else:
                axs[1, 2].text(0.5, 0.5, "Noise analysis not available", 
                              horizontalalignment='center', verticalalignment='center')
                axs[1, 2].axis('off')
            
            # File size analysis visualization
            if 'file_size_analysis' in details and 'details' in details['file_size_analysis']:
                size_data = details['file_size_analysis']['details']
                
                if ('file_size' in size_data and 'expected_min' in size_data 
                        and 'expected_max' in size_data and 'pixel_count' in size_data):
                    
                    # Create a simple bar chart comparing actual vs expected size
                    sizes = [size_data['file_size'], 
                            size_data['expected_min'], 
                            size_data['expected_max']]
                    
                    labels = ['Actual Size', 'Min Expected', 'Max Expected']
                    colors = ['blue', 'green', 'green']
                    
                    axs[2, 0].bar(labels, sizes, color=colors, alpha=0.7)
                    axs[2, 0].set_title("File Size Analysis")
                    axs[2, 0].set_ylabel("Size (bytes)")
                    
                    # Format y-axis to show human-readable sizes
                    axs[2, 0].get_yaxis().set_major_formatter(
                        plt.FuncFormatter(lambda x, loc: f"{x/1024:.1f}KB" if x >= 1024 else f"{x}B"))
                    
                    # Is it suspiciously large?
                    is_too_large = size_data['file_size'] > size_data['expected_max']
                    is_too_small = size_data['file_size'] < size_data['expected_min']
                    
                    if is_too_large:
                        assessment = f"SUSPICIOUS: {(size_data['file_size'] - size_data['expected_max'])/1024:.1f}KB larger than expected"
                    elif is_too_small:
                        assessment = f"SUSPICIOUS: {(size_data['expected_min'] - size_data['file_size'])/1024:.1f}KB smaller than expected"
                    else:
                        assessment = "NORMAL: Size within expected range"
                    
                    axs[2, 0].annotate(assessment, xy=(0.05, 0.05), xycoords='axes fraction',
                                     fontsize=9, verticalalignment='bottom')

                    if 'trailing_data_analysis' in details:
                        tdata = details['trailing_data_analysis']['details']
                        if tdata.get('appended_bytes', 0) > 0:
                            axs[2, 0].annotate(
                                f"Appended data: {tdata['appended_bytes']} bytes",
                                xy=(0.05, 0.85), xycoords='axes fraction',
                                fontsize=9, verticalalignment='bottom',
                                color='red'
                            )
                else:
                    axs[2, 0].text(0.5, 0.5, "Size analysis data not available",
                                 horizontalalignment='center', verticalalignment='center')
                    axs[2, 0].axis('off')
            else:
                axs[2, 0].text(0.5, 0.5, "Size analysis not available", 
                              horizontalalignment='center', verticalalignment='center')
                axs[2, 0].axis('off')
            
            # Metadata analysis visualization
            if 'metadata_analysis' in details and 'details' in details['metadata_analysis']:
                metadata = details['metadata_analysis']['details']
                
                metadata_text = f"Total metadata entries: {metadata.get('metadata_count', 0)}\n\n"
                
                if 'suspicious_markers' in metadata and metadata['suspicious_markers']:
                    metadata_text += "Suspicious markers found:\n"
                    for key, marker, value in metadata['suspicious_markers'][:3]:  # Show top 3
                        metadata_text += f"- '{marker}' in {key}\n"
                    
                    if len(metadata['suspicious_markers']) > 3:
                        metadata_text += f"...and {len(metadata['suspicious_markers'])-3} more\n"
                else:
                    metadata_text += "No suspicious metadata markers found"
                
                axs[2, 1].text(0.1, 0.5, metadata_text, fontsize=10, 
                             verticalalignment='center', horizontalalignment='left')
                axs[2, 1].set_title("Metadata Analysis")
                axs[2, 1].axis('off')
            else:
                axs[2, 1].text(0.5, 0.5, "Metadata analysis not available", 
                              horizontalalignment='center', verticalalignment='center')
                axs[2, 1].axis('off')
            
            # Overall analysis metrics
            axs[2, 2].axis('off')
            metrics_text = "Detection Confidence by Method:\n\n"
            
            for analysis_type, results in details.items():
                if isinstance(results, dict) and 'confidence' in results:
                    confidence_value = results['confidence']
                    if confidence_value > 70:
                        highlight = " 🚨 HIGH"
                    elif confidence_value > 40:
                        highlight = " ⚠️ MEDIUM"
                    else:
                        highlight = ""
                    metrics_text += f"{analysis_type.replace('_', ' ').title()}: {confidence_value:.1f}%{highlight}\n"
            
            axs[2, 2].text(0.1, 0.5, metrics_text, fontsize=10, verticalalignment='center')
            axs[2, 2].set_title("Overall Analysis Results")
        
        # Adjust layout
        plt.tight_layout(rect=[0, 0, 1, 0.95])
        
        # Save figure
        report_filename = os.path.join(output_dir, f"steganalysis_{os.path.basename(image_path)}.png")
        plt.savefig(report_filename)
        plt.close()
        
        logging.debug(f"Created visual report: {report_filename}")
        return report_filename
    except Exception as e:
        logging.debug(f"Error creating visual report for {image_path}: {str(e)}")
        return None

def find_image_files(directory, recursive=True):
    """Find all image files in a directory."""
    image_extensions = ('.jpg', '.jpeg', '.png', '.bmp', '.gif', '.tiff', '.tif', '.webp')
    image_files = []
    
    if recursive:
        for root, _, files in os.walk(directory):
            for file in files:
                if file.lower().endswith(image_extensions):
                    image_files.append(os.path.join(root, file))
    else:
        for file in os.listdir(directory):
            if os.path.isfile(os.path.join(directory, file)) and file.lower().endswith(image_extensions):
                image_files.append(os.path.join(directory, file))
    
    return image_files

def analyze_images(directory, sensitivity='medium', recursive=True, output_dir=None, max_workers=None,
                   learned=False):
    """
    Analyze all images in a directory for steganography.
    
    Args:
        directory: Directory to scan
        sensitivity: 'low', 'medium', or 'high'
        recursive: Whether to scan subdirectories
        output_dir: Directory to save visual reports
        max_workers: Number of worker processes
        learned: Also run the learned detector (see analyze_image)
        
    Returns:
        List of suspicious image details
    """
    # Find all image files
    image_files = find_image_files(directory, recursive)
    if not image_files:
        logging.warning("No image files found!")
        return []
    
    logging.info(f"Found {len(image_files)} image files to analyze")
    
    # Create output directory if specified
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)
        logging.info(f"Visual reports will be saved to: {output_dir}")
    
    # Prepare input arguments for workers
    input_args = [(file_path, sensitivity, output_dir, learned) for file_path in image_files]
    
    suspicious_images = []
    
    # Process files in parallel
    with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as executor:
        # Colorful progress bar
        results = []
        futures = {executor.submit(process_file, arg): arg[0] for arg in input_args}
        
        with tqdm(
            total=len(image_files),
            desc=f"{colorama.Fore.RED}Analyzing images for steganography{colorama.Style.RESET_ALL}",
            unit="file",
            bar_format="{desc}: {percentage:3.0f}%|{bar:30}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}, {rate_fmt}]",
            colour="red"
        ) as pbar:
            for future in concurrent.futures.as_completed(futures):
                file_path = futures[future]
                try:
                    result = future.result()
                    results.append(result)
                    
                    # Update progress
                    pbar.update(1)
                    
                    # Add to suspicious images if applicable
                    if result['suspicious']:
                        suspicious_images.append(result)
                        logging.info(f"Suspicious image found: {file_path} (confidence: {result['confidence']:.1f}%)")
                except Exception as e:
                    logging.error(f"Error analyzing {file_path}: {str(e)}")
                    pbar.update(1)
    
    # Sort suspicious images by confidence
    suspicious_images.sort(key=lambda x: x['confidence'], reverse=True)
    
    logging.info(f"Analysis complete. Found {len(suspicious_images)} suspicious images")
    return suspicious_images

def main():
    print_banner()
    
    # Check for 'q' command to quit
    if len(sys.argv) == 2 and sys.argv[1].lower() == 'q':
        print(f"{colorama.Fore.YELLOW}Exiting RAT Finder. Stay vigilant!{colorama.Style.RESET_ALL}")
        sys.exit(0)
    
    parser = argparse.ArgumentParser(
        description='RAT Finder: Steganography Detection Tool (v0.3.0)',
        epilog='Part of the 2PAC toolkit - Created by Richard Young'
    )
    
    # Main action
    parser.add_argument('directory', nargs='?', help='Directory to search for images')
    parser.add_argument('--check-file', type=str, help='Check a specific file for steganography')
    
    # Options
    parser.add_argument('--sensitivity', type=str, choices=['low', 'medium', 'high'], default='medium',
                       help='Set detection sensitivity level (default: medium)')
    parser.add_argument('--learned', action='store_true',
                        help='Also run the learned detector (sees LSB matching and adaptive hiding; '
                             'reliable only on photos like its training set, so it never decides)')
    parser.add_argument('--non-recursive', action='store_true', help='Only search in the specified directory, not subdirectories')
    parser.add_argument('--output', type=str, help='Save list of suspicious files to this file')
    parser.add_argument('--visual-reports', type=str, help='Directory to save visual analysis reports')
    parser.add_argument('--workers', type=int, default=None, help='Number of worker processes (default: CPU count)')
    parser.add_argument('--verbose', '-v', action='store_true', help='Enable verbose logging')
    parser.add_argument('--no-color', action='store_true', help='Disable colored output')
    parser.add_argument('--version', action='version', version=f'RAT Finder v{VERSION} by Richard Young')
    
    args = parser.parse_args()
    
    # Setup logging
    setup_logging(args.verbose, args.no_color)
    
    # Handle specific file check mode
    if args.check_file:
        file_path = args.check_file
        if not os.path.exists(file_path):
            logging.error(f"Error: File not found: {file_path}")
            sys.exit(1)
            
        print(f"\n{colorama.Style.BRIGHT}Analyzing file for steganography: {file_path}{colorama.Style.RESET_ALL}\n")
        
        is_suspicious, confidence, details = analyze_image(file_path, args.sensitivity, args.learned)
        
        # Print results
        if is_suspicious:
            print(f"{colorama.Fore.RED}[!] SUSPICIOUS: This image may contain hidden data{colorama.Style.RESET_ALL}")
            print(f"Confidence: {confidence:.1f}%\n")
        else:
            print(f"{colorama.Fore.GREEN}[✓] No steganography detected in this image{colorama.Style.RESET_ALL}")
            print(f"Confidence: {(100 - confidence):.1f}% clean\n")
        
        # Details of analysis
        print(f"{colorama.Fore.CYAN}Detection Details:{colorama.Style.RESET_ALL}")
        
        for analysis_type, results in details.items():
            if isinstance(results, dict) and 'confidence' in results:
                detection_status = f"{colorama.Fore.RED}[DETECTED]" if results['suspicious'] else f"{colorama.Fore.GREEN}[OK]"
                print(f"{detection_status} {analysis_type.replace('_', ' ').title()}: {results['confidence']:.1f}%{colorama.Style.RESET_ALL}")
                
                # Print specific findings
                if 'details' in results and isinstance(results['details'], dict):
                    for key, value in results['details'].items():
                        if key != 'error':
                            print(f"  - {key}: {value}")
        
        # Create visual report if requested
        if args.visual_reports:
            report_path = create_visual_report(file_path, confidence, details, args.visual_reports)
            if report_path:
                print(f"\n{colorama.Fore.CYAN}Visual report saved to: {report_path}{colorama.Style.RESET_ALL}")
        
        sys.exit(0)
    
    # Check if directory is specified
    if not args.directory:
        logging.error("Error: You must specify a directory to scan or use --check-file for a specific file")
        sys.exit(1)
    
    directory = Path(args.directory)
    
    # Verify the directory exists
    if not directory.exists() or not directory.is_dir():
        logging.error(f"Error: {directory} is not a valid directory")
        sys.exit(1)
    
    # Begin analysis
    logging.info(f"Starting steganography analysis with {args.sensitivity} sensitivity")
    logging.info(f"Scanning for images in {directory}")
    
    try:
        suspicious_images = analyze_images(
            directory,
            sensitivity=args.sensitivity,
            recursive=not args.non_recursive,
            output_dir=args.visual_reports,
            max_workers=args.workers,
            learned=args.learned
        )
        
        # Print summary
        if suspicious_images:
            count_str = f"{colorama.Fore.RED}{len(suspicious_images)}{colorama.Style.RESET_ALL}"
            logging.info(f"Found {count_str} suspicious images that may contain hidden data")
            
            # Print top findings
            print("\nTop suspicious images:")
            for i, result in enumerate(suspicious_images[:10]):  # Show top 10
                confidence_color = colorama.Fore.RED if result['confidence'] > 80 else colorama.Fore.YELLOW
                print(f"{i+1}. {result['path']} - Confidence: {confidence_color}{result['confidence']:.1f}%{colorama.Style.RESET_ALL}")
                
            if len(suspicious_images) > 10:
                print(f"... and {len(suspicious_images) - 10} more")
        else:
            logging.info(f"{colorama.Fore.GREEN}No suspicious images found{colorama.Style.RESET_ALL}")
        
        # Save output if requested
        if args.output and suspicious_images:
            with open(args.output, 'w') as f:
                for result in suspicious_images:
                    f.write(f"{result['path']},{result['confidence']:.1f}\n")
            logging.info(f"Saved list of suspicious files to {args.output}")
            
    except KeyboardInterrupt:
        logging.info("Operation cancelled by user")
        sys.exit(130)
    except Exception as e:
        logging.error(f"Error: {str(e)}")
        if args.verbose:
            import traceback
            traceback.print_exc()
        sys.exit(1)
        
    # Add signature at the end
    if not args.no_color:
        signature = f"\n{colorama.Fore.RED}RAT Finder v{VERSION} by Richard Young{colorama.Style.RESET_ALL}"
        tagline = f"{colorama.Fore.YELLOW}\"Uncovering what's hidden in plain sight.\"{colorama.Style.RESET_ALL}"
        print(signature)
        print(tagline)

if __name__ == "__main__":
    main()