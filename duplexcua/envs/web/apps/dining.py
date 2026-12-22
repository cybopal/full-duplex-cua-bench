"""Dining (TastyIgniter): login, URL conditions, read-only state digest (SELECT-only DB account) and changes.

The cart lives in the PHP session, so the digest covers what the database shows: the test user's placed orders
(status > 0; the status-0 draft that exists while the checkout page is open is left out), reservations, reviews and
saved addresses (with the default one). The site's "today" is fixed; login() sets the browser clock to the same day.
"""
import datetime
import re
from urllib.parse import urlparse

from duplexcua.envs.web.apps.page_rules import PageRules
from duplexcua.envs.web.clients.dining import (CANCELED_ORDER, CANCELED_RESERVATION, TODAY, USER_EMAIL,
                                                USER_PASSWORD, Db, addresses, customer_id, placed_orders,
                                                reservations, reviews)
from duplexcua.envs.web.urls import app_url, task_url

BASE_URL = app_url("dining")
INSTALLS_CLOCK = True  # login() installs the browser clock
DISPLAY_NAME = "Cedar Eats"
ACCOUNT = USER_EMAIL


def _path(url):
    return urlparse(url).path.rstrip("/") or "/"


PREDICATES = {
    # Progress milestones: exclude the task landing page; retain alternate UI routes.
    "dining.restaurant_open": lambda url: PREDICATES["dining.menu_page"](url) or PREDICATES["dining.reservation_page"](url),
    # the list of past orders or an order's detail page (an order may be opened directly)
    "dining.order_lookup": lambda url: PREDICATES["dining.account_orders"](url) or PREDICATES["dining.order_detail"](url),
    # the reservation form, the list of reservations or a reservation's detail page
    "dining.reservation_workspace": lambda url: PREDICATES["dining.reservation_page"](url) or PREDICATES["dining.account_reservations"](url) or PREDICATES["dining.reservation_detail"](url),
    "dining.locations_page": lambda url: _path(url) == "/locations",
    "dining.menu_page": lambda url: re.fullmatch(r"/[\w-]+/menus(/[\w-]+)?", _path(url)) is not None,
    "dining.checkout_page": lambda url: _path(url) == "/checkout",
    "dining.order_success": lambda url: _path(url).startswith("/checkout/success"),
    "dining.reservation_page": lambda url: re.fullmatch(r"/[\w-]+/reservation", _path(url)) is not None,
    "dining.reservation_success": lambda url: re.fullmatch(r"/[\w-]+/reservation/success(/\w+)?", _path(url)) is not None,
    "dining.account_orders": lambda url: _path(url) == "/account/orders",
    "dining.order_detail": lambda url: re.fullmatch(r"/account/order/\w+", _path(url)) is not None,
    "dining.account_reservations": lambda url: _path(url) == "/account/reservations",
    "dining.reservation_detail": lambda url: re.fullmatch(r"/account/reservation/\w+", _path(url)) is not None,
    "dining.address_book": lambda url: re.fullmatch(r"/account/address(/\d+)?", _path(url)) is not None,
}

_URL_CONDITIONS = {"path_starts": lambda *prefixes: lambda url: _path(url).startswith(prefixes)}
DOM_PREDICATES = PageRules("dining", PREDICATES, _URL_CONDITIONS)


async def login(page) -> None:
    # The server's clock is TODAY 14:00 New York at the reset, then flows; the browser's starts at the same time
    # (TODAY is in June: EDT, UTC-4).
    y, m, d = map(int, TODAY.split("-"))
    await page.context.clock.install(time=datetime.datetime(y, m, d, 18, 0, tzinfo=datetime.timezone.utc))
    await page.goto(f"{BASE_URL}/login")
    await page.fill("#login-form input[type=email]", USER_EMAIL)
    await page.fill("#login-form input[type=password]", USER_PASSWORD)
    await page.click("#login-form button[type=submit]")
    await page.wait_for_url(lambda url: "/login" not in url, wait_until="commit", timeout=30000)


