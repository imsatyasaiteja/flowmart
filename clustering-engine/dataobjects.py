import pydantic
import torch
import enum


class Capability(enum.StrEnum):
    SUSPICIOUS = "suspicious"
    UNTRUSTED = "untrusted"
    PRIVILEGED = "privileged"


class SessionData(pydantic.BaseModel):
    session_id: str

    # Temporal
    session_duration_seconds: float
    request_rate_per_minute: float

    # Volume
    total_requests: int
    distinct_pages_visited: int
    distinct_categories_visited: int

    # Navigation depth
    added_to_cart: bool
    logged_in: bool
    checkout_initiated: bool

    # Technical fingerprint
    is_browser_user_agent: bool
    has_mouse_movement: bool
    has_standard_headers: bool
    attempted_restricted_access: bool = False
    forbidden_access_count: int = 0
    follows_robots_txt: bool = True

    def to_feature_vector(self) -> torch.Tensor:
        return torch.tensor(
            [
                self.session_duration_seconds,
                self.request_rate_per_minute,
                self.total_requests,
                self.distinct_pages_visited,
                self.distinct_categories_visited,
                float(self.added_to_cart),
                float(self.logged_in),
                float(self.checkout_initiated),
                float(self.is_browser_user_agent),
                float(self.has_mouse_movement),
                float(self.has_standard_headers),
                float(self.attempted_restricted_access),
                float(self.forbidden_access_count),
                float(self.follows_robots_txt),
            ],
            dtype=torch.float32,
        )
