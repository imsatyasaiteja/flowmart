"""Cosine-similarity clustering — pure functions, no I/O."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Sequence


@dataclass
class Session:
    session_id: str
    features: list[float]
    trust_score: float


@dataclass
class Cluster:
    members: list[str] = field(default_factory=list)
    mean_similarity: float = 0.0
    mean_trust: float = 0.0


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na < 1e-9 or nb < 1e-9:
        return 0.0
    return dot / (na * nb)


def _normalize_features(sessions: list[Session]) -> list[list[float]]:
    if not sessions:
        return []
    dim = len(sessions[0].features)
    result = []
    for d in range(dim):
        vals = [s.features[d] for s in sessions]
        lo, hi = min(vals), max(vals)
        span = hi - lo
        for i, s in enumerate(sessions):
            if i >= len(result):
                result.append([0.0] * dim)
            result[i][d] = 1.0 if span < 1e-9 else (s.features[d] - lo) / span
    return result


def cluster_sessions(sessions: list[Session], sim_threshold: float = 0.85) -> list[Cluster]:
    if len(sessions) < 2:
        return []

    norms = _normalize_features(sessions)
    n = len(sessions)

    # Build adjacency (BFS connected components)
    adj: list[list[int]] = [[] for _ in range(n)]
    sim_matrix: list[list[float]] = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            s = cosine_similarity(norms[i], norms[j])
            sim_matrix[i][j] = sim_matrix[j][i] = s
            if s >= sim_threshold:
                adj[i].append(j)
                adj[j].append(i)

    visited = [False] * n
    clusters: list[Cluster] = []

    for start in range(n):
        if visited[start] or not adj[start]:
            continue
        component: list[int] = []
        queue = [start]
        while queue:
            node = queue.pop()
            if visited[node]:
                continue
            visited[node] = True
            component.append(node)
            queue.extend(adj[node])

        if len(component) < 2:
            continue

        sim_sum = 0.0
        pair_count = 0
        for i in range(len(component)):
            for j in range(i + 1, len(component)):
                sim_sum += sim_matrix[component[i]][component[j]]
                pair_count += 1

        mean_sim = sim_sum / pair_count if pair_count else 0.0
        mean_trust = sum(sessions[i].trust_score for i in component) / len(component)

        clusters.append(Cluster(
            members=[sessions[i].session_id for i in component],
            mean_similarity=mean_sim,
            mean_trust=mean_trust,
        ))

    return clusters


def evaluate_trust_gate(
    cluster: Cluster,
    min_size: int = 5,
    max_mean_trust: float = 60.0,
    min_mean_sim: float = 0.85,
) -> bool:
    return (
        len(cluster.members) >= min_size
        and cluster.mean_trust < max_mean_trust
        and cluster.mean_similarity >= min_mean_sim
    )
