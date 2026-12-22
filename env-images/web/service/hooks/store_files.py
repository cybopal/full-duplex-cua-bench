"""Write the application's public domain into the rewrite rules of a store's files, restored from the seed.

The rules that map a product image's address to its file apply to one host name, the one the seed was made with;
under any other name every product image is missing. The database holds the domain too: ``store_domain``.

Settings: DUPLEXCUA_SERVICE_STORE_REWRITE_FILE (the file with the rules), DUPLEXCUA_SERVICE_STORE_DOMAIN_VARIABLE
(name of the container's environment variable that holds the public host[:port]).
"""
import os
import re

PREFIX = "DUPLEXCUA_SERVICE_STORE_"
DOMAIN = re.compile(r"[a-zA-Z0-9.-]+(:[0-9]{1,5})?")
CONDITION = re.compile(r"^(RewriteCond %\{HTTP_HOST\} \^)\S+(\$)", re.M)


def after_restore(service):
    path = os.environ[PREFIX + "REWRITE_FILE"]
    domain = os.environ.get(os.environ[PREFIX + "DOMAIN_VARIABLE"], "")
    if not DOMAIN.fullmatch(domain):
        raise ValueError("%s must hold a plain host[:port], got %r" % (os.environ[PREFIX + "DOMAIN_VARIABLE"], domain))
    with open(path) as fh:
        text = fh.read()
    text, count = CONDITION.subn(lambda match: match[1] + domain + match[2], text)
    if not count:
        raise ValueError("%s has no rule for a host name" % path)
    with open(path, "w") as fh:
        fh.write(text)
