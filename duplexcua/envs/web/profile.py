"""The Web suite's platform profile and the constants of its environment."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

from duplexcua.api import ObservationPolicy, PlatformProfile

WEB_PROFILE = PlatformProfile(
    suite="web",
    prompts="duplexcua.envs.web.prompts",
    initial_observation=True,
    observations=ObservationPolicy(keep=1, folded_text="[snapshot of an earlier turn omitted]",
                                   marker="### Snapshot", drop_initial=True, shape="refold_in_place"),
)


@dataclass(frozen=True)
class WebSettings:
    """Constants of the Web environment.

    ``sample_period_s``: period of the application state sampler. ``final_wait_s``: default wait between the
    two final samples (an application may set its own). ``final_sample_timeout_s``: bound of each final sample
    and of the final probes. ``media_state_timeout_s``: bound of the final media-state read. ``probe_timeout_s``:
    bound of one mid-trial check. ``probe_max_pairs``: most probe pairs per trial, by application (an
    application's API rate limit may require fewer). ``screenshots``: ``file`` stores a screenshot after every
    action; ``hash_only`` keeps only its digest for the no-progress rule, so that no pixels of the application
    are written (a session asks for it with ``SessionInfo.policy.screenshots``).
    """

    sample_period_s: float = 1.0
    final_wait_s: float = 2.0
    final_sample_timeout_s: float = 30.0
    media_state_timeout_s: float = 5.0
    probe_timeout_s: float = 30.0
    probe_max_pairs_default: int = 120
    probe_max_pairs: Mapping[str, int] = field(default_factory=lambda: {"mastodon": 12})
    screenshots: str = "file"


WEB_SETTINGS = WebSettings()