async def start(page, start_url: str) -> None:
    await page.goto(task_url("dining", start_url))


def state_digest() -> dict:
    """The test user's placed orders, reservations, reviews, saved addresses and default address."""
    with Db() as db:
        cid = customer_id(db)
        d = {"orders": {}, "reservations": {}, "reviews": {}, "addresses": {}}
        for o in placed_orders(db, cid, new_only=False):
            d["orders"][o["id"]] = {"location": o["location"], "type": o["type"], "status": o["status"],
                                    "total": o["total"], "address": "|".join(o["address"]),
                                    "lines": [f"{n}|{q}|{'/'.join(opts)}" for n, q, opts, _ in o["lines"]],
                                    "coupons": o["coupons"]}
        for r in reservations(db, cid):
            d["reservations"][r["id"]] = {"location": r["location"], "date": r["date"], "time": r["time"],
                                          "guests": r["guests"], "status": r["status"]}
        for r in reviews(db, cid):
            d["reviews"][r["id"]] = {"on": f"{r['type']}/{r['reviewable']}", "quality": r["quality"],
                                     "delivery": r["delivery"], "service": r["service"]}
        rows, default = addresses(db, cid)
        for a in rows:
            d["addresses"][a["id"]] = "|".join(a[k] for k in ("address_1", "address_2", "city", "state", "postcode",
                                                               "country"))
        d["default_address"] = default
    return d


def commits(prev: dict, cur: dict) -> list[dict]:
    """Changes implied by two consecutive digests: [{"kind", "object", ...}]."""
    out = []
    o0, o1 = prev.get("orders", {}), cur.get("orders", {})
    for oid in sorted(set(o1) - set(o0)):
        o = o1[oid]
        out.append({"kind": "dining.order_placed", "object": f"order {oid} at {o['location']}", "order_type": o["type"],
                    "total": o["total"], "lines": o["lines"]})
    for oid in sorted(set(o0) & set(o1)):
        if o0[oid]["status"] != o1[oid]["status"] and o1[oid]["status"] == CANCELED_ORDER:
            out.append({"kind": "dining.order_canceled", "object": f"order {oid}"})
    r0, r1 = prev.get("reservations", {}), cur.get("reservations", {})
    for rid in sorted(set(r1) - set(r0)):
        r = r1[rid]
        out.append({"kind": "dining.reservation_made", "object": f"reservation {rid} at {r['location']}",
                    "date": r["date"], "time": r["time"], "guests": r["guests"]})
    for rid in sorted(set(r0) & set(r1)):
        if r0[rid]["status"] != r1[rid]["status"] and r1[rid]["status"] == CANCELED_RESERVATION:
            out.append({"kind": "dining.reservation_canceled", "object": f"reservation {rid}",
                        "date": r1[rid]["date"], "time": r1[rid]["time"]})
    v0, v1 = prev.get("reviews", {}), cur.get("reviews", {})
    for vid in sorted(set(v1) - set(v0)):
        out.append({"kind": "dining.review_posted", "object": v1[vid]["on"],
                    "ratings": [v1[vid][k] for k in ("quality", "delivery", "service")]})
    a0, a1 = prev.get("addresses", {}), cur.get("addresses", {})
    # (a delivery order also stores its geocoded address as a new row: address_added next to order_placed)
    out += [{"kind": "dining.address_added", "object": f"address {k}", "address": a1[k]} for k in sorted(set(a1) - set(a0))]
    out += [{"kind": "dining.address_deleted", "object": f"address {k}", "address": a0[k]} for k in sorted(set(a0) - set(a1))]
    out += [{"kind": "dining.address_changed", "object": f"address {k}", "address": a1[k]}
            for k in sorted(set(a0) & set(a1)) if a0[k] != a1[k]]
    if "default_address" in prev and prev["default_address"] != cur.get("default_address"):
        out.append({"kind": "dining.default_address_changed", "object": f"address {cur.get('default_address')}"})
    return out
