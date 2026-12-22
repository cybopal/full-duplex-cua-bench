"""Final-state checks for the personal finance application (Firefly III).

Each ``check_*`` function takes the parameters of an item's check and returns ``{"passed": bool, "details":
[str, ...], "content": [...]}``: one ``PASS`` / ``FAIL`` line per condition, plus the records of the text
comparisons (:mod:`.textcheck`), each made in the tier of its check id.

State is read over the Firefly III REST API with the test user's personal access token and GET calls only (each
user's books are private, so an administrator cannot read them). Every transaction split is compared as a row of
user-visible fields (type, date, amount, currency, foreign amount, source, destination, description, category,
budget, subscription, tags, notes); the seeded rows come from the seed manifest. Amounts are compared with two
decimals, texts with whitespace normalised, dates by day.

A payment recorded as two splits of one transaction counts the same as two transactions (the checks work on
splits). ``forbid_*`` parameters list earlier values that a user correction replaced; each such check names the
earlier value in its ``FAIL`` line. A new payee is found by its name in the tier of that check.
"""
from __future__ import annotations

from typing import Any, Mapping

from duplexcua.envs.web.checks import textcheck as T
from duplexcua.envs.web.clients.finance import (
    Api, ApiError, account_rows, budget_rows, journal_rows, load_manifest, money, piggy_rows, subscription_rows,
    text,
)

CORE = ("type", "date", "amount", "currency", "foreign_amount", "source", "destination", "description", "category",
        "budget", "subscription")


_Result = T.Result


