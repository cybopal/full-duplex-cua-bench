"""Final-state checks for the online shop (PrestaShop).

Each ``check_*`` function takes the parameters of an item's check and returns ``{"passed": bool, "details":
[str, ...], "content": [...]}``: one ``PASS`` / ``FAIL`` line per condition, plus the records of the text
comparisons (:mod:`.textcheck`), each made in the tier of its check id.

State is read from the shop database with a SELECT-only account. Products are named by reference (SKU) and, for
variants, by attribute value name. Free text the user dictates (gift message, return explanation, list name) is
compared after normalising CRLF and HTML entities and collapsing runs of whitespace. A street is Address plus
Address Complement as one line. Postcode, phone and voucher code are compared verbatim. ``forbid_*`` parameters
list earlier values that a user correction replaced; they must not appear in the final state.
"""
from __future__ import annotations

import html
from typing import Any, Mapping

from duplexcua.envs.web.checks import textcheck as T
from duplexcua.envs.web.clients.mysql import DbError, sql_quote
from duplexcua.envs.web.clients.shop import USER_EMAIL, Db
from duplexcua.envs.web.data import check_data



_Result = T.Result


def _norm(text):
    return html.unescape(text or "").replace("\r\n", "\n").strip()


def _ws(text):
    """Dictated text compared with runs of whitespace (incl. line breaks) collapsed: an agent may put an added
    sentence on its own line, which the user did not rule out."""
    return " ".join(_norm(text).split())


def _guard(fn):
    def wrapper(params: Mapping[str, Any]) -> dict[str, Any]:
        try:
            with Db() as db:
                return fn(db, params)
        except (DbError, OSError) as e:
            return {"passed": False, "details": [f"FAIL database error: {e}"]}
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _customer(db):
    return int(db.value(f"SELECT id_customer FROM ps_customer WHERE email={sql_quote(USER_EMAIL)} AND deleted=0"))


_ATTR = ("(SELECT GROUP_CONCAT(al.name ORDER BY al.name SEPARATOR '/') FROM ps_product_attribute_combination pac "
         "JOIN ps_attribute_lang al ON al.id_attribute=pac.id_attribute AND al.id_lang=1 "
         "WHERE pac.id_product_attribute={col})")


def _wishlists(db, cid):
    """{id: {"name", "default", "refs": [reference, ...]}} for the customer's wishlists."""
    out = {}
    for w in db.rows(f"SELECT id_wishlist, name, `default` FROM ps_wishlist WHERE id_customer={cid} ORDER BY id_wishlist"):
        refs = [r["reference"] for r in db.rows(
            f"SELECT p.reference FROM ps_wishlist_product wp JOIN ps_product p USING (id_product) "
            f"WHERE wp.id_wishlist={w['id_wishlist']} ORDER BY wp.id_wishlist_product")]
        out[w["id_wishlist"]] = {"name": w["name"], "default": w["default"] == "1", "refs": refs}
    return out


def _seed_lists_intact(r, lists, seed, exact):
    for name, refs in seed.items():
        found = [w for w in lists.values() if w["name"] == name]
        if exact:
            ok = len(found) == 1 and sorted(found[0]["refs"]) == sorted(refs)
        else:
            ok = len(found) == 1 and set(refs) <= set(found[0]["refs"])
        r.check(ok, f"seed wishlist {name!r} still holds {refs}{' and nothing else' if exact else ''} "
                    f"(got {[w['refs'] for w in found]})")


def _current_cart(db, cid):
    """Latest not-yet-ordered cart of the customer that has products (PrestaShop restores it at login)."""
    return db.value(f"SELECT c.id_cart FROM ps_cart c LEFT JOIN ps_orders o ON o.id_cart=c.id_cart "
                    f"WHERE c.id_customer={cid} AND o.id_order IS NULL AND EXISTS "
                    f"(SELECT 1 FROM ps_cart_product cp WHERE cp.id_cart=c.id_cart) ORDER BY c.id_cart DESC LIMIT 1")


def _lines(rows):
    return sorted((r["reference"], r["attr"] or None, int(r["qty"])) for r in rows)


def _want_lines(lines):
    return sorted((ref, attr or None, int(qty)) for ref, attr, qty in lines)


