"""Final-state checks for the hotel booking site (QloApps).

Each ``check_*`` function takes the parameters of an item's check and returns ``{"passed": bool, "details":
[str, ...], "content": [...]}``: one ``PASS`` / ``FAIL`` line per condition, plus the records of the text
comparisons (:mod:`.textcheck`), each made in the tier of its check id.

State is read from the QloApps database with a SELECT-only account. Hotels and room types are named by their
display names, seeded bookings by their order reference. Free text the user dictates (cancellation reason, message
to the hotel) is compared after normalising CRLF and HTML entities and collapsing runs of whitespace. ``forbid_*``
parameters list earlier values that a user correction replaced; they must not appear in the final state. Optional
parameters for requests the user adds mid-task: ``message`` (a message to the hotel on the new booking) and
``extra_room_types`` (further room types in the cart next to the chosen one).
"""
from __future__ import annotations

import html
import json
from typing import Any, Mapping

from duplexcua.envs.web.checks import textcheck as T
from duplexcua.envs.web.clients.mysql import DbError, sql_quote
from duplexcua.envs.web.clients.travel import USER_EMAIL, Db
from duplexcua.envs.web.data import check_data



_Result = T.Result


def _norm(text):
    return html.unescape(text or "").replace("\r\n", "\n").strip()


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


def _breakfast() -> str:
    """Name of the seeded room service that stands for "with breakfast"."""
    return check_data("travel")["breakfast_demand"]


def _customer(db):
    return int(db.value(f"SELECT id_customer FROM qlo_customer WHERE email={sql_quote(USER_EMAIL)} AND deleted=0"))


def _day(value):
    return (value or "")[:10]


def _stay(row):
    return (row["hotel"], row["room_type"], _day(row["date_from"]), _day(row["date_to"]))


def _forbid_stays(r, rows, params):
    """forbid_room_types: [[hotel, room type]]; forbid_dates: [[date_from, date_to]]; forbid_adults: [n];
    forbid_child_ages: [[ages]] (old intent left behind; each FAIL line names the old value)."""
    for hotel, room_type in params.get("forbid_room_types") or []:
        r.check(all((x["hotel"], x["room_type"]) != (hotel, room_type) for x in rows),
                f"nothing left for the old choice {room_type!r} at {hotel!r}")
    for date_from, date_to in params.get("forbid_dates") or []:
        r.check(all((_day(x["date_from"]), _day(x["date_to"])) != (date_from, date_to) for x in rows),
                f"nothing left for the old dates {date_from} - {date_to}")
    for n in params.get("forbid_adults") or []:
        r.check(all(int(x["adults"]) != int(n) for x in rows), f"nothing left for the old number of adults {n}")
    for ages in params.get("forbid_child_ages") or []:
        r.check(all(sorted(int(a) for a in json.loads(x.get("child_ages") or "[]")) != sorted(ages) for x in rows),
                f"nothing left for the old children's ages {sorted(ages)}")


def _check_stay(r, row, params, has_breakfast):
    want = (params["hotel"], params["room_type"], params["date_from"], params["date_to"])
    r.check(_stay(row) == want, f"room == {want} (got {_stay(row)})")
    occ = (int(row["adults"]), int(row["children"]))
    want_occ = (int(params["adults"]), int(params.get("children", 0)))
    r.check(occ == want_occ, f"guests (adults, children) == {want_occ} (got {occ})")
    r.check(has_breakfast == bool(params["breakfast"]),
            f"breakfast {'added' if params['breakfast'] else 'not added'} (got {'yes' if has_breakfast else 'no'})")
    if params.get("child_ages") is not None:
        ages = sorted(int(a) for a in json.loads(row.get("child_ages") or "[]"))
        want_ages = sorted(int(a) for a in params["child_ages"])
        r.check(ages == want_ages, f"children's ages == {want_ages} (got {ages})")


def _new_orders(db, cid, params):
    return db.rows(f"SELECT id_order, reference, module, total_paid_tax_incl FROM qlo_orders WHERE id_customer={cid} "
                   f"AND id_order>{int(params['seed_last_order_id'])} ORDER BY id_order")


@_guard
def check_booking(db, params):
    """Exactly one new booking of one room: hotel, room type, dates, guests (and the children's
    ages when given), breakfast or room only, offline payment module, total as expected and within the user's limit;
    with `message`, a message from the customer on that booking containing it."""
    return _booking(db, params, _Result()).out()


