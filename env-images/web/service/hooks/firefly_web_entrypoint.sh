#!/bin/sh
# Entrypoint of an application image whose environment service is the PHP follower (firefly_web.php): start
# the service next to the application, then run the image's own entrypoint and command.
set -eu
php -S "0.0.0.0:${DUPLEXCUA_SERVICE_PORT:-8877}" /opt/duplexcua/env-service/hooks/firefly_web.php >/dev/null 2>&1 &
exec "$@"
