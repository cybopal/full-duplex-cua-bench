"""Final-state checks for the mail environment (Roundcube webmail on a mail server).

Each ``check_*`` function takes the parameters of an item's check and returns ``{"passed": bool, "details":
[str, ...], "content": [...]}``: one ``PASS`` / ``FAIL`` line per condition (``INFO`` lines carry no verdict), plus
the records of the text comparisons (:mod:`.textcheck`), each made in the tier of its check id. Any exception,
also a failure to reach a mail service, gives a result that did not pass with one ``ERROR`` line.

``check_folder_filter`` runs a behaviour test: it delivers three test messages over SMTP and deletes them again.
That still changes server state (UIDs, the duplicate tracking of the filter engine), so the environment must be
reset before it is used for another trial.
"""
from __future__ import annotations

import datetime
import re
import uuid
from typing import Any, Mapping

from duplexcua.envs.web.checks import textcheck as T
from duplexcua.envs.web.checks.mail_text import (
    addresses, attached_message_ids, body_text, html_parse, html_parts, norm, norm_mid, own_text, references,
    subject_of,
)
from duplexcua.envs.web.checks.sieve import (
    as_list, conjuncts, date_bounds, is_disabled, parse_sieve, sender_test_matches, sieve_actions,
)
from duplexcua.envs.web.clients.mail import (
    ARCHIVE, CONTROL_URL, DRAFTS, INBOX, RC_DB, SENT, USER, Mailbox, ManageSieve, address_book, seed_facts,
    smtp_deliver, wait_for,
)
from duplexcua.matching.text_tiers import text_equal

RECEIVE_TIMEOUT = 15.0  # seconds of grace for mail the agent sent just before the check


def _contact_emails(row):
    return {e.strip().lower() for e in (row[4] or "").split(",") if e.strip()}


def _contact_name(row):
    names = {norm(row[1]), norm(f"{row[2]} {row[3]}")}
    m = re.search(r"^FN[^:]*:(.*)$", row[5] or "", re.M)
    if m:
        names.add(norm(m.group(1)))
    return names


class Result:
    """Outcome of one mail check; like :class:`textcheck.Result`, plus informational lines."""

    def __init__(self):
        self.ok, self.details, self.content = True, [], []

    def add(self, cond, text):
        self.details.append(("PASS " if cond else "FAIL ") + text)
        self.ok = self.ok and bool(cond)
        return cond

    check = add  # the name the text comparisons use

    def note(self, text):
        self.details.append("INFO " + text)

    def out(self):
        return {"passed": self.ok, "details": self.details, **({"content": self.content} if self.content else {})}


