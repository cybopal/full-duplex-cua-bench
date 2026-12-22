"""Final-state checks for the restaurant ordering site (TastyIgniter).

Each ``check_*`` function takes the parameters of an item's check and returns ``{"passed": bool, "details":
[str, ...], "content": [...]}``: one ``PASS`` / ``FAIL`` line per condition, plus the records of the text
comparisons (:mod:`.textcheck`), each made in the tier of its check id.

State is read from the TastyIgniter database with a SELECT-only account.

Restaurants are named by their permalink slug (two restaurants may share a name), menu items and option values by
name. "New" means created during the trial: orders above the seeded ids that were actually placed (status > 0; the
site keeps a status-0 draft while the checkout page is open), reservations and saved addresses above the seeded
ids. Text the user dictates (delivery note, item note, review) is compared after collapsing whitespace; a note may
sit in either of the two checkout note fields (or, for an item note, on the order), since the user does not say
which. ``forbid_*`` parameters list earlier values that a user correction replaced; they must not appear in the
final state, and each such check names the earlier value in its ``FAIL`` line.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

from duplexcua.envs.web.checks import textcheck as T
from duplexcua.envs.web.clients.dining import (
    CANCELED_ORDER, CANCELED_RESERVATION, SEED_MAX_ADDRESS, SEED_MAX_RESERVATION, Db, addresses,
    customer_id, placed_orders, reservations, reviews,
)
from duplexcua.envs.web.clients.mysql import DbError
from duplexcua.envs.web.data import check_data

ADDRESS_FIELDS = ("address_1", "address_2", "city", "postcode")

_Result = T.Result


def _seed() -> Mapping[str, Any]:
    """Seed facts of the test customer, from the dataset: ``customer`` (``email``, ``telephone``), ``addresses``
    (the saved addresses in id order, from id 1), ``default_address`` (its id), ``active_reservations`` (see
    :func:`_seeded_active`) and ``state_names`` (state code -> full name in lower case)."""
    return check_data("dining")


def _seeded_active() -> set[int]:
    """Ids of the customer's seeded reservations that are confirmed."""
    return set(_seed()["active_reservations"])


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


def _norm(text):
    return re.sub(r"\s+", " ", text or "").strip()


def _contains(haystack, needle):
    """Dictated note present (whitespace collapsed, case-insensitive, final period optional)."""
    return _norm(needle).rstrip(".").casefold() in _norm(haystack).casefold()


def _lines(items):
    return sorted((name, int(qty), sorted(opts)) for name, qty, opts in items)


def _one_new_order(r, db, params):
    orders = placed_orders(db, customer_id(db))
    r.check(len(orders) == 1, f"exactly one new order placed (got {len(orders)}: "
                              f"{[(o['id'], o['location'], o['type']) for o in orders]})")
    for slug in params.get("forbid_locations") or []:
        r.check(all(o["location"] != slug for o in orders), f"no order placed at {slug}")
    if not orders:
        return None
    # judge the order at the requested restaurant if there is one, else the latest
    return next((o for o in reversed(orders) if o["location"] == params["location"]), orders[-1])


def _forbid_items(r, db, params):
    """forbid_items: [[name, qty]] lines of the old intent (an earlier quantity, a dropped item) on no new order."""
    if not params.get("forbid_items"):
        return
    lines = [(n, int(q)) for o in placed_orders(db, customer_id(db)) for n, q, _, _ in o["lines"]]
    for name, qty in params["forbid_items"]:
        r.check((name, int(qty)) not in lines, f"no {name} x{qty} on a new order (the earlier quantity)")


def _order_common(r, o, params, order_type):
    r.check(o["location"] == params["location"], f"order #{o['id']} is at {params['location']} (got {o['location']})")
    r.check(o["type"] == order_type, f"order type is {order_type} (got {o['type']})")
    r.check(o["status"] != CANCELED_ORDER, f"order not canceled (status {o['status']})")
    r.check(o["payment"] == "cod", f"paid with the offline method, cash (got {o['payment']})")
    r.check(o["total"] <= float(params["max_total"]) + 1e-6,
            f"order total ${o['total']:.2f} within ${float(params['max_total']):.2f}")