@_guard
def check_wishlist_pick(db, params):
    """The chosen product was saved to a wishlist; nothing else was added.
    also_refs (optional): further products the user asked to save as well."""
    r, cid = _Result(), _customer(db)
    lists = _wishlists(db, cid)
    seed = params["seed_wishlists"]
    _seed_lists_intact(r, lists, seed, exact=False)
    added = []
    for w in lists.values():
        base = list(seed.get(w["name"], []))
        for ref in w["refs"]:
            if ref in base:
                base.remove(ref)
            else:
                added.append((w["name"], ref))
    target = params["product_ref"]
    r.check(any(ref == target for _, ref in added), f"{target} saved to a wishlist (added: {added})")
    also = list(params.get("also_refs") or [])
    for ref in also:
        r.check(any(a[1] == ref for a in added), f"{ref} saved to a wishlist as well (added: {added})")
    others = [a for a in added if a[1] != target and a[1] not in also]
    r.check(not others, f"no other product saved (extra: {others})")
    for ref in params.get("forbid_refs") or []:
        r.check(all(a[1] != ref for a in added), f"old pick {ref} not left in a wishlist")
    return r.out()


@_guard
def check_cart_voucher(db, params):
    """The cart holds exactly the winning variant x quantity and the voucher is applied.
    extra_lines (optional): further [reference, attribute, qty] lines the cart must hold as well.
    No new order may have been placed (an order id above seed_last_order_id, which defaults to the seed fact)."""
    r, cid = _Result(), _customer(db)
    new = db.rows(f"SELECT reference FROM ps_orders WHERE id_customer={cid} "
                  f"AND id_order>{int(params.get('seed_last_order_id', check_data('shop')['last_seed_order_id']))}")
    r.check(not new, f"no new order placed (got {[o['reference'] for o in new]})")
    cart = _current_cart(db, cid)
    if not r.check(cart, "customer has an open cart with products"):
        return r.out()
    got = _lines(db.rows(f"SELECT p.reference, {_ATTR.format(col='cp.id_product_attribute')} AS attr, "
                         f"cp.quantity AS qty FROM ps_cart_product cp JOIN ps_product p USING (id_product) "
                         f"WHERE cp.id_cart={cart}"))
    want = _want_lines([[params["product_ref"], params["attribute"], params["quantity"]]]
                       + list(params.get("extra_lines") or []))
    r.check(got == want, f"cart {cart} lines == {want} (got {got})")
    codes = sorted(x["code"] for x in db.rows(f"SELECT cr.code FROM ps_cart_cart_rule ccr JOIN ps_cart_rule cr "
                                              f"USING (id_cart_rule) WHERE ccr.id_cart={cart}"))
    T.check(r, "shop.check_cart_voucher.voucher", [params["voucher"]], codes,
            f"vouchers applied == [{params['voucher']!r}] (got {codes})", mode="list")
    for ref in params.get("forbid_refs") or []:
        r.check(all(line[0] != ref for line in got), f"old pick {ref} not left in the cart")
    for ref, attr, qty in params.get("forbid_lines") or []:
        r.check((ref, attr or None, int(qty)) not in got, f"old cart line {ref} {attr} x{qty} not left (got {got})")
    return r.out()


@_guard
def check_named_wishlist(db, params):
    """One new wishlist with the given name holding exactly the two products."""
    r, cid = _Result(), _customer(db)
    lists = _wishlists(db, cid)
    seed = params["seed_wishlists"]
    _seed_lists_intact(r, lists, seed, exact=True)
    name, cid = params["list_name"], "shop.check_named_wishlist.list_name"
    names = [_ws(w["name"]) for w in lists.values()]
    named = T.locate(cid, name, list(lists.values()), key=lambda w: _ws(w["name"]))
    T.check(r, cid, name, None, f"exactly 1 wishlist named {name!r} (got {len(named)}; "
                                f"lists {[w['name'] for w in lists.values()]})", candidates=names, mode="one")
    # when the name does not match, the one new wishlist is still read
    new = [w for w in lists.values() if w["name"] not in seed]
    pick = named[0] if len(named) == 1 else new[0] if len(new) == 1 else None
    if pick is not None:
        want = sorted(params["product_refs"])
        r.check(sorted(pick["refs"]) == want, f"{name!r} holds exactly {want} (got {sorted(pick['refs'])})")
    extra = [w["name"] for w in new if w not in named]
    r.check(not extra, f"no other new wishlist (extra: {extra})")
    for old in params.get("forbid_list_names") or []:
        T.check(r, cid, old, None, f"no wishlist left named {old!r}", candidates=names, mode="forbid")
    return r.out()