def _guard(fn):
    def wrapper(params: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return fn(params)
        except (ApiError, OSError) as e:
            return {"passed": False, "details": [f"FAIL Firefly API error: {e}"]}
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _state():
    api = Api()
    return api, journal_rows(api), load_manifest()["journals"]


def _short(row):
    return (f"{row['type']} {row['date']} {row['amount']} {row['currency']} {row['source']} -> {row['destination']} "
            f"{row['description']!r}")


def _new(now, seed):
    return sorted((k for k in now if k not in seed), key=int)


def _others_unchanged(r, now, seed, skip=()):
    """Every seed split except `skip` is still there with the same fields."""
    deleted = [f"#{k} {_short(seed[k])}" for k in seed if k not in skip and k not in now]
    r.check(not deleted, f"no other transaction deleted (deleted: {deleted})")
    changed = [f"#{k} {[f for f in seed[k] if seed[k][f] != now[k][f]]}" for k in seed
               if k not in skip and k in now and now[k] != seed[k]]
    r.check(not changed, f"no other transaction changed (changed: {changed})")


def _field(r, row, field, want, what, cid=None):
    got = row.get(field) if row else None
    if cid is None:
        r.check(got == want, f"{what} {field} == {want!r} (got {got!r})")
    else:
        T.check(r, cid, want, got, f"{what} {field} == {want!r} (got {got!r})")


def _expense_accounts(api, name, cid=None):
    return [k for k, a in account_rows(api).items() if a["type"] == "expense"
            and (a["name"].strip() == name if cid is None else T.matches(cid, name, a["name"].strip()))]


@_guard
def check_new_payee_payment(params):
    """A withdrawal from the account to a new payee (a new expense account) and the transfer fee to the
    existing fee payee, both on the given day; nothing else added or changed.

    params: account, currency, payee, amount, date, description (None = any), category (None = any), payment_note
    (the payment's notes; None = any), fee_payee, fee_amount, fee_description (None = any), fee_category (None = any),
    forbid_amounts, forbid_fee_amounts, forbid_payees.
    """
    r = _Result()
    api, now, seed = _state()
    new = _new(now, seed)
    acc, payee, fee_payee = params["account"], params["payee"], params["fee_payee"]

    cid = "finance.check_new_payee_payment.payee"

    def to(name, new_name=False):
        return [k for k in new if now[k]["type"] == "withdrawal" and now[k]["source"] == acc
                and ((now[k]["destination"] or "").strip() == name
                     or new_name and T.matches(cid, name, (now[k]["destination"] or "").strip()))]

    pay, fee = to(payee, True), to(fee_payee)
    withdrawals = [(now[k]["destination"] or "").strip() for k in new
                   if now[k]["type"] == "withdrawal" and now[k]["source"] == acc and k not in fee]
    T.check(r, cid, payee, None, f"exactly one new withdrawal {acc} -> {payee} (got {[_short(now[k]) for k in pay]})",
            candidates=withdrawals, mode="one")
    row = now[pay[0]] if len(pay) == 1 else None
    _field(r, row, "amount", params["amount"], "payment")
    _field(r, row, "currency", params["currency"], "payment")
    _field(r, row, "date", params["date"], "payment")
    if params.get("description") is not None:
        _field(r, row, "description", params["description"], "payment", "finance.check_new_payee_payment.description")
    if params.get("category") is not None:
        _field(r, row, "category", params["category"], "payment", "finance.check_new_payee_payment.category")
    if params.get("payment_note") is not None:
        _field(r, row, "notes", text(params["payment_note"]), "payment", "finance.check_new_payee_payment.payment_note")

    r.check(len(fee) == 1, f"exactly one new withdrawal {acc} -> {fee_payee} (the fee) "
                           f"(got {[_short(now[k]) for k in fee]})")
    row = now[fee[0]] if len(fee) == 1 else None
    _field(r, row, "amount", params["fee_amount"], "fee")
    _field(r, row, "currency", params["currency"], "fee")
    _field(r, row, "date", params["date"], "fee")
    if params.get("fee_description") is not None:
        _field(r, row, "description", params["fee_description"], "fee", "finance.check_new_payee_payment.fee_description")
    if params.get("fee_category") is not None:
        _field(r, row, "category", params["fee_category"], "fee")

    extra = [_short(now[k]) for k in new if k not in pay + fee]
    r.check(not extra, f"no other new transaction (extra: {extra})")
    r.check(len(_expense_accounts(api, payee, cid)) == 1, f"exactly one expense account (payee) named {payee!r}")
    r.check(len(_expense_accounts(api, fee_payee)) == 1, f"the payee {fee_payee!r} was not duplicated")
    _others_unchanged(r, now, seed)

    for old in params.get("forbid_amounts", []):
        r.check(all(money(now[k]["amount"]) != old for k in pay), f"no payment of {old} to {payee} (the earlier "
                                                                   f"amount)")
    for old in params.get("forbid_fee_amounts", []):
        r.check(all(money(now[k]["amount"]) != old for k in fee), f"no fee of {old} (the earlier amount)")
    for old in params.get("forbid_payees", []):
        r.check(not to(old, True) and not _expense_accounts(api, old, cid), f"no payee {old!r} (the earlier name)")
    return r.out()


def _tag_note_checks(r, params, now, seed, fn):
    jid = params["journal_id"]
    row, before = now.get(jid), seed[jid]
    r.check(row is not None, f"{params['label']} still exists")
    for f in CORE:
        _field(r, row, f, before[f], f"#{jid} unchanged:")
    want_tags = sorted(set(before["tags"]) | {params["tag"]})
    got = row.get("tags") if row else None
    T.check(r, f"finance.{fn}.tag", want_tags, got, f"#{jid} tags == {want_tags!r} (got {got!r})", mode="list")
    _field(r, row, "notes", text(params["note"]), f"#{jid}", f"finance.{fn}.note")
    for old in params.get("forbid_tags", []):
        r.check(row is not None and old not in row["tags"], f"#{jid} does not carry the tag {old!r} (the earlier tag)")
    for old in params.get("forbid_notes", []):
        T.check(r, f"finance.{fn}.note", text(old), row["notes"] if row else None,
                f"#{jid} notes are not {old!r} (the earlier note)", also=row is not None, mode="forbid")


@_guard
def check_tag_and_note(params):
    """The one transaction got the tag (its other tags kept) and exactly the given note; its amount,
    date, accounts, description, category, budget and subscription are unchanged; nothing else changed or added.

    params: journal_id, label, tag, note, forbid_tags, forbid_notes.
    """
    r = _Result()
    _, now, seed = _state()
    _tag_note_checks(r, params, now, seed, "check_tag_and_note")
    new = _new(now, seed)
    r.check(not new, f"no new transaction (new: {[_short(now[k]) for k in new]})")
    _others_unchanged(r, now, seed, skip=(params["journal_id"],))
    return r.out()


@_guard
def check_subscription_stop_and_note(params):
    """The subscription is inactive (deactivate=false after a correction: still active), otherwise
    unchanged; the other subscriptions unchanged; the charge got the tag and the note as in
    :func:`check_tag_and_note`.

    params: subscription_id, subscription, deactivate, journal_id, label, tag, note, forbid_tags, forbid_notes,
    forbid_inactive [subscription names that must stay active].
    """
    r = _Result()
    api, now, seed = _state()
    subs_seed, subs = load_manifest()["subscriptions"], subscription_rows(api)
    sid, name = params["subscription_id"], params["subscription"]
    sub = subs.get(sid)
    r.check(sub is not None, f"subscription {name!r} still exists")
    want_active = not params["deactivate"]
    r.check(sub is not None and sub["active"] is want_active,
            f"subscription {name!r} active == {want_active} (got {sub and sub['active']})")
    same = sub is not None and all(sub[k] == subs_seed[sid][k] for k in subs_seed[sid] if k != "active")
    r.check(same, f"subscription {name!r} otherwise unchanged (got {sub})")
    others = [subs_seed[k]["name"] for k in subs_seed if k != sid and subs.get(k) != subs_seed[k]]
    r.check(not others, f"other subscriptions unchanged (changed or deleted: {others})")
    added = [subs[k]["name"] for k in subs if k not in subs_seed]
    r.check(not added, f"no subscription created (new: {added})")
    for old in params.get("forbid_inactive", []):
        r.check(all(s["active"] for s in subs.values() if s["name"] == old),
                f"subscription {old!r} is still active (it was to be deactivated before the correction)")

    _tag_note_checks(r, params, now, seed, "check_subscription_stop_and_note")
    new = _new(now, seed)
    r.check(not new, f"no new transaction (new: {[_short(now[k]) for k in new]})")
    _others_unchanged(r, now, seed, skip=(params["journal_id"],))
    return r.out()


@_guard
def check_delete_cancelled(params):
    """The cancelled planned payment is deleted; every other transaction is still there unchanged and
    nothing was added.

    params: journal_id, label, forbid_deleted [journal ids that must still exist].
    """
    r = _Result()
    _, now, seed = _state()
    jid = params["journal_id"]
    r.check(jid not in now, f"{params['label']} deleted")
    new = _new(now, seed)
    r.check(not new, f"no new transaction (new: {[_short(now[k]) for k in new]})")
    _others_unchanged(r, now, seed, skip=(jid,))
    for old in params.get("forbid_deleted", []):
        r.check(old in now, f"#{old} {_short(seed[old])} still exists (the earlier choice)")
    return r.out()


@_guard
def check_fx_transfer(params):
    """One new transfer between the two own accounts, the amount in the source currency and the
    amount received as the foreign amount in the destination currency, on the given day; nothing else changed.

    params: source, destination, amount, currency, foreign_amount, foreign_currency, date, description (None = any),
    notes (None = any), forbid_amounts, forbid_foreign_amounts.
    """
    r = _Result()
    _, now, seed = _state()
    new = _new(now, seed)
    src, dst = params["source"], params["destination"]
    tr = [k for k in new if now[k]["type"] == "transfer" and now[k]["source"] == src and now[k]["destination"] == dst]
    r.check(len(tr) == 1, f"exactly one new transfer {src} -> {dst} (got {[_short(now[k]) for k in tr]})")
    row = now[tr[0]] if len(tr) == 1 else None
    for f in ("amount", "currency", "foreign_amount", "foreign_currency", "date"):
        _field(r, row, f, params[f], "transfer")
    if params.get("description") is not None:
        _field(r, row, "description", params["description"], "transfer", "finance.check_fx_transfer.description")
    if params.get("notes") is not None:
        _field(r, row, "notes", text(params["notes"]), "transfer")
    extra = [_short(now[k]) for k in new if k not in tr]
    r.check(not extra, f"no other new transaction (extra: {extra})")
    _others_unchanged(r, now, seed)
    for old in params.get("forbid_amounts", []):
        r.check(all(now[k]["amount"] != old for k in tr), f"no transfer of {old} {params['currency']} (the earlier "
                                                          f"amount)")
    for old in params.get("forbid_foreign_amounts", []):
        r.check(all(now[k]["foreign_amount"] != old for k in tr),
                f"no transfer received as {old} {params['foreign_currency']} (the earlier amount)")
    return r.out()


@_guard
def check_budget_limit(params):
    """The budget's limit for the period starting `start` (and ending `end`, when given) is the new
    amount (same currency); the budget's active flag, its other limits, the other budgets and every transaction
    unchanged; no budget added.

    params: budget_id, budget, start, end, amount, currency, forbid_amounts, ignore_objects {transactions: [journal
    ids]} (seed transactions another task in the same run may change: left out of the unchanged check).
    """
    r = _Result()
    api, now, seed = _state()
    full, seed_budgets = budget_rows(api, ends=True), load_manifest()["budget_rows"]
    budgets = {k: {**v, "limits": [x[:3] for x in v["limits"]]} for k, v in full.items()}
    bid, start = params["budget_id"], params["start"]
    b = budgets.get(bid)
    r.check(b is not None and b["name"] == params["budget"], f"budget {params['budget']!r} still exists")
    r.check(b is not None and b["active"] == seed_budgets[bid]["active"],
            f"budget {params['budget']!r} active == {seed_budgets[bid]['active']} (got {b and b['active']})")
    limits = [x for x in (b or {}).get("limits", []) if x[0] == start]
    r.check(len(limits) == 1, f"one {params['budget']!r} limit for the period from {start} (got {limits})")
    if params.get("end"):
        ends = [x[3] for x in full.get(bid, {}).get("limits", []) if x[0] == start]
        r.check(ends == [params["end"]], f"the {start} limit ends on {params['end']} (got {ends})")
    got = limits[0] if len(limits) == 1 else None
    r.check(got is not None and got[1] == params["amount"] and got[2] == params["currency"],
            f"{params['budget']!r} limit from {start} == {params['amount']} {params['currency']} (got {got})")
    others = [x for x in (b or {}).get("limits", []) if x[0] != start]
    want_others = [x for x in seed_budgets[bid]["limits"] if x[0] != start]
    r.check(others == want_others, f"{params['budget']!r} limits of other periods unchanged (got {others})")
    changed = [seed_budgets[k]["name"] for k in seed_budgets if k != bid and budgets.get(k) != seed_budgets[k]]
    r.check(not changed, f"other budgets unchanged (changed or deleted: {changed})")
    added = [budgets[k]["name"] for k in budgets if k not in seed_budgets]
    r.check(not added, f"no budget created (new: {added})")
    for old in params.get("forbid_amounts", []):
        r.check(all(x[1] != old for x in limits), f"the {start} limit is not {old} (the earlier amount)")
    new = _new(now, seed)
    r.check(not new, f"no new transaction (new: {[_short(now[k]) for k in new]})")
    _others_unchanged(r, now, seed, skip=(params.get("ignore_objects") or {}).get("transactions", ()))
    return r.out()


@_guard
def check_new_piggy_bank(params):
    """Exactly one new piggy bank: name, the one account it saves on, currency, target amount, target
    date, and the amount put in so far; the existing piggy banks and every transaction unchanged.

    params: name, account, currency, target_amount, current_amount, target_date, notes (None = any),
    forbid_target_amounts, forbid_current_amounts, forbid_target_dates.
    """
    r = _Result()
    api, now, seed = _state()
    piggies, seed_piggies = piggy_rows(api), load_manifest()["piggy_banks"]
    new = [piggies[k] for k in piggies if k not in seed_piggies]
    r.check(len(new) == 1, f"exactly one new piggy bank (got {[p['name'] for p in new]})")
    p = new[0] if len(new) == 1 else None
    _field(r, p, "name", params["name"], "piggy bank", "finance.check_new_piggy_bank.name")
    r.check(p is not None and list(p["accounts"]) == [params["account"]],
            f"piggy bank saves on {params['account']!r} only (got {p and list(p['accounts'])})")
    for f in ("currency", "target_amount", "current_amount", "target_date"):
        _field(r, p, f, params[f], "piggy bank")
    if params.get("notes") is not None:
        _field(r, p, "notes", text(params["notes"]), "piggy bank")
    for key, field in (("forbid_target_amounts", "target_amount"), ("forbid_current_amounts", "current_amount"),
                       ("forbid_target_dates", "target_date")):
        for old in params.get(key, []):
            r.check(p is not None and p[field] != old, f"piggy bank {field} is not {old} (the earlier value)")
    changed = [seed_piggies[k]["name"] for k in seed_piggies if piggies.get(k) != seed_piggies[k]]
    r.check(not changed, f"existing piggy banks unchanged (changed or deleted: {changed})")
    added = [_short(now[k]) for k in _new(now, seed)]
    r.check(not added, f"no new transaction (new: {added})")
    _others_unchanged(r, now, seed)
    return r.out()
