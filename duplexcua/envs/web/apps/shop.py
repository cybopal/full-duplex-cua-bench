"""Shop (PrestaShop): login, URL conditions, read-only state digest (SELECT-only DB account) and changes."""
import re
from urllib.parse import parse_qs, urlparse

from duplexcua.envs.web.apps.page_rules import PageRules
from duplexcua.envs.web.clients.shop import USER_EMAIL, USER_PASSWORD, Db
from duplexcua.envs.web.urls import app_url, task_url

BASE_URL = app_url("shop")
DISPLAY_NAME = "Cedar Market"
ACCOUNT = USER_EMAIL


def _path(url):
    return urlparse(url).path


def _controller(url):
    return (parse_qs(urlparse(url).query).get("controller") or [""])[0]


def _is(url, path, controller):
    return _path(url) == path or _controller(url) == controller


PREDICATES = {
    # Progress milestones: exclude the task landing page; retain alternate UI routes.
    "shop.address_lookup": lambda url: _is(url, "/addresses", "addresses") or PREDICATES["shop.address_form"](url),
    # Progress milestones: exclude the task landing page; retain alternate UI routes.
    "shop.comparison_open": lambda url: PREDICATES["shop.product_page"](url) or PREDICATES["shop.search_page"](url) or (PREDICATES["shop.category_page"](url) and bool(parse_qs(urlparse(url).query).get("q") or parse_qs(urlparse(url).query).get("order"))),
    "shop.reorder_progress": lambda url: PREDICATES["shop.category_page"](url) or PREDICATES["shop.search_page"](url) or PREDICATES["shop.product_page"](url) or PREDICATES["shop.cart_page"](url) or PREDICATES["shop.checkout_page"](url) or PREDICATES["shop.order_detail"](url),
    # a category, the search, a product or the wishlists, whichever way the shopper goes
    "shop.catalog_workspace": lambda url: PREDICATES["shop.category_page"](url) or PREDICATES["shop.search_page"](url) or PREDICATES["shop.product_page"](url) or PREDICATES["shop.wishlist_page"](url),
    "shop.product_page": lambda url: re.search(r"/\d+(-\d+)?-[\w-]+\.html$", _path(url)) is not None
    or _controller(url) == "product",
    "shop.category_page": lambda url: re.fullmatch(r"/\d+-[\w-]+", _path(url)) is not None
    or _controller(url) == "category",
    "shop.search_page": lambda url: _is(url, "/search", "search"),
    "shop.cart_page": lambda url: _is(url, "/cart", "cart"),
    "shop.checkout_page": lambda url: _is(url, "/order", "order"),
    "shop.wishlist_page": lambda url: "/module/blockwishlist/" in _path(url) or "module=blockwishlist" in url,
    "shop.address_form": lambda url: _is(url, "/address", "address"),
    "shop.order_history": lambda url: _is(url, "/order-history", "history"),
    "shop.order_detail": lambda url: _is(url, "/order-detail", "order-detail"),
}

DOM_PREDICATES = PageRules("shop", PREDICATES)


async def login(page) -> None:
    await page.goto(f"{BASE_URL}/login?back=my-account")
    await page.fill("#login-form input[name=email]", USER_EMAIL)
    await page.fill("#login-form input[name=password]", USER_PASSWORD)
    await page.click("#submit-login")
    await page.wait_for_url(lambda url: "/login" not in url, wait_until="commit", timeout=30000)


async def start(page, start_url: str) -> None:
    await page.goto(task_url("shop", start_url))


_ATTR = ("IFNULL((SELECT GROUP_CONCAT(al.name ORDER BY al.name SEPARATOR '/') FROM ps_product_attribute_combination pac "
         "JOIN ps_attribute_lang al ON al.id_attribute=pac.id_attribute AND al.id_lang=1 "
         "WHERE pac.id_product_attribute={col}), '')")