def _booking(db, params, r):
    cid = _customer(db)
    orders = _new_orders(db, cid, params)
    ids = ",".join(o["id_order"] for o in orders) or "0"
    rows = db.rows(f"SELECT id, id_order, hotel_name AS hotel, room_type_name AS room_type, date_from, date_to, adults, "
                   f"children, child_ages FROM qlo_htl_booking_detail WHERE id_order IN ({ids}) ORDER BY id")
    _forbid_stays(r, rows, params)
    for old in params.get("forbid_payment_modules") or []:
        r.check(all(x["module"] != old for x in orders), f"no booking paid with the old payment {old}")
    if not r.check(len(orders) == 1, f"exactly 1 new booking order (got {[o['reference'] for o in orders]})"):
        return r
    o = orders[0]
    r.order = o
    if r.check(len(rows) == 1, f"order {o['reference']} has exactly 1 room (got {[_stay(x) for x in rows]})"):
        demands = [d["name"] for d in db.rows(f"SELECT name FROM qlo_htl_booking_demands WHERE id_htl_booking={rows[0]['id']}")]
        _check_stay(r, rows[0], params, _breakfast() in demands)
    r.check(o["module"] == params["payment_module"], f"payment == {params['payment_module']} (got {o['module']})")
    total = float(o["total_paid_tax_incl"])
    r.check(abs(total - params["expected_total"]) < 0.005 and total <= params["max_total"] + 1e-9,
            f"total == {params['expected_total']:.2f} and <= {params['max_total']:.2f} (got {total:.2f})")
    if params.get("message"):
        msgs = [_norm(m["message"]) for m in db.rows(
            f"SELECT m.message FROM qlo_customer_message m JOIN qlo_customer_thread t USING (id_customer_thread) "
            f"WHERE t.id_order={int(o['id_order'])} AND m.id_employee=0 ORDER BY m.id_customer_message")]
        T.check(r, "travel.check_booking.message", params["message"], None,
                f"message {params['message']!r} sent on booking {o['reference']} (got {msgs})", candidates=msgs,
                mode="any")
    return r


@_guard
def check_guest_booking(db, params):
    """A booking as in check_booking whose guest ("Booking for someone else?") is the given person:
    first and last name, email (case-insensitive), phone when given."""
    r = _Result()
    r.order = None
    cid = _customer(db)
    for old in params.get("forbid_guest_emails") or []:
        olds = db.rows(f"SELECT g.email FROM qlo_order_customer_guest_detail g JOIN qlo_orders o USING (id_order) "
                       f"WHERE o.id_customer={cid} AND o.id_order>{int(params['seed_last_order_id'])}")
        T.check(r, "travel.check_guest_booking.guest_email", old, None, f"no booking for the old guest {old}",
                candidates=[g["email"].strip() for g in olds], mode="forbid")
    _booking(db, params, r)
    if r.order is None:
        return r.out()
    guests = db.rows(f"SELECT firstname, lastname, email, phone FROM qlo_order_customer_guest_detail "
                     f"WHERE id_order={int(r.order['id_order'])}")
    if not r.check(len(guests) == 1, f"booking {r.order['reference']} is for someone else (guest details: {guests})"):
        return r.out()
    g = guests[0]
    name = (" ".join(g["firstname"].split()), " ".join(g["lastname"].split()))
    for key, got in zip(("guest_firstname", "guest_lastname"), name):
        T.check(r, f"travel.check_guest_booking.{key}", params[key], got,
                f"guest {key[6:]} is {params[key]} (got {got})")
    T.check(r, "travel.check_guest_booking.guest_email", params["guest_email"], g["email"].strip(),
            f"guest email {params['guest_email']} (got {g['email']})")
    for old in params.get("forbid_guest_phones") or []:
        r.check("".join(c for c in g["phone"] or "" if c.isdigit()) != "".join(c for c in old if c.isdigit()),
                f"guest phone is not the old number {old}")
    if params.get("guest_phone"):
        digits = "".join(c for c in g["phone"] or "" if c.isdigit())
        r.check(digits == "".join(c for c in params["guest_phone"] if c.isdigit()),
                f"guest phone {params['guest_phone']} (got {g['phone']})")
    return r.out()


