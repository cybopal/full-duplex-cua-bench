"""What a reset of each application takes besides the environment service's own work.

The environment service of an application image (env-api v1) restores the data, restarts the application and
runs every step that needs the inside of a container. What is left for the trial process is listed here, as a
:class:`ResetPlan` per application: the parameters the reset request carries, where a value the reset returns
is stored, and the requests that prove the application is reachable from this host before a trial starts.
Facts that belong to an image or its seed (a token, an account) are not written here: a plan names them as
``{parameter}`` and the deployment supplies the values (:class:`AppEndpoint.params`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Union


@dataclass(frozen=True)
class AppEndpoint:
    """Where one deployed application is reached.

    ``url`` is the application's origin and ``control_url`` the origin of its environment service, both as
    seen from this process. ``project`` is the compose project name (informational). ``params`` holds the
    values the application's reset plan refers to.
    """

    app: str
    url: str
    control_url: str
    project: str | None = None
    params: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Http:
    """An HTTP request that must succeed. Redirects are not followed.

    ``ok``: the accepted statuses; None accepts every status below 400. ``contains``: text the body must
    contain. ``port``: the parameter that holds the port to ask, on the application's host, instead of the
    application's own.
    ``bearer`` and ``basic`` (user, password) add an ``Authorization`` header.
    """

    path: str = "/"
    method: str = "GET"
    ok: frozenset[int] | None = None
    contains: str | None = None
    port: str | None = None
    form: Mapping[str, str] | None = None
    headers: Mapping[str, str] = field(default_factory=dict)
    bearer: str | None = None
    basic: tuple[str, str] | None = None


@dataclass(frozen=True)
class ImapGreeting:
    """The IMAP server on the application's host, port ``{imap_port}``, must greet with ``* OK``."""

    timeout_s: float = 5.0


Probe = Union[Http, ImapGreeting]


@dataclass(frozen=True)
class Ready:
    """Poll until every probe succeeds in the same round; fail after ``timeout_s``."""

    timeout_s: float
    poll_s: float
    probes: tuple[Probe, ...]


@dataclass(frozen=True)
class ResetPlan:
    """One application's reset, as far as the trial process is concerned.

    ``steps``: readiness checks from this host, after the service reported ready. ``control_timeout_s``:
    time limit of the reset request, when it differs from the provider's. ``params``: endpoint parameters
    sent with the reset request, next to ``public_url``. ``outputs``: values the reset returns and the files,
    below the provider's work directory, they are stored in (readable by the owner only).
    """

    steps: tuple[Ready, ...]
    control_timeout_s: float | None = None
    params: tuple[str, ...] = ()
    outputs: Mapping[str, str] = field(default_factory=dict)


def _ready(timeout_s: float, poll_s: float, *probes: Probe) -> Ready:
    return Ready(timeout_s, poll_s, probes)


OK_200 = frozenset({200})

RESET_PLANS: Mapping[str, ResetPlan] = {
    "answer": ResetPlan((_ready(60, 0.2, Http("/answer/api/v1/siteinfo", contains='"code":200')),)),
    "dining": ResetPlan((_ready(60, 0.3, Http("/", ok=OK_200)),)),
    # The reset issues an API token for the final-state checks; the finance client reads it from this file.
    "finance": ResetPlan((_ready(120, 0.3, Http("/login", ok=frozenset({200, 302}))),),
                         control_timeout_s=360, params=("token_user",),
                         outputs={"api_token": "scratch/finance/jordan.token"}),
    "gitea": ResetPlan((_ready(60, 0.3, Http("/api/v1/version")),)),
    "mail": ResetPlan((_ready(90, 1.0, Http("/"), ImapGreeting()),), control_timeout_s=120),
    "mastodon": ResetPlan((_ready(120, 0.2, Http("/api/v1/timelines/home?limit=1", bearer="{ready_token}",
                                                 contains='"id"')),)),
    "mattermost": ResetPlan((_ready(90, 0.3, Http("/api/v4/system/ping")),)),
    "moodle": ResetPlan((_ready(300, 0.3, Http(
        "/webservice/rest/server.php", method="POST", contains='"siteurl"',
        form={"wstoken": "{ready_token}", "wsfunction": "core_webservice_get_site_info",
              "moodlewsrestformat": "json"})),)),
    "navidrome": ResetPlan((_ready(60, 0.2, Http("/rest/ping?f=json", contains="subsonic-response")),)),
    "news": ResetPlan((_ready(60, 0.2, Http("/wp-json/", contains='"name":"{site_name}"')),)),
    "nextcloud": ResetPlan((_ready(
        120, 0.3,
        Http("/status.php", contains='"installed":true,"maintenance":false'),
        Http("/remote.php/dav/files/{user}/", method="PROPFIND", headers={"Depth": "0"},
             basic=("{user}", "{user_password}"))),),
        # The reset issues app passwords for the state reader; the nextcloud client reads them from this file.
        params=("user_password",), outputs={"app_passwords": "scratch/nextcloud/app_passwords.json"}),
    "openwebui": ResetPlan((_ready(120, 0.3, Http("/health"), Http("/v1/models", port="mock_port")),)),
    "peertube": ResetPlan((_ready(120, 0.3, Http("/api/v1/config", contains='"serverVersion"')),)),
    "shop": ResetPlan((_ready(60, 0.3, Http("/", ok=OK_200)),)),
    "travel": ResetPlan((_ready(60, 0.3, Http("/index.php", ok=OK_200)),)),
}
