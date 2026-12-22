"""Standard-library client for the dining application (TastyIgniter).

Read-only queries (the test customer's id, placed orders, reservations, reviews, addresses) with the SELECT-only
database account.
"""
import os

from duplexcua.envs.web import image_names
from duplexcua.envs.web.clients import mysql
from duplexcua.envs.web.clients.mysql import sql_quote
from duplexcua.envs.web.urls import app_port, service_host

HOST = service_host("dining")
PORT = app_port("dining")
DB_PORT = int(os.environ.get("DUPLEXCUA_WEB_DINING_DB_PORT", "19633"))
BASE_URL = f"http://{HOST}:{PORT}"
DB_NAME = "tastyigniter"
RO_USER, RO_PASSWORD = image_names.READ_ONLY_DB_USER, image_names.DINING_DB_PASSWORD
USER_EMAIL, USER_PASSWORD = "jordan.lee@example.com", "Cedar-Demo-2026"
# The site's fixed "today"; the browser clock is set to the same day at login.
TODAY = os.environ.get("DUPLEXCUA_WEB_DINING_TODAY", "2027-06-15")
# Seeded orders / reservations / addresses are ids 1..SEED_* (2027 dates); anything made during a run has a larger id.
SEED_MAX_ORDER, SEED_MAX_RESERVATION, SEED_MAX_ADDRESS = 8, 6, 2
CANCELED_ORDER, CANCELED_RESERVATION = 9, 7


def Db():
    """A connection with the SELECT-only account."""
    return mysql.Db(user=RO_USER, password=RO_PASSWORD, host=HOST, port=DB_PORT, database=DB_NAME)


def customer_id(db, email=USER_EMAIL):
    return int(db.value(f"SELECT customer_id FROM ti_customers WHERE email={sql_quote(email)}"))


def placed_orders(db, cid, new_only=True):
    """Orders the customer has placed (status_id > 0; status 0 rows are the drafts TastyIgniter keeps while the
    checkout page is open). Each: dict with location slug, type, status, total, comment, delivery_comment, payment,
    address (address_1, postcode), lines [(name, qty, sorted option values, comment)], coupons [title]."""
    out = []
    rows = db.rows(f"SELECT o.order_id, o.order_type, o.status_id, o.order_total, o.comment, o.delivery_comment, "
                   f"o.payment, o.hash, l.permalink_slug AS location, a.address_1, a.postcode "
                   f"FROM ti_orders o JOIN ti_locations l ON l.location_id=o.location_id "
                   f"LEFT JOIN ti_addresses a ON a.address_id=o.address_id "
                   f"WHERE o.customer_id={cid} AND o.status_id>0"
                   + (f" AND o.order_id>{SEED_MAX_ORDER}" if new_only else "") + " ORDER BY o.order_id")
    for r in rows:
        oid = r["order_id"]
        lines = []
        for m in db.rows(f"SELECT order_menu_id, name, quantity, comment FROM ti_order_menus WHERE order_id={oid} "
                         f"ORDER BY order_menu_id"):
            values = sorted(v["order_option_name"] for v in db.rows(
                f"SELECT order_option_name FROM ti_order_menu_options WHERE order_menu_id={m['order_menu_id']}"))
            lines.append((m["name"], int(m["quantity"]), values, m["comment"] or ""))
        coupons = [t["title"] for t in db.rows(
            f"SELECT title FROM ti_order_totals WHERE order_id={oid} AND code='coupon'")]
        out.append({"id": int(oid), "location": r["location"], "type": r["order_type"], "status": int(r["status_id"]),
                    "total": float(r["order_total"]), "comment": r["comment"] or "",
                    "delivery_comment": r["delivery_comment"] or "", "payment": r["payment"], "hash": r["hash"],
                    "address": (r["address_1"] or "", r["postcode"] or ""), "lines": lines, "coupons": coupons})
    return out


def reservations(db, cid, new_only=False):
    """Reservations of the customer: dicts with id, location slug, date, time (HH:MM), guests, status, comment, email,
    telephone (the contact details on the booking)."""
    rows = db.rows(f"SELECT r.reservation_id, l.permalink_slug AS location, r.reserve_date, r.reserve_time, "
                   f"r.guest_num, r.status_id, r.comment, r.email, r.telephone FROM ti_reservations r "
                   f"JOIN ti_locations l ON l.location_id=r.location_id WHERE r.customer_id={cid}"
                   + (f" AND r.reservation_id>{SEED_MAX_RESERVATION}" if new_only else "")
                   + " ORDER BY r.reservation_id")
    return [{"id": int(r["reservation_id"]), "location": r["location"], "date": r["reserve_date"],
             "time": r["reserve_time"][:5], "guests": int(r["guest_num"]), "status": int(r["status_id"]),
             "comment": r["comment"] or "", "email": r["email"] or "", "telephone": r["telephone"] or ""}
            for r in rows]


def addresses(db, cid):
    """Saved addresses of the customer: (dicts with id, address_1, address_2, city, state, postcode, country,
    sorted by id; the default address id)."""
    rows = [{"id": int(r["address_id"]), "address_1": r["address_1"] or "", "address_2": r["address_2"] or "",
             "city": r["city"] or "", "state": r["state"] or "", "postcode": r["postcode"] or "",
             "country": r["country"] or ""}
            for r in db.rows(f"SELECT a.address_id, a.address_1, a.address_2, a.city, a.state, a.postcode, "
                             f"c.iso_code_2 AS country FROM ti_addresses a "
                             f"LEFT JOIN ti_countries c ON c.country_id=a.country_id "
                             f"WHERE a.customer_id={cid} ORDER BY a.address_id")]
    default = db.value(f"SELECT address_id FROM ti_customers WHERE customer_id={cid}")
    return rows, (int(default) if default else None)


def reviews(db, cid):
    """Reviews written by the customer: dicts with id, reviewable type and id, quality, delivery, service, text."""
    return [{"id": int(r["review_id"]), "type": r["reviewable_type"], "reviewable": int(r["reviewable_id"]),
             "quality": int(r["quality"]), "delivery": int(r["delivery"]), "service": int(r["service"]),
             "text": r["review_text"] or ""}
            for r in db.rows(f"SELECT review_id, reviewable_type, reviewable_id, quality, delivery, service, "
                             f"review_text FROM ti_igniter_reviews WHERE customer_id={cid} ORDER BY review_id")]