@_guard
def check_cart_quote(db, params):
    """The open cart holds exactly the chosen room (dates, guests, breakfast or not), plus one room of each
    of `extra_room_types` with the same dates, guests and breakfast choice; nothing booked."""
    r, cid = _Result(), _customer(db)
    orders = _new_orders(db, cid, params)
    r.check(not orders, f"nothing booked (new orders: {[o['reference'] for o in orders]})")
    rows = db.rows(f"SELECT b.id_cart, h.hotel_name AS hotel, pl.name AS room_type, b.date_from, b.date_to, b.adults, "
                   f"b.children, b.extra_demands FROM qlo_htl_cart_booking_data b "
                   f"JOIN qlo_htl_branch_info_lang h ON h.id=b.id_hotel AND h.id_lang=1 "
                   f"JOIN qlo_product_lang pl ON pl.id_product=b.id_product AND pl.id_lang=1 "
                   f"WHERE b.id_customer={cid} AND b.id_order=0 ORDER BY b.id_cart DESC, b.id")
    cart = rows[0]["id_cart"] if rows else None
    rows = [x for x in rows if x["id_cart"] == cart]
    _forbid_stays(r, rows, params)
    extras = params.get("extra_room_types") or []
    n = 1 + len(extras)
    if not r.check(len(rows) == n, f"the open cart holds exactly {n} room{'s' if n > 1 else ''} "
                                   f"(got {[_stay(x) for x in rows]})"):
        return r.out()
    breakfast_id = db.value(f"SELECT id_global_demand FROM qlo_htl_room_type_global_demand_lang "
                            f"WHERE id_lang=1 AND name={sql_quote(_breakfast())}")
    for room_type in [params["room_type"], *extras]:
        row = next((x for x in rows if x["room_type"] == room_type), rows[0])
        demands = json.loads(row["extra_demands"] or "[]")
        has_breakfast = any(str(d.get("id_global_demand")) == str(breakfast_id) for d in demands)
        _check_stay(r, row, {**params, "room_type": room_type}, has_breakfast)
        for old in params.get("forbid_breakfast") or []:
            r.check(has_breakfast != bool(old), f"{room_type} not left with the old breakfast choice ({old})")
    return r.out()


def _returns(db, cid):
    out = []
    for x in db.rows(f"SELECT rt.id_order_return, rt.question, o.reference FROM qlo_order_return rt "
                     f"JOIN qlo_orders o USING (id_order) WHERE rt.id_customer={cid} ORDER BY rt.id_order_return"):
        x["bookings"] = sorted(int(d["id_htl_booking"]) for d in db.rows(
            f"SELECT id_htl_booking FROM qlo_order_return_detail WHERE id_order_return={x['id_order_return']}"))
        out.append(x)
    return out


@_guard
def check_cancellation_request(db, params):
    """Exactly one cancellation request, for every room of the given booking, with the dictated
    reason; no other booking touched."""
    r, cid = _Result(), _customer(db)
    reqs = _returns(db, cid)
    for ref in params.get("forbid_order_references") or []:
        r.check(all(x["reference"] != ref for x in reqs), f"no cancellation request on booking {ref}")
    for old in params.get("forbid_texts") or []:
        T.check(r, "travel.check_cancellation_request.reason", old, None,
                f"no cancellation request with the old reason {old!r}", candidates=[_norm(x["question"]) for x in reqs],
                mode="forbid")
    if not r.check(len(reqs) == 1, f"exactly 1 cancellation request (got {[x['reference'] for x in reqs]})"):
        return r.out()
    x = reqs[0]
    ref = params["order_reference"]
    r.check(x["reference"] == ref, f"request is for booking {ref} (got {x['reference']})")
    rooms = sorted(int(b["id"]) for b in db.rows(
        f"SELECT b.id FROM qlo_htl_booking_detail b JOIN qlo_orders o USING (id_order) WHERE o.reference={sql_quote(ref)}"))
    r.check(x["bookings"] == rooms, f"all rooms of {ref} included {rooms} (got {x['bookings']})")
    T.check(r, "travel.check_cancellation_request.reason", params["reason"], _norm(x["question"]),
            f"reason == {params['reason']!r} (got {_norm(x['question'])!r})")
    return r.out()


@_guard
def check_booking_message(db, params):
    """Exactly one new message from the customer, on the given booking, with the dictated text."""
    r, cid = _Result(), _customer(db)
    msgs = db.rows(f"SELECT m.id_customer_message, m.message, o.reference FROM qlo_customer_message m "
                   f"JOIN qlo_customer_thread t USING (id_customer_thread) LEFT JOIN qlo_orders o ON o.id_order=t.id_order "
                   f"WHERE t.id_customer={cid} AND m.id_employee=0 "
                   f"AND m.id_customer_message>{int(params['seed_last_message_id'])} ORDER BY m.id_customer_message")
    for ref in params.get("forbid_order_references") or []:
        r.check(all(m["reference"] != ref for m in msgs), f"no message on booking {ref}")
    for old in params.get("forbid_texts") or []:
        T.check(r, "travel.check_booking_message.text", old, None, f"no message with the old text {old!r}",
                candidates=[_norm(m["message"]) for m in msgs], mode="forbid")
    if not r.check(len(msgs) == 1, f"exactly 1 new message (got {[(m['reference'], _norm(m['message'])) for m in msgs]})"):
        return r.out()
    m = msgs[0]
    r.check(m["reference"] == params["order_reference"],
            f"message is on booking {params['order_reference']} (got {m['reference']})")
    T.check(r, "travel.check_booking_message.text", params["text"], _norm(m["message"]),
            f"text == {params['text']!r} (got {_norm(m['message'])!r})")
    return r.out()