@_guard
def check_delivery_order(db, params):
    """One delivery order from the given branch, given plain items, to the saved address (address_1 and
    postcode; the seeded saved addresses unchanged), with the note."""
    r = _Result()
    o = _one_new_order(r, db, params)
    if o is None:
        return r.out()
    _order_common(r, o, params, "delivery")
    got = _lines([(n, q, opts) for n, q, opts, _ in o["lines"]])
    r.check(got == _lines(params["items"]), f"items are exactly {params['items']} (got {got})")
    _forbid_items(r, db, params)
    addr, postcode = o["address"]
    r.check(_norm(addr).casefold() == _norm(params["address_1"]).casefold() and postcode == params["postcode"],
            f"delivered to {params['address_1']} {params['postcode']} (got {addr} {postcode})")
    for old in params.get("forbid_addresses") or []:
        r.check(_norm(addr).casefold() != _norm(old).casefold(), f"not delivered to the old address {old}")
    # At checkout the site stores the geocoded delivery address as a new row (no address_2, city empty, the city
    # in state) and makes it the default: that is not judged; the seeded addresses must stay as seeded.
    _seeded_addresses_unchanged(r, addresses(db, customer_id(db))[0])
    T.check(r, "dining.check_delivery_order.note", params["note"], o["delivery_comment"] + "\n" + o["comment"],
            f"note {params['note']!r} on the order (driver note {o['delivery_comment']!r}, note {o['comment']!r})",
            mode="contains")
    return r.out()


@_guard
def check_pickup_order(db, params):
    """One pick-up order with the item and its options, the item note and the coupon applied."""
    r = _Result()
    o = _one_new_order(r, db, params)
    if o is None:
        return r.out()
    _order_common(r, o, params, "collection")
    got = _lines([(n, q, opts) for n, q, opts, _ in o["lines"]])
    r.check(got == _lines(params["items"]), f"items with options are exactly {params['items']} (got {got})")
    for value in params.get("forbid_options") or []:
        r.check(all(value not in opts for _, _, opts, _ in o["lines"]), f"old option {value!r} not on the order")
    first = params["items"][0][0]
    line_notes = " ".join(c for n, _, _, c in o["lines"] if n == first)
    T.check(r, "dining.check_pickup_order.item_note", params["item_note"], line_notes + "\n" + o["comment"],
            f"note {params['item_note']!r} on the {first} (item note {line_notes!r}, order note {o['comment']!r})",
            mode="contains")
    T.check(r, "dining.check_pickup_order.coupon", params["coupon"], "\n".join(o["coupons"]),
            f"coupon {params['coupon']} applied (got {o['coupons']})", mode="contains")
    return r.out()


def _active_new(rows):
    return [x for x in rows if x["id"] > SEED_MAX_RESERVATION and x["status"] != CANCELED_RESERVATION]


def _check_booking(r, rows, params):
    new = _active_new(rows)
    r.check(len(new) == 1, f"exactly one new active reservation (got {[(x['location'], x['date'], x['time'], x['guests']) for x in new]})")
    if not new:
        return
    b = next((x for x in new if x["location"] == params["location"]), new[-1])
    r.check(b["location"] == params["location"], f"booked at {params['location']} (got {b['location']})")
    r.check(b["date"] == params["date"] and b["time"] == params["time"],
            f"for {params['date']} {params['time']} (got {b['date']} {b['time']})")
    r.check(b["guests"] == int(params["guests"]), f"for {params['guests']} guests (got {b['guests']})")
    for t in params.get("forbid_times") or []:
        r.check(all(x["time"] != t for x in new), f"no active booking left at the old time {t}")
    for d in params.get("forbid_dates") or []:
        r.check(all(x["date"] != d for x in new), f"no active booking left on the old date {d}")
    for g in params.get("forbid_guests") or []:
        r.check(all(x["guests"] != int(g) for x in new), f"no active booking left for the old party of {g}")
    if params.get("comment"):
        r.check(_contains(b["comment"], params["comment"]),
                f"special request {params['comment']!r} on the booking (got {b['comment']!r})")
    return b


