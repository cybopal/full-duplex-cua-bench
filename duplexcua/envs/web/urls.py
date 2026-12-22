"""Where the web applications are reached: host, ports and the mapping of task URLs.

Item cards write URLs against a canonical origin, ``http://localhost:<default port>``. The applications of a
deployment are reached at ``http://<host>:<port>``, where the host is ``$DUPLEXCUA_WEB_APP_HOST`` (default: the
Docker bridge gateway) and the port of an application is ``$DUPLEXCUA_WEB_<APP>_PORT`` (default: the canonical one).
Host-side clients use the same origin unless ``$DUPLEXCUA_WEB_<APP>_URL`` / ``$DUPLEXCUA_WEB_<APP>_HOST`` name
another one. Nothing here changes the process environment.
"""
from __future__ import annotations

import os

ENV_PREFIX = "DUPLEXCUA_WEB_"
APP_HOST = os.environ.get(ENV_PREFIX + "APP_HOST", "172.17.0.1")
DEFAULT_PORTS = {
    "answer": 19300,
    "dining": 19600,
    "finance": 19800,
    "gitea": 13000,
    "mastodon": 19200,
    "mattermost": 15065,
    "moodle": 17000,
    "navidrome": 19400,
    "news": 19500,
    "nextcloud": 14080,
    "openwebui": 19000,
    "peertube": 19100,
    "shop": 17700,
    "travel": 19700,
}


def app_port(app: str) -> int:
    """The port of an application: ``$DUPLEXCUA_WEB_<APP>_PORT``, else its canonical port."""
    return int(os.environ.get(f"{ENV_PREFIX}{app.upper()}_PORT", DEFAULT_PORTS[app]))


def app_url(app: str) -> str:
    """The origin the browser uses for an application."""
    return f"http://{APP_HOST}:{app_port(app)}"


def task_url(app: str, url: str) -> str:
    """A card URL with its canonical origin replaced by the deployment's; path, query and fragment are kept.

    URLs of any other origin are returned unchanged.
    """
    origin = f"http://localhost:{DEFAULT_PORTS[app]}"
    if url == origin or url.startswith((origin + "/", origin + "?", origin + "#")):
        return app_url(app) + url[len(origin):]
    return url


def service_url(app: str) -> str:
    """The origin host-side clients use for an application: ``$DUPLEXCUA_WEB_<APP>_URL``, else :func:`app_url`."""
    return os.environ.get(f"{ENV_PREFIX}{app.upper()}_URL", app_url(app)).rstrip("/")


def data_dir(app: str) -> str:
    """The host directory with an application's data, for a deployment that keeps it there and not in the images:
    ``$DUPLEXCUA_WEB_<APP>_DATA``, else ``<app>`` in the work directory ``$DUPLEXCUA_WEB_WORK_DIR``."""
    return os.environ.get(f"{ENV_PREFIX}{app.upper()}_DATA",
                          os.path.join(os.environ.get(ENV_PREFIX + "WORK_DIR", "work"), app))


def service_host(app: str) -> str:
    """The host of an application's services: ``$DUPLEXCUA_WEB_<APP>_HOST``, else the application host."""
    return os.environ.get(f"{ENV_PREFIX}{app.upper()}_HOST", APP_HOST)