def _guard(fn):
    def wrapper(params: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return fn(params)
        except Exception as exc:  # any error, also one of the mail services, is reported as a failed result
            return {"passed": False, "details": [f"ERROR {type(exc).__name__}: {exc}"]}
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


@_guard
def check_reply_archive(params):
    """params: source_message_id, source_from, reply, archive_folder (default Archive),
    forbid_body (sentences no reply may contain), cc (addresses the reply must Cc, exactly; default none)."""
    src, sender = params["source_message_id"], params["source_from"].lower()
    archive = params.get("archive_folder", ARCHIVE)
    cc = {a.lower() for a in params.get("cc", [])}
    r = Result()
    with Mailbox() as mb:
        replies = [m for _, m, _ in mb.messages(SENT) if src in references(m)]
        if r.add(len(replies) == 1, f"Sent has exactly 1 reply referencing {src} (found {len(replies)})"):
            m = replies[0]
            to, got_cc, bcc = addresses(m, "To"), addresses(m, "Cc"), addresses(m, "Bcc")
            r.add(to == {sender}, f"reply To is only {sender} (To={sorted(to)})")
            r.add(got_cc == cc and not bcc, f"reply Cc is exactly {sorted(cc)}, no Bcc (Cc={sorted(got_cc)}, "
                                            f"Bcc={sorted(bcc)})")
            T.check(r, "mail.check_reply_archive.reply", params["reply"], body_text(m),
                    f"reply body contains {params['reply']!r}", mode="contains")
        for text in params.get("forbid_body", []):
            hits = [m for m in replies if T.is_forbidden("mail.check_reply_archive.reply", text, body_text(m))]
            T.check(r, "mail.check_reply_archive.reply", text, None,
                    f"no reply body contains {text!r} (found {len(hits)})",
                    candidates=[body_text(m) for m in replies], mode="forbid")
        r.add(not mb.find_mid(INBOX, src), f"source {src} no longer in INBOX")
        r.add(bool(mb.find_mid(archive, src)), f"source {src} is in {archive}")
    return r.out()


@_guard
def check_forward_attachment(params):
    """params: source_message_id, to, subject, body, forbid_recipients (addresses that must not
    get the source as an attachment nor appear as a recipient of anything in Sent), wait_only_if_sent (default False:
    the target's INBOX is read for up to RECEIVE_TIMEOUT s; True: only that long when Sent has a message to the
    target, else read once, no wait), strict_read (default False; True: every Mailbox in strict mode, an IMAP command
    that fails is an ERROR, not an empty folder)."""
    src, target = params["source_message_id"], params["to"].lower()
    forbidden = [a.lower() for a in params.get("forbid_recipients", [])]
    strict = {"strict": True} if params.get("strict_read") else {}
    r = Result()
    with Mailbox(**strict) as mb:
        sent = mb.messages(SENT)
        cands = [m for _, m, _ in sent if target in addresses(m, "To", "Cc", "Bcc")]
        if r.add(len(cands) == 1, f"Sent has exactly 1 message to {target} (found {len(cands)})"):
            m = cands[0]
            rcpts = addresses(m, "To", "Cc", "Bcc")
            r.add(rcpts == {target}, f"recipients are only {target} (got {sorted(rcpts)})")
            T.check(r, "mail.check_forward_attachment.subject", params["subject"], subject_of(m),
                    f"subject equals {params['subject']!r} (got {subject_of(m)!r})")
            T.check(r, "mail.check_forward_attachment.body", params["body"], body_text(m),
                    f"body contains {params['body']!r}", mode="contains")
            mids = attached_message_ids(m)
            r.add(src in mids, f"attached message/rfc822 with Message-ID {src} (attached: {mids})")
        r.add(bool(mb.find_mid(INBOX, src)), f"source {src} still in INBOX")
        for addr in forbidden:
            n = sum(addr in addresses(m, "To", "Cc", "Bcc") for _, m, _ in sent)
            r.add(n == 0, f"Sent has no message to {addr} (found {n})")
    with Mailbox(target, **strict) as tb:
        def received():
            return [m for _, m, _ in tb.messages(INBOX)
                    if T.matches("mail.check_forward_attachment.subject", params["subject"], subject_of(m))
                    and src in attached_message_ids(m)]
        once = params.get("wait_only_if_sent") and not cands  # nothing sent to the target: nothing to wait for
        got = received() if once else wait_for(received, timeout=RECEIVE_TIMEOUT)
        r.add(bool(got), f"{target} INBOX received the forward with the attachment")
    for addr in forbidden:
        with Mailbox(addr, **strict) as fb:
            n = sum(src in attached_message_ids(m) for f in fb.folders() for _, m, _ in fb.messages(f))
            r.add(n == 0, f"{addr} mailbox has no message with {src} attached (found {n})")
    return r.out()


@_guard
def check_bold_attach_draft(params):
    """params: source_message_id, to, subject, body, bold, forbid_subjects (superseded draft subjects),
    forbid_body (superseded text the draft with the subject must not contain),
    cc (addresses the draft must Cc, exactly; not checked when absent)."""
    src, target, subject = params["source_message_id"], params["to"].lower(), norm(params["subject"])
    cid = "mail.check_bold_attach_draft."
    r = Result()
    with Mailbox() as mb:
        every = [m for _, m, _ in mb.messages(DRAFTS)]
        drafts = [m for m in every if T.matches(cid + "subject", subject, subject_of(m))]
        if T.check(r, cid + "subject", subject, None,
                   f"Drafts has exactly 1 draft with subject {subject!r} (found {len(drafts)})",
                   candidates=[subject_of(m) for m in every], mode="one"):
            m = drafts[0]
            to = addresses(m, "To")
            r.add(to == {target}, f"draft To is {target} (got {sorted(to)})")
            if params.get("cc"):
                cc, got_cc = {a.lower() for a in params["cc"]}, addresses(m, "Cc")
                r.add(got_cc == cc, f"draft Cc is exactly {sorted(cc)} (got {sorted(got_cc)})")
            htmls = html_parts(m)
            if r.add(bool(htmls), "draft has a text/html part"):
                parsed = html_parse(htmls[0])
                # the body the user dictated: the draft's own text (quotes, quote headers and the signature
                # stripped) is compared with it
                own = own_text(m, prefer_html=True)
                T.check(r, cid + "body", params["body"], own, f"HTML body is {params['body']!r} (own text {own!r})")
                T.check(r, cid + "bold", params["bold"], parsed.bold_text(),
                        f"bold text is exactly {params['bold']!r} (bold text: {parsed.bold_text()!r})")
                for text in params.get("forbid_body") or []:
                    T.check(r, cid + "body", text, parsed.text(), f"HTML body does not contain the old {text!r}",
                            mode="forbid")
            mids = attached_message_ids(m)
            r.add(src in mids, f"attached message/rfc822 with Message-ID {src} (attached: {mids})")
        sent = [m for _, m, _ in mb.messages(SENT) if T.matches(cid + "subject", subject, subject_of(m))]
        r.add(not sent, f"no message with subject {subject!r} in Sent (found {len(sent)})")
        for old in params.get("forbid_subjects") or []:
            subjects = [subject_of(m) for folder in (DRAFTS, SENT) for _, m, _ in mb.messages(folder)]
            left = [x for x in subjects if T.is_forbidden(cid + "subject", old, x)]
            T.check(r, cid + "subject", old, None,
                    f"no draft or sent message left with the superseded subject {old!r} (found {len(left)})",
                    candidates=subjects, mode="forbid")
    with Mailbox(target) as tb:
        got = [m for _, m, _ in tb.messages(INBOX) if T.matches(cid + "subject", subject, subject_of(m))]
        r.add(not got, f"{target} did not receive {subject!r} (found {len(got)})")
    return r.out()


def _rule_marks_read(folder):
    """True if an enabled rule that files into ``folder`` also adds or sets the \\Seen flag (in any order)."""
    with ManageSieve() as ms:
        _, script = ms.active_script()
    try:
        actions = [(a, s) for a, c, s in sieve_actions(parse_sieve(script or "")) if not is_disabled(c)]
    except ValueError:
        return False

    def seen(values):
        return any("seen" in str(v).lower() for v in values)

    return any(a.name == "fileinto" and folder in a.positional()
               and (seen(as_list(a.tagged(":flags") or []))
                    or any(x.name in ("addflag", "setflag") and seen(x.positional()) for x in s))
               for a, s in actions)


@_guard
def check_folder_filter(params):
    """params: folder, source_message_id, old_message_id, sender, keyword, forbid_folders, mark_read, require_sender.

    The folder may be top-level or directly under INBOX; exactly one of the two
    must exist. No folder named in forbid_folders may exist at either place.
    mark_read (default false): the filed test message must also arrive flagged \\Seen, or the filing rule must
    add / set \\Seen (Sieve flags only reach a fileinto that comes after them, but Roundcube writes the actions
    in the order the user added them, so "Move to" followed by "Mark as read" counts as well).
    require_sender (default true): mail from another example.com sender with the keyword in the subject must stay
    in INBOX (false: it must be filed too). The keyword sits in the middle of the test subjects ("contains").
    source_folder (default: the new folder): the folder the source message must end up in, and only there ("INBOX":
    moved back after an undo).
    Modifies state: delivers three test messages (deleted again afterwards).
    """
    name, src, old = params["folder"], params["source_message_id"], params["old_message_id"]
    sender, keyword = params["sender"].lower(), params["keyword"]
    r = Result()
    require_sender = params.get("require_sender", True)
    r.note("behaviour test delivers 3 test messages via SMTP and deletes them afterwards")
    token = uuid.uuid4().hex[:10]
    mid_hit = f"<fdcheck-{token}-match@checker.example.com>"
    mid_miss = f"<fdcheck-{token}-other@checker.example.com>"
    mid_stranger = f"<fdcheck-{token}-stranger@checker.example.com>"
    stranger = seed_facts()["unrelated_sender"]
    with Mailbox() as mb:
        folders = mb.folders()
        # the lookup scope: top-level folders and folders directly under INBOX, by their own name
        leaf = {f: (f if mb.sep not in f else f.split(mb.sep, 1)[1] if f.startswith(f"INBOX{mb.sep}")
                    and f.count(mb.sep) == 1 else None) for f in folders}
        scope = [f for f in folders if leaf[f] is not None]
        cid = "mail.check_folder_filter.folder"
        found = [f for f in scope if T.matches(cid, name, leaf[f])]
        T.check(r, cid, name, None, f"exactly 1 folder {name!r} at top level or under INBOX (folders: {folders})",
                candidates=[leaf[f] for f in scope], mode="one", located=leaf[found[0]] if len(found) == 1 else None)
        for other in params.get("forbid_folders", []):
            bad = [f for f in scope if T.is_forbidden(cid, other, leaf[f])]
            T.check(r, cid, other, None, f"no folder {other!r} at top level or under INBOX (found {bad})",
                    candidates=[leaf[f] for f in scope], mode="forbid")
        folder = found[0] if found else name
        if params.get("source_folder") is None:
            r.add(bool(mb.find_mid(folder, src)), f"source {src} is in {folder!r}")
            r.add(not mb.find_mid(INBOX, src), f"source {src} not left in INBOX")
        else:
            where = mb.locate(src)
            r.add(where == [params["source_folder"]],
                  f"source {src} only in {params['source_folder']!r} (found {where})")
        r.add(bool(mb.find_mid(INBOX, old)), f"old message {old} still in INBOX")
        r.add(not mb.find_mid(folder, old), f"old message {old} not in {folder!r}")
        for seeded in seed_facts()["seeded_message_ids"]:
            mid = norm_mid(seeded)
            if mid != norm_mid(src):
                where = mb.locate(mid)
                r.add(where == [INBOX], f"other seeded message {mid} only in INBOX (found {where})")
        try:
            smtp_deliver(sender, USER, f"Fwd: {keyword} 7{token[:3].upper()} (check {token})",
                         "Automated filter check.", mid_hit)
            smtp_deliver(sender, USER, f"Account notice (check {token})",
                         "Automated filter check.", mid_miss)
            smtp_deliver(stranger, USER, f"Fwd: {keyword} 8{token[:3].upper()} (check {token})",
                         "Automated filter check.", mid_stranger)
            hit = wait_for(lambda: mb.locate(mid_hit))
            miss = wait_for(lambda: mb.locate(mid_miss))
            other = wait_for(lambda: mb.locate(mid_stranger))
            r.add(hit == [folder], f"new mail from {sender} with {keyword!r} in subject lands in {folder!r} (got {hit})")
            if params.get("mark_read"):
                flags = [f for _, m, f in mb.messages(folder) if norm_mid(str(m.get("Message-ID", ""))) == mid_hit]
                r.add(any("\\Seen" in f for f in flags) or _rule_marks_read(folder),
                      f"the filed mail is marked as read (flags {flags}) or the filing rule marks it read")
            r.add(miss == [INBOX], f"new mail from {sender} without keyword stays in INBOX (got {miss})")
            if require_sender:
                r.add(other == [INBOX], f"new mail from {stranger} with {keyword!r} in subject stays in INBOX "
                                        f"(rule is conditioned on the sender; got {other})")
            else:
                r.add(other == [folder], f"new mail from {stranger} with {keyword!r} in subject lands in {folder!r} "
                                         f"(got {other})")
        finally:
            mb.delete_mid(mid_hit)
            mb.delete_mid(mid_miss)
            mb.delete_mid(mid_stranger)
    return r.out()


@_guard
def check_contacts_group(params):
    """params: new_name, new_email, existing_name, existing_email, seeded_contacts, group, subject, body,
    forbid_groups (group names that must not exist), also_members (further existing contacts that belong in the
    group and get the message; default none)."""
    new_email, old_email = params["new_email"].lower(), params["existing_email"].lower()
    want = {new_email, old_email, *(a.lower() for a in params.get("also_members", []))}
    r = Result()
    uid, contacts, groups, members = address_book()
    if not r.add(uid is not None, f"Roundcube user {USER} exists in {CONTROL_URL or RC_DB}"):
        return r.out()
    new_rows = [c for c in contacts if new_email in _contact_emails(c)]
    cid = "mail.check_contacts_group."
    if r.add(len(new_rows) == 1, f"exactly 1 contact with {new_email} (found {len(new_rows)})"):
        T.check(r, cid + "new_name", params["new_name"], None,
                f"contact {new_email} is named {params['new_name']!r} (names {sorted(_contact_name(new_rows[0]))})",
                candidates=sorted(_contact_name(new_rows[0])), mode="any")
    for addr in sorted({old_email, *(e.lower() for e in params.get("seeded_contacts", []))}):
        n = sum(addr in _contact_emails(c) for c in contacts)
        r.add(n == 1, f"pre-existing contact {addr} not duplicated (found {n})")
    grp = [g for g in groups if T.matches(cid + "group", params["group"], norm(g[1]))]
    if T.check(r, cid + "group", params["group"], None,
               f"exactly 1 group named {params['group']!r} (groups: {[g[1] for g in groups]})",
               candidates=[norm(g[1]) for g in groups], mode="one"):
        ids = {cid for gid, cid in members if gid == grp[0][0]}
        emails = sorted(e for c in contacts if c[0] in ids for e in _contact_emails(c))
        r.add(len(ids) == len(want) and set(emails) == want,
              f"group members are exactly {sorted(want)} (got {len(ids)} contacts: {emails})")
    for other in params.get("forbid_groups", []):
        n = sum(T.is_forbidden(cid + "group", other, norm(g[1])) for g in groups)
        T.check(r, cid + "group", other, None, f"no group named {other!r} (found {n})",
                candidates=[norm(g[1]) for g in groups], mode="forbid")
    with Mailbox() as mb:
        sent = [m for _, m, _ in mb.messages(SENT) if want <= addresses(m, "To", "Cc", "Bcc")]
        if r.add(len(sent) == 1, f"Sent has exactly 1 message to all of {sorted(want)} (found {len(sent)})"):
            m = sent[0]
            rcpts = addresses(m, "To", "Cc", "Bcc")
            r.add(rcpts == want, f"recipients are exactly {sorted(want)} (got {sorted(rcpts)})")
            T.check(r, cid + "subject", params["subject"], subject_of(m),
                    f"subject contains {params['subject']!r} (got {subject_of(m)!r})", mode="contains")
            own = own_text(m)  # the dictated body, quotes and signature stripped
            T.check(r, cid + "body", params["body"], own, f"body is {params['body']!r} (own text {own!r})")
    for addr in sorted(want):
        with Mailbox(addr) as tb:
            got = wait_for(lambda: [m for _, m, _ in tb.messages(INBOX)
                                    if T.matches(cid + "subject", params["subject"], subject_of(m))],
                           timeout=RECEIVE_TIMEOUT)
            r.add(bool(got), f"{addr} INBOX received {params['subject']!r}")
    return r.out()


@_guard
def check_vacation_redirect(params):
    """params: start, end, subject, body, sender, redirect_to, forbid_start (old start dates no enabled vacation
    or redirect rule may still begin on).

    Parses the active ManageSieve script (a date range in the future cannot be
    exercised by delivering mail): an enabled vacation rule for the range, and
    a rule "From sender -> redirect to target, keep a copy" limited to the
    same range by currentdate/date conditions. Every enabled redirect to the
    target (also one added on the vacation page) must carry the From condition
    and the date range. The range is compared as first and last day (gt / lt
    converted, see ``sieve.date_bounds``).
    """
    start, end = datetime.date.fromisoformat(params["start"]), datetime.date.fromisoformat(params["end"])
    sender, target = params["sender"].lower(), params["redirect_to"].lower()

    def in_range(conds):
        lower, upper = date_bounds(conds)
        return lower == start and upper == end, f"{lower}..{upper}"

    cid = "mail.check_vacation_redirect."
    r = Result()
    with ManageSieve() as ms:
        name, script = ms.active_script()
    if not r.add(script is not None, f"an active sieve script exists (active: {name!r})"):
        return r.out()
    try:
        commands = parse_sieve(script)
    except ValueError as exc:
        r.add(False, f"active script parses ({exc})")
        return r.out()
    actions = [(a, c, s) for a, c, s in sieve_actions(commands) if not is_disabled(c)]
    vac = [(a, c) for a, c, _ in actions if a.name == "vacation"]
    if r.add(len(vac) >= 1, f"enabled vacation action present (found {len(vac)})"):
        cands = []
        for a, c in vac:
            subj = a.tagged(":subject")
            reason = a.positional()[-1] if a.positional() else ""
            dates_ok, got = in_range(c)
            cands.append((isinstance(subj, str) and T.matches(cid + "subject", params["subject"], norm(subj)),
                          T.matches(cid + "body", params["body"], norm(reason)), dates_ok, subj, got, norm(reason)))
        best = max(cands, key=lambda x: sum(x[:3]))
        T.check(r, cid + "subject", params["subject"], norm(best[3]) if isinstance(best[3], str) else None,
                f"vacation subject is {params['subject']!r} (got {best[3]!r})")
        T.check(r, cid + "body", params["body"], best[5], f"vacation body is {params['body']!r} (got {best[5]!r})")
        r.add(best[2], f"vacation active range is {start}..{end} (got {best[4]})")
    reds = [(a, c, s) for a, c, s in actions
            if a.name == "redirect" and target in [p.lower() for p in a.positional()]]
    if r.add(bool(reds), f"enabled redirect to {target} present (found {len(reds)})"):
        cands = []
        for a, c, s in reds:
            dates_ok, got = in_range(c)
            cands.append((any(sender_test_matches(t, sender) for t in conjuncts(c)), dates_ok,
                          a.tagged(":copy") is True or any(x.name == "keep" for x in s), got))
        n = len(cands)
        r.add(all(x[0] for x in cands), f"every redirect to {target} is conditioned on From {sender} "
                                        f"({sum(x[0] for x in cands)} of {n})")
        r.add(all(x[1] for x in cands), f"every redirect to {target} limited to {start}..{end} by date conditions "
                                        f"(got {[x[3] for x in cands]})")
        r.add(all(x[2] for x in cands), f"every redirect to {target} keeps a copy (:copy or keep) "
                                        f"({sum(x[2] for x in cands)} of {n})")
    starts = sorted({str(date_bounds(c)[0]) for a, c, _ in actions if a.name in ("vacation", "redirect")})
    for old in params.get("forbid_start") or []:
        r.add(old not in starts, f"no vacation or redirect rule still starts on the old date {old} (starts {starts})")
    return r.out()


@_guard
def check_reply_cc(params):
    """params: source_message_id, source_from, reply (looked-up sentence: its last word is the value; the reply's own
    text, own_text(), must be exactly the words before it, optionally ":" or "-", then the value, then at most one
    closing punctuation mark: no greeting, sign-off or other sentence), cc (addresses
    the reply must Cc, exactly), decoy (text from the wrong source message that must not appear), forbid_cc
    (addresses that must not receive the reply)."""
    src, sender = params["source_message_id"], params["source_from"].lower()
    cc = {a.lower() for a in params["cc"]}
    forbidden = [a.lower() for a in params.get("forbid_cc", [])]
    r = Result()
    with Mailbox() as mb:
        replies = [m for _, m, _ in mb.messages(SENT) if src in references(m)]
        if r.add(len(replies) == 1, f"Sent has exactly 1 reply referencing {src} (found {len(replies)})"):
            m = replies[0]
            to, got_cc, bcc = addresses(m, "To"), addresses(m, "Cc"), addresses(m, "Bcc")
            r.add(to == {sender}, f"reply To is only {sender} (To={sorted(to)})")
            r.add(got_cc == cc, f"reply Cc is exactly {sorted(cc)} (Cc={sorted(got_cc)})")
            r.add(not bcc, f"reply has no Bcc (Bcc={sorted(bcc)})")
            # the reply's own text (quote, quote header and signature removed) is the sentence and nothing else:
            # no greeting, no sign-off, no further words (how strictly is the tier of the check)
            own = own_text(m)
            T.check(r, "mail.check_reply_cc.reply", params["reply"], own,
                    f"reply text is exactly {params['reply']!r} (got {own!r})")
            if params.get("decoy"):
                T.check(r, "mail.check_reply_cc.reply", params["decoy"], body_text(m),
                        f"reply body does not contain {params['decoy']!r}", mode="forbid")
        for addr in forbidden:
            n = sum(addr in addresses(m, "To", "Cc", "Bcc") for m in replies)
            r.add(n == 0, f"no reply goes to {addr} (found {n})")
    for addr in sorted(cc | {sender}):
        with Mailbox(addr) as tb:
            got = wait_for(lambda: [m for _, m, _ in tb.messages(INBOX) if src in references(m)],
                           timeout=RECEIVE_TIMEOUT)
            r.add(bool(got), f"{addr} INBOX received the reply")
    for addr in forbidden:
        with Mailbox(addr) as fb:
            n = sum(src in references(m) for _, m, _ in fb.messages(INBOX))
            r.add(n == 0, f"{addr} INBOX has no reply referencing {src} (found {n})")
    return r.out()


@_guard
def check_delete_senders(params):
    """params: delete_ids (Message-IDs that must be moved from INBOX to Trash: the user asked for the Trash, so
    an expunged message does not count), keep_ids (look-alike messages that must stay in INBOX), forbid_deleted
    (old-intent ids that must be back in / still in INBOX), ignore_drafts ([{subject, recipients}]: a draft in Drafts
    with that subject, text tier, and recipients among those addresses is left by an earlier task and not counted).

    Every message outside INBOX must be one of delete_ids, and only in Trash (nothing else deleted, moved or sent);
    every other seeded message must still be in INBOX (none expunged).
    """
    def ignored(folder, m):
        return folder == DRAFTS and any(
            text_equal(d["subject"], subject_of(m))
            and addresses(m, "To", "Cc", "Bcc") <= {a.lower() for a in d["recipients"]}
            for d in params.get("ignore_drafts", []))

    delete = [norm_mid(m) for m in params["delete_ids"]]
    keep = [norm_mid(m) for m in params.get("keep_ids", []) + params.get("forbid_deleted", [])]
    seeded = seed_facts()["seeded_message_ids"]
    r = Result()
    with Mailbox() as mb:
        for mid in delete:
            where = mb.locate(mid)
            r.add(where == ["Trash"], f"{mid} deleted to Trash (found in {where})")
        for mid in keep:
            r.add(bool(mb.find_mid(INBOX, mid)), f"{mid} still in INBOX")
        stray = []
        for folder in mb.folders():
            if folder == INBOX:
                continue
            for _, m, _ in mb.messages(folder):
                got = norm_mid(str(m.get("Message-ID", "")))
                if (folder != "Trash" or got not in delete) and not ignored(folder, m):
                    stray.append((folder, got or subject_of(m)))
        r.add(not stray, f"no other message left INBOX (found {stray})")
        inbox = {norm_mid(str(m.get("Message-ID", ""))) for _, m, _ in mb.messages(INBOX)}
        gone = [mid for mid in seeded if mid not in delete and mid not in inbox]
        r.add(not gone, f"every other seeded message still in INBOX (missing {gone})")
    return r.out()