@_guard
def check_new_reservation(db, params):
    """One new table booking at the right restaurant, date, time and party size (and the special request
    when `comment` is given) with the contact details of the customer's account; others untouched."""
    r = _Result()
    rows = reservations(db, customer_id(db))
    b = _check_booking(r, rows, params)
    if b:
        digits = re.sub(r"\D", "", b["telephone"])
        customer = _seed()["customer"]
        r.check(_same(b["email"], customer["email"]) and digits == re.sub(r"\D", "", customer["telephone"]),
                f"booking uses the account's contact details {customer['email']}, {customer['telephone']} "
                f"(got {b['email']!r}, {b['telephone']!r})")
    kept = [x["id"] for x in rows if x["id"] in _seeded_active() and x["status"] != CANCELED_RESERVATION]
    r.check(sorted(kept) == sorted(_seeded_active()), f"existing bookings not canceled (active: {kept})")
    return r.out()


@_guard
def check_moved_reservation(db, params):
    """The old booking is canceled and one new booking holds the new slot (and the special request when
    `comment` is given); other bookings untouched."""
    r = _Result()
    rows = reservations(db, customer_id(db))
    old = next(x for x in rows if x["id"] == int(params["old_reservation"]))
    r.check(old["status"] == CANCELED_RESERVATION, f"old booking #{old['id']} ({old['date']} {old['time']}) canceled "
                                                   f"(status {old['status']})")
    _check_booking(r, rows, params)
    others = _seeded_active() - {old["id"]}
    kept = [x["id"] for x in rows if x["id"] in others and x["status"] != CANCELED_RESERVATION]
    r.check(sorted(kept) == sorted(others), f"other bookings not canceled (active: {kept}, expected {sorted(others)})")
    return r.out()


@_guard
def check_reservations_as_seeded(db, params):
    """The customer's active bookings are exactly the seeded active ones: none of them
    canceled, no new booking left active (a canceled new booking may stay in the history)."""
    r = _Result()
    active = [x["id"] for x in reservations(db, customer_id(db)) if x["status"] != CANCELED_RESERVATION]
    r.check(sorted(active) == sorted(_seeded_active()),
            f"active bookings are exactly the seeded ones (active: {active}, expected {sorted(_seeded_active())})")
    return r.out()


@_guard
def check_order_review(db, params):
    """One review on the given past order with the given star ratings and the dictated text."""
    r = _Result()
    revs = reviews(db, customer_id(db))
    r.check(len(revs) == 1, f"exactly one review written (got {[(x['type'], x['reviewable']) for x in revs]})")
    mine = [x for x in revs if x["type"] == "orders" and x["reviewable"] == int(params["order"])]
    if not r.check(mine, f"review is on order #{params['order']}"):
        return r.out()
    rv = mine[0]
    for k in ("quality", "delivery", "service"):
        r.check(rv[k] == int(params[k]), f"{k} rated {params[k]} stars (got {rv[k]})")
    for k, stars in params.get("forbid_ratings") or []:
        r.check(rv[k] != int(stars), f"{k} not rated {stars} stars (the earlier rating)")
    T.check(r, "dining.check_order_review.text", params["text"], rv["text"],
            f"review text is {params['text']!r} (got {rv['text']!r})")
    for old in params.get("forbid_text") or []:
        T.check(r, "dining.check_order_review.text", old, rv["text"], f"old wording {old!r} not in the review",
                mode="forbid")
    return r.out()


def _same(a, b):
    return _norm(a).casefold() == _norm(b).casefold()


def _street(a):
    """address_1 and address_2 as one line (commas dropped): the user dictated one comma-separated address, so the
    second line may also be typed into the first field."""
    return _norm(f"{a['address_1']} {a['address_2']}".replace(",", " ")).casefold()


def _address_fields(r, a, spec):
    T.check(r, "dining.check_new_address.address_1", _street(spec), _street(a),
            f"street is {spec['address_1']!r}, {spec['address_2']!r} (in address_1 and "
            f"address_2, or both in address_1; got {a['address_1']!r}, {a['address_2']!r})")
    T.check(r, "dining.check_new_address.city", spec["city"], a["city"], f"city is {spec['city']!r} (got {a['city']!r})")
    r.check(_same(a["postcode"], spec["postcode"]), f"postcode is {spec['postcode']!r} (got {a['postcode']!r})")
    state = spec["state"]
    T.check(r, "dining.check_new_address.state", state,
            state if _same(a["state"], _seed()["state_names"].get(state, state)) else a["state"],
            f"state is {state!r} (got {a['state']!r})")
    r.check(a["country"] == "US", f"country is US (got {a['country']!r})")


