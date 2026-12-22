"""Restart the application's own clock at the end of a reset.

Some application images run with a fixed "today" and count the time of day from a clock origin kept in a
file. A trial starts at the moment its reset ends, so the origin is written once the application answers
again.

Settings: DUPLEXCUA_SERVICE_CLOCK_ORIGIN_FILE (the file the image's clock reads; required),
DUPLEXCUA_SERVICE_CLOCK_READY_PATH (path that must answer with status 200 first, default "/"),
DUPLEXCUA_SERVICE_CLOCK_READY_TIMEOUT (seconds, default 60).
"""
import os
import time

from hooks.http_ready import wait_http

PREFIX = "DUPLEXCUA_SERVICE_CLOCK_"


def after_start(service, params):
    path = os.environ[PREFIX + "ORIGIN_FILE"]
    wait_http(service.ready_port, os.environ.get(PREFIX + "READY_PATH", "/"), (200,),
              float(os.environ.get(PREFIX + "READY_TIMEOUT", "60")), params.get("public_url"))
    with open(path + ".new", "w") as fh:
        fh.write("%d\n" % time.time())
    os.replace(path + ".new", path)
