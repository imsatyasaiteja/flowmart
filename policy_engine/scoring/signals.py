"""Scoring signals — pure functions, no I/O."""

import hashlib
import math
from collections import Counter
from typing import Sequence

_HUMAN_TIMING_DIST = [0.05, 0.20, 0.35, 0.25, 0.10, 0.05]
_HUMAN_TIMING_BUCKETS = [1.0, 3.0, 10.0, 30.0, 60.0, float("inf")]


def shannon_entropy(values: Sequence) -> float:
    if not values:
        return 0.0
    counts = Counter(values)
    total = len(values)
    return -sum((c / total) * math.log2(c / total) for c in counts.values() if c > 0)


def _bucket_timings(intervals_ms: Sequence[float]) -> list[float]:
    buckets = [0] * len(_HUMAN_TIMING_BUCKETS)
    for ms in intervals_ms:
        secs = ms / 1000.0
        for i, threshold in enumerate(_HUMAN_TIMING_BUCKETS):
            if secs <= threshold:
                buckets[i] += 1
                break
    total = sum(buckets)
    if total == 0:
        return [1.0 / len(buckets)] * len(buckets)
    return [b / total for b in buckets]


def kl_divergence(intervals_ms: Sequence[float]) -> float:
    if len(intervals_ms) < 2:
        return 0.0
    session_dist = _bucket_timings(intervals_ms)
    eps = 1e-9
    return max(0.0, sum(
        max(p, eps) * math.log(max(p, eps) / max(q, eps))
        for p, q in zip(session_dist, _HUMAN_TIMING_DIST)
    ))


def compute_fingerprint(user_agent: str, accept_language: str, accept_encoding: str) -> str:
    raw = f"{user_agent}|{accept_language}|{accept_encoding}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def compute_trust_score(
    current_trust: float,
    timing_entropy: float,
    kl_timing: float,
    resource_ratio: float,
    path_entropy: float,
    has_valid_token: bool,
    enforcement_active: bool,
    has_mouse_movement: bool = False,
    attempted_restricted_access: bool = False,
    alpha: float = 0.3,
) -> float:
    timing_score   = min(100.0, timing_entropy * 40.0)
    kl_score       = max(0.0, 100.0 - kl_timing * 40.0)
    resource_score = min(100.0, 50.0 + (resource_ratio - 3.0) * 5.0) if resource_ratio >= 3.0 \
                     else resource_ratio * 16.67
    path_score     = min(100.0, path_entropy * 18.0)

    # Browser behaviour bonuses / penalties
    mouse_bonus    = 8.0 if has_mouse_movement else 0.0
    recon_penalty  = 30.0 if attempted_restricted_access else 0.0
    token_bonus    = 10.0 if (enforcement_active and has_valid_token) else 0.0

    target = (
        0.25 * timing_score
        + 0.25 * kl_score
        + 0.25 * resource_score
        + 0.25 * path_score
        + mouse_bonus
        + token_bonus
        - recon_penalty
    )
    target = min(100.0, max(0.0, target))
    return round((1 - alpha) * current_trust + alpha * target, 2)