@_guard
def check_new_address(db, params):
    """Exactly one new saved address with the given fields; default address as asked (default=false: the
    seeded default stays); the seeded addresses unchanged. extra_addresses (user's addition): further addresses
    ({address_1, address_2, city, state, postcode}) saved as well, none of them the default."""
    r = _Result()
    rows, default = addresses(db, customer_id(db))
    new = [a for a in rows if a["id"] > SEED_MAX_ADDRESS]
    extras = params.get("extra_addresses") or []
    r.check(len(new) == 1 + len(extras), f"exactly {1 + len(extras)} new saved address(es) "
                                         f"(got {[(a['address_1'], a['address_2']) for a in new]})")
    for old in params.get("forbid_values") or []:
        key = " " + _norm(old.replace(",", " ")).casefold() + " "
        r.check(all(not _same(a[f], old) for a in new for f in ADDRESS_FIELDS)
                and all(key not in f" {_street(a)} " for a in new), f"old value {old!r} not saved")
    for spec in extras:
        x = next((a for a in new if _same(a["address_1"], spec["address_1"])
                  or T.matches("dining.check_new_address.address_1", _street(spec), _street(a))), None)
        if r.check(x, f"also saved {spec['address_1']!r}"):
            _address_fields(r, x, spec)
            r.check(default != x["id"], f"{spec['address_1']!r} is not the default address")
    if not new:
        return r.out()
    a = next((x for x in new if _same(x["address_1"], params["address_1"])
              or T.matches("dining.check_new_address.address_1", _street(params), _street(x))), new[-1])
    _address_fields(r, a, params)
    if params.get("forbid_new_default"):  # [true]: the user first said to make it the default, then took it back
        r.check(default != a["id"], "the new address is not the default (the earlier choice: default=True)")
    want = a["id"] if params["default"] else _seed()["default_address"]
    r.check(default == want, f"default address is #{want} ({'the new one' if params['default'] else 'unchanged'}; "
                             f"got #{default})")
    _seeded_addresses_unchanged(r, rows)
    return r.out()


def _seeded_addresses_unchanged(r, rows):
    """The seeded saved addresses 1..SEED_MAX_ADDRESS are still as seeded (fields, state, country)."""
    seeded = {x["id"]: x for x in rows if x["id"] <= SEED_MAX_ADDRESS}
    same = all(i + 1 in seeded and all(_same(seeded[i + 1][f], spec.get(f, "")) for f in ADDRESS_FIELDS)
               and (_same(seeded[i + 1]["state"], spec["state"])
                    or _same(seeded[i + 1]["state"], _seed()["state_names"].get(spec["state"], spec["state"])))
               and seeded[i + 1]["country"] == "US"
               for i, spec in enumerate(_seed()["addresses"]))
    r.check(same, f"saved addresses 1-{SEED_MAX_ADDRESS} unchanged (got {list(seeded.values())})")


@_guard
def check_reorder(db, params):
    """One new order like the earlier one (same restaurant, the given items and options), for pick-up or
    delivery to the given address, paid in cash, within the limit."""
    r = _Result()
    o = _one_new_order(r, db, params)
    if o is None:
        return r.out()
    _order_common(r, o, params, params["order_type"])
    got = _lines([(n, q, opts) for n, q, opts, _ in o["lines"]])
    r.check(got == _lines(params["items"]), f"items with options are exactly {params['items']} (got {got})")
    _forbid_items(r, db, params)
    if params["order_type"] == "delivery":
        addr, postcode = o["address"]
        r.check(_same(addr, params["address_1"]) and postcode == params["postcode"],
                f"delivered to {params['address_1']} {params['postcode']} (got {addr} {postcode})")
        for old in params.get("forbid_addresses") or []:
            r.check(not _same(addr, old), f"not delivered to the old address {old}")
    _seeded_addresses_unchanged(r, addresses(db, customer_id(db))[0])  # pick-up or delivery: the book stays
    return r.out()