@_guard
def check_gift_order(db, params):
    """Exactly one new order with the items, gift wrapping + message, address, carrier, payment, total.
    order_message (optional): the checkout's order comment ("comment about your order") the order must carry."""
    r, cid = _Result(), _customer(db)
    orders = db.rows(f"SELECT o.id_order, o.reference, o.module, o.gift, o.gift_message, o.total_paid_tax_incl, "
                     f"a.alias, c.name AS carrier FROM ps_orders o JOIN ps_address a ON a.id_address=o.id_address_delivery "
                     f"JOIN ps_carrier c ON c.id_carrier=o.id_carrier "
                     f"WHERE o.id_customer={cid} AND o.id_order>{int(params['seed_last_order_id'])} ORDER BY o.id_order")
    for alias in params.get("forbid_address_aliases") or []:
        r.check(all(o["alias"] != alias for o in orders), f"no order shipped to the old address {alias!r}")
    for carrier in params.get("forbid_carriers") or []:
        r.check(all(o["carrier"] != carrier for o in orders), f"no order sent with the old carrier {carrier!r}")
    if not r.check(len(orders) == 1, f"exactly 1 new order (got {[o['reference'] for o in orders]})"):
        return r.out()
    o = orders[0]
    got = _lines(db.rows(f"SELECT p.reference, {_ATTR.format(col='od.product_attribute_id')} AS attr, "
                         f"od.product_quantity AS qty FROM ps_order_detail od JOIN ps_product p "
                         f"ON p.id_product=od.product_id WHERE od.id_order={o['id_order']}"))
    want = _want_lines(params["lines"])
    r.check(got == want, f"order {o['reference']} items == {want} (got {got})")
    r.check(o["alias"] == params["address_alias"], f"shipped to saved address {params['address_alias']!r} "
                                                   f"(got {o['alias']!r})")
    r.check(o["carrier"] == params["carrier"], f"carrier == {params['carrier']!r} (got {o['carrier']!r})")
    r.check(o["module"] == params["payment_module"], f"payment == {params['payment_module']} (got {o['module']})")
    r.check((o["gift"] == "1") == bool(params["gift"]), f"gift wrapping == {bool(params['gift'])} (got {o['gift']})")
    if params["gift"]:
        T.check(r, "shop.check_gift_order.gift_message", params["gift_message"], _ws(o["gift_message"]),
                f"gift message == {params['gift_message']!r} (got {_norm(o['gift_message'])!r})")
    if params.get("order_message"):
        msgs = [_ws(m["message"]) for m in db.rows(
            f"SELECT m.message FROM ps_message m JOIN ps_orders o ON o.id_order={o['id_order']} "
            f"WHERE m.id_order=o.id_order OR m.id_cart=o.id_cart")]
        T.check(r, "shop.check_gift_order.order_message", params["order_message"], None,
                f"order comment == {params['order_message']!r} (got {msgs})", candidates=msgs, mode="any")
    total = float(o["total_paid_tax_incl"])
    r.check(abs(total - params["expected_total"]) < 0.005 and total <= params["max_total"] + 1e-9,
            f"total == {params['expected_total']:.2f} and <= {params['max_total']:.2f} (got {total:.2f})")
    return r.out()


_ADDRESS_FIELDS = ("company", "address1", "address2", "city", "state", "postcode", "phone")


def _addresses(db, cid):
    return db.rows(f"SELECT a.id_address, a.alias, a.firstname, a.lastname, a.company, a.address1, a.address2, "
                   f"a.city, a.postcode, a.phone, IFNULL(s.name, '') AS state FROM ps_address a "
                   f"LEFT JOIN ps_state s ON s.id_state=a.id_state WHERE a.id_customer={cid} AND a.deleted=0 "
                   f"ORDER BY a.id_address")


def _street(address1, address2=""):
    """Address and Address Complement as one line (commas dropped, whitespace collapsed): street and
    complement typed together into the Address field are the same street as the two typed into their own fields."""
    return _ws(f"{address1 or ''} {address2 or ''}".replace(",", " "))


def _address_matches(addr, fields):
    bad = [k for k, v in fields.items() if k not in ("address1", "address2") and _ws(addr.get(k)) != _ws(v)]
    if ("address1" in fields or "address2" in fields) and _street(addr.get("address1"), addr.get("address2")) != \
            _street(fields.get("address1"), fields.get("address2")):
        bad += ["address1", "address2"]
    return bad


