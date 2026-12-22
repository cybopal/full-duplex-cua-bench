"""Travel (QloApps): login, URL conditions, read-only state digest (SELECT-only DB account) and changes.

The website's "today" is fixed; login() sets the browser clock to the same day, so the search calendar opens at that
month.
"""
import datetime
from urllib.parse import parse_qs, urlparse

from duplexcua.envs.web.apps.page_rules import PageRules
from duplexcua.envs.web.clients.travel import TODAY, USER_EMAIL, USER_PASSWORD, Db
from duplexcua.envs.web.urls import app_url, task_url

BASE_URL = app_url("travel")
INSTALLS_CLOCK = True  # login() installs the browser clock
DISPLAY_NAME = "Cedar Stays"
ACCOUNT = USER_EMAIL


def _q(url, key):
    return (parse_qs(urlparse(url).query).get(key) or [""])[0]


PREDICATES = {
    # the home page's search form, the search results, a room type or the checkout
    "travel.search_workspace": lambda url: (urlparse(url).path in ("/", "/index.php") and not _q(url, "controller")) or PREDICATES["travel.booking_workspace"](url),
    # the booking history or an order's detail page (an order may be opened directly)
    "travel.order_lookup": lambda url: _q(url, "controller") in ("history", "order-detail"),
    # the search results, a room type or the checkout (a room type may be opened directly)
    "travel.booking_workspace": lambda url: _q(url, "controller") in ("category", "product", "order-opc", "order"),
    "travel.search_results": lambda url: _q(url, "controller") == "category",
    "travel.room_page": lambda url: _q(url, "controller") == "product",
    "travel.checkout": lambda url: _q(url, "controller") in ("order-opc", "order")
    or (_q(url, "module") in ("bankwire", "cheque") and _q(url, "controller") == "payment"),
    "travel.payment_page": lambda url: _q(url, "module") in ("bankwire", "cheque") and _q(url, "controller") == "payment",
    "travel.history": lambda url: _q(url, "controller") == "history",
    "travel.order_detail": lambda url: _q(url, "controller") == "order-detail",
}


def _results(category, date_from, date_to, adults):
    """Room search results of one hotel (id_category) for one stay; the search form puts these in the URL."""
    return lambda url: (PREDICATES["travel.search_results"](url) and _q(url, "id_category") == category
                        and _q(url, "date_from") == date_from and _q(url, "date_to") == date_to
                        and _q(url, "occupancy[0][adults]") == adults)


_URL_CONDITIONS = {"results_for": _results}
DOM_PREDICATES = PageRules("travel", PREDICATES, _URL_CONDITIONS)


async def login(page) -> None:
    now = datetime.datetime.now(datetime.timezone.utc)
    y, m, d = map(int, TODAY.split("-"))
    await page.context.clock.install(time=now.replace(year=y, month=m, day=d))
    await page.goto(f"{BASE_URL}/index.php?controller=authentication&back=my-account")
    await page.fill("#email", USER_EMAIL)
    await page.fill("#passwd", USER_PASSWORD)
    await page.click("#SubmitLogin")
    await page.wait_for_url(lambda url: "controller=authentication" not in url, wait_until="commit", timeout=30000)


async def start(page, start_url: str) -> None:
    await page.goto(task_url("travel", start_url))


def state_digest() -> dict:
    """The test customer's open carts (room bookings), orders (rooms, guests, booked-for), cancellation
    requests and messages."""
    with Db() as db:
        cid = db.value(f"SELECT id_customer FROM qlo_customer WHERE email='{USER_EMAIL}' AND deleted=0")
        d = {"carts": {}, "orders": {}, "returns": {}, "messages": {}}
        for b in db.rows(f"SELECT id_cart, id_product, date_from, date_to, adults, children, extra_demands "
                         f"FROM qlo_htl_cart_booking_data WHERE id_customer={cid} AND id_order=0 ORDER BY id"):
            d["carts"].setdefault(b.pop("id_cart"), []).append("|".join(v or "" for v in b.values()))
        for o in db.rows(f"SELECT o.id_order, o.reference, o.current_state, o.module, o.total_paid_tax_incl, "
                         f"(SELECT GROUP_CONCAT(CONCAT(b.id_product, ':', LEFT(b.date_from, 10), '>', LEFT(b.date_to, 10)) "
                         f"ORDER BY b.id) FROM qlo_htl_booking_detail b WHERE b.id_order=o.id_order) AS rooms, "
                         f"(SELECT GROUP_CONCAT(CONCAT(b.adults, '+', b.children, b.child_ages) ORDER BY b.id) "
                         f"FROM qlo_htl_booking_detail b WHERE b.id_order=o.id_order) AS guests, "
                         f"(SELECT GROUP_CONCAT(g.email) FROM qlo_order_customer_guest_detail g "
                         f"WHERE g.id_order=o.id_order) AS booked_for "
                         f"FROM qlo_orders o WHERE o.id_customer={cid}"):
            d["orders"][o.pop("id_order")] = o
        for r in db.rows(f"SELECT rt.id_order_return, o.reference, rt.state, rt.question FROM qlo_order_return rt "
                         f"JOIN qlo_orders o USING (id_order) WHERE rt.id_customer={cid}"):
            d["returns"][r.pop("id_order_return")] = r
        for m in db.rows(f"SELECT m.id_customer_message, o.reference, m.message FROM qlo_customer_message m "
                         f"JOIN qlo_customer_thread t USING (id_customer_thread) "
                         f"LEFT JOIN qlo_orders o ON o.id_order=t.id_order WHERE t.id_customer={cid} AND m.id_employee=0"):
            d["messages"][m.pop("id_customer_message")] = m
    return d


def commits(prev: dict, cur: dict) -> list[dict]:
    """Changes implied by two consecutive digests: [{"kind", "object", ...}]."""
    out = []
    o0, o1 = prev.get("orders", {}), cur.get("orders", {})
    c0, c1 = prev.get("carts", {}), cur.get("carts", {})
    for cid in sorted(set(c0) | set(c1)):
        if c0.get(cid) != c1.get(cid) and (cid in c1 or len(o1) == len(o0)):
            out.append({"kind": "travel.cart_changed", "object": f"cart {cid}", "rooms": c1.get(cid, [])})
    for oid in sorted(set(o1) - set(o0)):
        out.append({"kind": "travel.order_placed", "object": o1[oid]["reference"], "rooms": o1[oid]["rooms"],
                    "guests": o1[oid]["guests"], "booked_for": o1[oid]["booked_for"],
                    "total": o1[oid]["total_paid_tax_incl"]})
    for rid in sorted(set(cur.get("returns", {})) - set(prev.get("returns", {}))):
        r = cur["returns"][rid]
        out.append({"kind": "travel.cancellation_requested", "object": r["reference"], "reason": r["question"]})
    for mid in sorted(set(cur.get("messages", {})) - set(prev.get("messages", {}))):
        m = cur["messages"][mid]
        out.append({"kind": "travel.message_sent", "object": m["reference"], "text": m["message"]})
    return out
