"""The travel application (QloApps hotel booking): where it is, its test account, its SELECT-only database account."""
import os

from duplexcua.envs.web import image_names
from duplexcua.envs.web.clients import mysql
from duplexcua.envs.web.urls import app_port, service_host

HOST = service_host("travel")
PORT = app_port("travel")
DB_PORT = int(os.environ.get("DUPLEXCUA_WEB_TRAVEL_DB_PORT", "19733"))
BASE_URL = f"http://{HOST}:{PORT}"
DB_NAME = "qloapps"
RO_USER, RO_PASSWORD = image_names.READ_ONLY_DB_USER, image_names.TRAVEL_DB_PASSWORD
USER_EMAIL, USER_PASSWORD = "jordan.lee@example.com", "Cedar-Demo-2026"
# The website's fixed "today"; the browser clock is set to the same day at login.
TODAY = os.environ.get("DUPLEXCUA_WEB_TRAVEL_TODAY", "2027-06-15")


def Db():
    """A connection with the SELECT-only account."""
    return mysql.Db(user=RO_USER, password=RO_PASSWORD, host=HOST, port=DB_PORT, database=DB_NAME)
