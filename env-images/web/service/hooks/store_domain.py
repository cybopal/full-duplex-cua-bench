"""Write the application's public domain into a store database restored from the seed.

The store redirects every request to the domain it has stored, and the seed cannot know under which address a
deployment publishes the store. The domain is the host and port of the reset parameter ``public_url``.

Settings: DUPLEXCUA_SERVICE_STORE_DATABASE and DUPLEXCUA_SERVICE_STORE_PREFIX (table prefix, without the
underscore). The database root password is read from this container's MARIADB_ROOT_PASSWORD.
"""
import os
import re
import subprocess
from urllib.parse import urlsplit

DOMAIN = re.compile(r"[a-zA-Z0-9.-]+(:[0-9]{1,5})?")  # safe to write into SQL
NAME = re.compile(r"[A-Za-z0-9_]+")
CLIENT = ("sh", "-c", 'exec mariadb -uroot -p"$MARIADB_ROOT_PASSWORD" "$1"', "--")
SQL = ("UPDATE {prefix}_shop_url SET domain='{domain}', domain_ssl='{domain}';\n"
       "UPDATE {prefix}_configuration SET value='{domain}' "
       "WHERE name IN ('PS_SHOP_DOMAIN', 'PS_SHOP_DOMAIN_SSL');\n")


def after_start(service, params):
    database = os.environ["DUPLEXCUA_SERVICE_STORE_DATABASE"]
    prefix = os.environ["DUPLEXCUA_SERVICE_STORE_PREFIX"]
    domain = urlsplit(params.get("public_url", "")).netloc
    if not DOMAIN.fullmatch(domain):
        raise ValueError("the reset needs the parameter public_url with a plain host[:port], got %r"
                         % params.get("public_url"))
    if not (NAME.fullmatch(database) and NAME.fullmatch(prefix)):
        raise ValueError("invalid store database settings")
    subprocess.run([*CLIENT, database], input=SQL.format(prefix=prefix, domain=domain).encode(), check=True,
                   stdout=subprocess.DEVNULL)