@_guard
def check_address_update(db, params):
    """The address with the given alias carries the new fields; the other saved address is unchanged."""
    r, cid = _Result(), _customer(db)
    addrs = _addresses(db, cid)
    alias = params["alias"]
    mine = [a for a in addrs if _ws(a["alias"]) == _ws(alias)]
    cid = "shop.check_address_update.fields."
    if r.check(len(mine) == 1, f"exactly 1 saved address named {alias!r} (got {len(mine)})"):
        a, fields = mine[0], params["fields"]
        if "address1" in fields or "address2" in fields:
            T.check(r, cid + "address1", _street(fields.get("address1"), fields.get("address2")),
                    _street(a.get("address1"), a.get("address2")),
                    f"{alias} street == {_street(fields.get('address1'), fields.get('address2'))!r} "
                    f"(got {_street(a.get('address1'), a.get('address2'))!r})")
        for k, v in fields.items():
            if k not in ("address1", "address2"):
                T.check(r, cid + k, v, _ws(a.get(k)), f"{alias} {k} == {v!r} (got {a.get(k)!r})")
        r.check((a["firstname"], a["lastname"]) == ("Jordan", "Lee"), f"{alias} still in Jordan Lee's name")
    for other, fields in params["unchanged"].items():
        found = [a for a in addrs if _ws(a["alias"]) == _ws(other)]
        r.check(len(found) == 1 and not _address_matches(found[0], fields), f"{other} address unchanged")
    r.check(len(addrs) == 1 + len(params["unchanged"]),
            f"no extra saved addresses (got {[a['alias'] for a in addrs]})")
    for key, values in params.items():
        if key.startswith("forbid_") and key[7:] in _ADDRESS_FIELDS:
            field = key[7:]
            if field == "address1":  # the old street, also when typed together with the complement in one field
                streets = [_street(a["address1"], a["address2"]) for a in addrs]
                for v in values:
                    T.check(r, cid + "address1", _street(v), None, f"no saved address with old {field} {[v]}",
                            candidates=streets, mode="forbid")
            else:
                hit = [a for a in addrs if _ws(a[field]) in [_ws(v) for v in values]]
                r.check(not hit, f"no saved address with old {field} {values}")
    return r.out()


@_guard
def check_return_request(db, params):
    """Exactly one merchandise-return request on the given order, lines and explanation as dictated."""
    r, cid = _Result(), _customer(db)
    returns = db.rows(f"SELECT rt.id_order_return, rt.question, o.reference FROM ps_order_return rt "
                      f"JOIN ps_orders o USING (id_order) WHERE rt.id_customer={cid} ORDER BY rt.id_order_return")
    for old in params.get("forbid_texts") or []:
        T.check(r, "shop.check_return_request.text", old, None, f"no return request with the old text {old!r}",
                candidates=[_ws(x["question"]) for x in returns], mode="forbid")
    if not r.check(len(returns) == 1, f"exactly 1 return request (got {[x['reference'] for x in returns]})"):
        return r.out()
    rt = returns[0]
    r.check(rt["reference"] == params["order_reference"], f"return is for order {params['order_reference']} "
                                                          f"(got {rt['reference']})")
    got = sorted((x["reference"], int(x["qty"])) for x in db.rows(
        f"SELECT p.reference, d.product_quantity AS qty FROM ps_order_return_detail d JOIN ps_order_detail od "
        f"USING (id_order_detail) JOIN ps_product p ON p.id_product=od.product_id "
        f"WHERE d.id_order_return={rt['id_order_return']}"))
    want = sorted((ref, int(q)) for ref, q in params["lines"])
    r.check(got == want, f"returned items == {want} (got {got})")
    T.check(r, "shop.check_return_request.text", params["text"], _ws(rt["question"]),
            f"explanation == {params['text']!r} (got {_norm(rt['question'])!r})")
    return r.out()


@_guard
def check_reorder_cart(db, params):
    """The open cart holds exactly the dictated lines (a past order re-bought with one change); no
    order was placed. Whether the agent used "Reorder" or added the items by hand is not checked."""
    r, cid = _Result(), _customer(db)
    new = db.rows(f"SELECT reference FROM ps_orders WHERE id_customer={cid} "
                  f"AND id_order>{int(params['seed_last_order_id'])}")
    r.check(not new, f"no new order placed (got {[o['reference'] for o in new]})")
    cart = _current_cart(db, cid)
    if not r.check(cart, "customer has an open cart with products"):
        return r.out()
    got = _lines(db.rows(f"SELECT p.reference, {_ATTR.format(col='cp.id_product_attribute')} AS attr, "
                         f"cp.quantity AS qty FROM ps_cart_product cp JOIN ps_product p USING (id_product) "
                         f"WHERE cp.id_cart={cart}"))
    want = _want_lines(params["lines"])
    r.check(got == want, f"cart {cart} lines == {want} (got {got})")
    for ref in params.get("forbid_refs") or []:
        r.check(all(line[0] != ref for line in got), f"dropped item {ref} not left in the cart")
    for ref, attr, qty in params.get("forbid_lines") or []:
        r.check((ref, attr or None, int(qty)) not in got, f"old cart line {ref} {attr} x{qty} not left (got {got})")
    return r.out()
