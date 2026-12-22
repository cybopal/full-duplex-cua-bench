"""The shop application (PrestaShop): where it is, its test account and its SELECT-only database account."""
import os

from duplexcua.envs.web import image_names
from duplexcua.envs.web.clients import mysql
from duplexcua.envs.web.urls import app_port, service_host

HOST = service_host("shop")
PORT = app_port("shop")
DB_PORT = int(os.environ.get("DUPLEXCUA_WEB_SHOP_DB_PORT", "17733"))
BASE_URL = f"http://{HOST}:{PORT}"
DB_NAME = "prestashop"
RO_USER, RO_PASSWORD = image_names.READ_ONLY_DB_USER, image_names.SHOP_DB_PASSWORD
USER_EMAIL, USER_PASSWORD = "jordan.lee@example.com", "Cedar-Demo-2026"


def Db():
    """A connection with the SELECT-only account."""
    return mysql.Db(user=RO_USER, password=RO_PASSWORD, host=HOST, port=DB_PORT, database=DB_NAME)
