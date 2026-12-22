"""Names that are baked into the application images: service accounts, their credentials, and a few identifiers.

The images were built before the package had its present name, so these values carry an older prefix. They are part
of the seeded databases and of the service interface (``env-images/web/ENV_API.md``) and can only change together
with the images. They are test credentials of applications that are reachable from the benchmark host alone. This
module is the one place that spells them; the clients (:mod:`duplexcua.envs.web.clients`) add the environment
variables that may override them.
"""

SERVICE_TOKEN_HEADER = "X-FDCUA-Token"  # request header of the environment service

# The administrator most applications were seeded with.
ADMIN_USER = "fdbench-admin"
ADMIN_EMAIL = "fdbench-admin@example.com"
ADMIN_PASSWORD = "Fdbench-Admin-2026"

# Access tokens, issued in the seed.
MASTODON_JORDAN_READ_TOKEN = "fdbenchmastodonjordanread2027"
MASTODON_ADMIN_READ_TOKEN = "fdbenchmastodonadminread2027"
MOODLE_CHECKER_TOKEN = "fdbenchmoodlecheckerreadonly2027"
PEERTUBE_USER_READ_TOKEN = "fdbenchpeertubejordanreadonly2027"
PEERTUBE_CHECKER_TOKEN = "fdbenchpeertubecheckerreadonly2027"

# SELECT-only database accounts.
READ_ONLY_DB_USER = "fdbench_ro"
DINING_DB_PASSWORD = "Fdbench-Dining-RO-2026"
NEWS_DB_PASSWORD = "Fdbench-News-RO-2026"
SHOP_DB_PASSWORD = "Fdbench-Shop-RO-2026"
TRAVEL_DB_PASSWORD = "Fdbench-Travel-RO-2026"
MASTODON_DB_USER, MASTODON_DB_PASSWORD = "fdbench_reader", "fdbench-reader-2027"

NAVIDROME_CLIENT = "fdbench"  # the client name of Subsonic requests; the server registers a player under it
