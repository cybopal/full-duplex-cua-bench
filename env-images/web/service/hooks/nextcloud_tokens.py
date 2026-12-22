"""Issue app passwords for the state reader at the end of a reset.

The seed holds no app passwords. A reader that signs in with an account's login password makes the server verify
that password on every request, which slows a state reading down several times and loads the server the trial
runs on; an app password is verified by a lookup. The reset parameter ``user_password`` is the login password of
the seeded accounts. The output ``app_passwords`` is a JSON object: account -> app password.

Settings: DUPLEXCUA_SERVICE_APP_PASSWORD_USERS (the accounts, comma separated), DUPLEXCUA_SERVICE_APP_PASSWORD_NAME
(the name the app passwords are listed under).
"""
import json
import os
import subprocess

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nextcloud_tokens.php")
PREFIX = "DUPLEXCUA_SERVICE_APP_PASSWORD_"
WEB_USER = 33  # www-data
TIMEOUT = 120


def after_start(service, params):
    if "user_password" not in params:
        raise ValueError("the reset needs the parameter user_password")
    users = [user for user in os.environ[PREFIX + "USERS"].split(",") if user]
    request = {"users": users, "password": params["user_password"],
               "name": os.environ.get(PREFIX + "NAME", "environment-check")}
    done = subprocess.run(["php", "-d", "memory_limit=512M", SCRIPT], input=json.dumps(request).encode(),
                          user=WEB_USER, group=WEB_USER, extra_groups=[], cwd="/var/www/html",
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=TIMEOUT)
    try:
        tokens = json.loads(done.stdout.splitlines()[-1]) if done.returncode == 0 else {}
    except (IndexError, ValueError):
        tokens = {}
    if set(tokens) != set(users):
        raise RuntimeError("could not issue the app passwords (status %d): %s"
                           % (done.returncode, done.stderr.decode(errors="replace").strip()[-500:]))
    return {"app_passwords": json.dumps(tokens, sort_keys=True)}
