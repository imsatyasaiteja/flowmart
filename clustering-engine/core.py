import polars as pl
import numpy as np
import torch
import matplotlib.pyplot as plt
from sklearn.cluster import DBSCAN
from dataobjects import Capability

FEATURE_COLUMNS = [
    "session_duration_seconds",
    "request_rate_per_minute",
    "total_requests",
    "distinct_pages_visited",
    "distinct_categories_visited",
    "added_to_cart",
    "logged_in",
    "checkout_initiated",
    "is_browser_user_agent",
    "has_mouse_movement",
    "has_standard_headers",
    "attempted_restricted_access",
    "forbidden_access_count",
    "follows_robots_txt",
]


def create_random_test():
    array = np.random.rand(1000, len(FEATURE_COLUMNS))
    df = pl.from_numpy(data=array, schema=FEATURE_COLUMNS)
    df.write_parquet("data.parquet")


def classify_clusters(X: np.ndarray, labels: np.ndarray) -> dict[int, str]:
    unique_labels = set(labels) - {-1}
    if not unique_labels:
        return {-1: Capability.PRIVILEGED.value}

    scores = {}
    for label in unique_labels:
        points = X[labels == label]
        size = len(points)
        variance = ((points - points.mean(axis=0)) ** 2).mean()
        scores[label] = size / (variance + 1e-9)

    median_score = np.median(list(scores.values()))
    classifications = {}
    for label, score in scores.items():
        if score < 0.75 * median_score:
            capability = Capability.PRIVILEGED.value
        elif score <= 1.25 * median_score:
            capability = Capability.SUSPICIOUS.value
        else:
            capability = Capability.UNTRUSTED.value
        classifications[label] = capability

    classifications[-1] = Capability.PRIVILEGED.value

    return classifications


def run_similarity_clustering(X: torch.Tensor, min_samples=25, eps=0.1):

    labels = DBSCAN(min_samples=min_samples, eps=eps).fit_predict(X.numpy())

    return labels


if __name__ == "__main__":
    X = torch.rand((1000, 2))

    labels = run_similarity_clustering(X)

    # Visualize clusters
    plt.figure(figsize=(8, 6))
    plt.scatter(X[:, 0], X[:, 1], c=labels, cmap="viridis")
    plt.title("DBSCAN Clustering")
    plt.xlabel("Feature 1")
    plt.ylabel("Feature 2")
    plt.colorbar()
    plt.show()