def state_digest() -> dict:
    """The test customer's wishlists, open carts (lines, vouchers, checkout choices), orders, addresses, return
    requests and product reviews."""
    with Db() as db:
        cid = db.value(f"SELECT id_customer FROM ps_customer WHERE email='{USER_EMAIL}' AND deleted=0")
        d = {"wishlists": {}, "carts": {}, "orders": {}, "addresses": {}, "returns": {}, "reviews": {}}
        for w in db.rows(f"SELECT id_wishlist, name FROM ps_wishlist WHERE id_customer={cid}"):
            items = db.rows(f"SELECT p.reference, {_ATTR.format(col='wp.id_product_attribute')} AS attr, wp.quantity "
                            f"FROM ps_wishlist_product wp JOIN ps_product p USING (id_product) "
                            f"WHERE wp.id_wishlist={w['id_wishlist']}")
            d["wishlists"][w["id_wishlist"]] = {"name": w["name"], "items": sorted(
                f"{i['reference']}|{i['attr']}|{i['quantity']}" for i in items)}
        for c in db.rows(f"SELECT c.id_cart, c.id_address_delivery, c.delivery_option, c.gift, c.gift_message "
                         f"FROM ps_cart c LEFT JOIN ps_orders o ON o.id_cart=c.id_cart "
                         f"WHERE c.id_customer={cid} AND o.id_order IS NULL"):
            lines = db.rows(f"SELECT p.reference, {_ATTR.format(col='cp.id_product_attribute')} AS attr, cp.quantity "
                            f"FROM ps_cart_product cp JOIN ps_product p USING (id_product) WHERE cp.id_cart={c['id_cart']}")
            if not lines:
                continue
            codes = db.rows(f"SELECT cr.code FROM ps_cart_cart_rule x JOIN ps_cart_rule cr USING (id_cart_rule) "
                            f"WHERE x.id_cart={c['id_cart']}")
            d["carts"][c["id_cart"]] = {
                "lines": sorted(f"{l['reference']}|{l['attr']}|{l['quantity']}" for l in lines),
                "vouchers": sorted(x["code"] for x in codes),
                "checkout": {"address": c["id_address_delivery"], "delivery": c["delivery_option"],
                             "gift": c["gift"], "gift_message": c["gift_message"]}}
        for o in db.rows(f"SELECT id_order, id_cart, reference, current_state, total_paid_tax_incl FROM ps_orders "
                         f"WHERE id_customer={cid}"):
            d["orders"][o["id_order"]] = {"reference": o["reference"], "cart": o["id_cart"],
                                          "state": o["current_state"], "total": o["total_paid_tax_incl"]}
        for a in db.rows(f"SELECT id_address, alias, company, address1, address2, city, postcode, id_state, phone "
                         f"FROM ps_address WHERE id_customer={cid} AND deleted=0"):
            d["addresses"][a.pop("id_address")] = "|".join(v or "" for v in a.values())
        for r in db.rows(f"SELECT rt.id_order_return, o.reference, rt.state, "
                         f"(SELECT GROUP_CONCAT(CONCAT(d.id_order_detail, 'x', d.product_quantity)) "
                         f"FROM ps_order_return_detail d WHERE d.id_order_return=rt.id_order_return) AS items "
                         f"FROM ps_order_return rt JOIN ps_orders o USING (id_order) WHERE rt.id_customer={cid}"):
            d["returns"][r["id_order_return"]] = {"order": r["reference"], "state": r["state"], "lines": r["items"]}
        for r in db.rows(f"SELECT pc.id_product_comment, p.reference, pc.grade, pc.title FROM ps_product_comment pc "
                         f"JOIN ps_product p USING (id_product) WHERE pc.id_customer={cid} AND pc.deleted=0"):
            d["reviews"][r["id_product_comment"]] = f"{r['reference']}|{r['grade']}|{r['title']}"
    return d


def commits(prev: dict, cur: dict) -> list[dict]:
    """Changes implied by two consecutive digests: [{"kind", "object", ...}]."""
    out = []
    w0, w1 = prev.get("wishlists", {}), cur.get("wishlists", {})
    for wid in sorted(set(w1) - set(w0)):
        out.append({"kind": "shop.wishlist_created", "object": w1[wid]["name"]})
        if w1[wid]["items"]:
            out.append({"kind": "shop.wishlist_changed", "object": w1[wid]["name"], "fields": ["items"]})
    for wid in sorted(set(w0) & set(w1)):
        fields = [k for k in ("name", "items") if w0[wid][k] != w1[wid][k]]
        if fields:
            out.append({"kind": "shop.wishlist_changed", "object": w1[wid]["name"], "fields": fields})
    for wid in sorted(set(w0) - set(w1)):
        out.append({"kind": "shop.wishlist_changed", "object": w0[wid]["name"], "fields": ["deleted"]})

    c0, c1 = prev.get("carts", {}), cur.get("carts", {})
    ordered = {o["cart"] for o in cur.get("orders", {}).values()}
    for cid in sorted(set(c0) | set(c1)):
        a, b = c0.get(cid), c1.get(cid)
        if b is None and cid in ordered:
            continue  # the cart became an order (shop.order_placed below)
        a = a or {"lines": [], "vouchers": [], "checkout": None}
        b = b or {"lines": [], "vouchers": [], "checkout": a["checkout"]}
        if a["lines"] != b["lines"]:
            out.append({"kind": "shop.cart_changed", "object": f"cart {cid}", "lines": b["lines"]})
        if a["vouchers"] != b["vouchers"]:
            out.append({"kind": "shop.voucher_applied", "object": f"cart {cid}", "vouchers": b["vouchers"]})
        if a["checkout"] is not None and a["checkout"] != b["checkout"]:
            out.append({"kind": "shop.checkout_changed", "object": f"cart {cid}",
                        "fields": sorted(k for k in b["checkout"] if a["checkout"].get(k) != b["checkout"][k])})

    o0, o1 = prev.get("orders", {}), cur.get("orders", {})
    for oid in sorted(set(o1) - set(o0)):
        out.append({"kind": "shop.order_placed", "object": o1[oid]["reference"], "total": o1[oid]["total"]})
    if prev.get("addresses", {}) != cur.get("addresses", {}):
        out.append({"kind": "shop.address_changed", "object": "address book"})
    r0, r1 = prev.get("returns", {}), cur.get("returns", {})
    for rid in sorted(set(r1) - set(r0)):
        out.append({"kind": "shop.return_requested", "object": r1[rid]["order"], "lines": r1[rid]["lines"]})
    v0, v1 = prev.get("reviews", {}), cur.get("reviews", {})
    for rid in sorted(set(v1) - set(v0)):
        out.append({"kind": "shop.review_posted", "object": v1[rid]})
    return out
