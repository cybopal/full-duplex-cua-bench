"""Reading e-mail messages: addresses, subject, visible text, bold text, a reply's own words, attachments.

All functions take :class:`email.message.EmailMessage` objects (parsed with ``email.policy.default``) and never
touch a server. Text is returned with runs of whitespace collapsed (:func:`norm`).
"""
from __future__ import annotations

import email
import re
from email import policy
from email.utils import getaddresses
from html.parser import HTMLParser


def norm(text):
    return " ".join((text or "").replace("\xa0", " ").split())


def norm_mid(mid):
    return (mid or "").strip()


def addresses(msg, *headers):
    values = []
    for h in headers:
        values.extend(str(v) for v in msg.get_all(h, []))
    return {a.strip().lower() for _, a in getaddresses(values) if a.strip()}


def subject_of(msg):
    return norm(str(msg.get("Subject", "")))


def iter_parts(msg):
    """Yield leaf parts of ``msg`` without descending into attached messages."""
    if msg.get_content_type() == "message/rfc822":
        yield msg
    elif msg.is_multipart():
        for part in msg.get_payload():
            yield from iter_parts(part)
    else:
        yield msg


def part_text(part):
    try:
        return part.get_content()
    except Exception:
        payload = part.get_payload(decode=True) or b""
        return payload.decode(part.get_content_charset() or "utf-8", "replace")


class _HTMLText(HTMLParser):
    """Collects visible text; tracks which characters are rendered bold."""

    VOID = {"br", "img", "meta", "hr", "input", "link", "col", "area", "base", "wbr", "source"}
    BLOCK = {"p", "div", "br", "li", "tr", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "table"}
    HIDDEN = {"head", "style", "script", "title"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []  # (tag, bold, hidden)
        self.chunks = []  # (text, bold)

    def _state(self):
        return self.stack[-1][1:] if self.stack else (False, False)

    def handle_starttag(self, tag, attrs):
        bold, hidden = self._state()
        if tag in self.BLOCK:
            self.chunks.append((" ", False))
        if tag in self.VOID:
            return
        if tag in ("b", "strong"):
            bold = True
        style = (dict(attrs).get("style") or "").lower()
        m = re.search(r"font-weight\s*:\s*([a-z0-9]+)", style)
        if m:
            w = m.group(1)
            if w in ("bold", "bolder") or (w.isdigit() and int(w) >= 600):
                bold = True
            elif w in ("normal", "lighter") or (w.isdigit() and int(w) < 600):
                bold = False
        if tag in self.HIDDEN:
            hidden = True
        self.stack.append((tag, bold, hidden))

    def handle_endtag(self, tag):
        if tag in self.BLOCK:
            self.chunks.append((" ", False))
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        bold, hidden = self._state()
        if not hidden:
            self.chunks.append((data, bold))

    def text(self):
        return norm("".join(t for t, _ in self.chunks))

    def bold_text(self):
        return norm(" ".join(t for t, b in self.chunks if b))


def html_parse(html):
    p = _HTMLText()
    p.feed(html)
    p.close()
    return p


def body_text(msg):
    """Plain + HTML text of the message itself (attached messages excluded)."""
    texts = []
    for part in iter_parts(msg):
        if part.get_content_disposition() == "attachment":
            continue
        ctype = part.get_content_type()
        if ctype == "text/plain":
            texts.append(norm(part_text(part)))
        elif ctype == "text/html":
            texts.append(html_parse(part_text(part)).text())
    return " \n ".join(texts)


# The header a mail client writes right before a quoted "> " block, in English or Chinese: an attribution line
# "On <date>, <sender> wrote:" (it may wrap onto up to four lines), or a block of header lines
# (From: / Sent: / To: / Cc: / Subject: / Date:).
_WROTE = re.compile("(wrote|\u5199\u9053)\\s*[:\uff1a]\\s*$")
_HEAD_START = re.compile("^\\s*(On\\b|\u5728)")
_HEADER_LINE = re.compile(
    "^\\s*(From|Sent|To|Cc|Subject|Date"
    "|\u53d1\u4ef6\u4eba|\u53d1\u9001\u65f6\u95f4|\u6536\u4ef6\u4eba|\u6284\u9001|\u4e3b\u9898)\\s*[:\uff1a]")


class _HTMLLines(HTMLParser):
    """Visible text as lines (block elements break lines); a <blockquote> becomes one "> " line."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines, self.cur, self.quote, self.hidden = [], [], 0, 0

    def _flush(self):
        if self.cur:
            self.lines.append("".join(self.cur))
            self.cur = []

    def handle_starttag(self, tag, attrs):
        if tag == "blockquote":
            if not self.quote:
                self._flush()
                self.lines.append("> ")
            self.quote += 1
        elif tag in _HTMLText.HIDDEN:
            self.hidden += 1
        elif tag in _HTMLText.BLOCK and not self.quote:
            self._flush()

    def handle_endtag(self, tag):
        if tag == "blockquote":
            self.quote = max(0, self.quote - 1)
        elif tag in _HTMLText.HIDDEN:
            self.hidden = max(0, self.hidden - 1)
        elif tag in _HTMLText.BLOCK and not self.quote:
            self._flush()

    def handle_data(self, data):
        if not self.quote and not self.hidden:
            self.cur.append(data.replace("\xa0", " "))

    def result(self):
        self._flush()
        return self.lines


def _strip_quotes(lines):
    """Drop everything after a "-- " signature line, every "> " quote line, and the quote header right before a
    quote block (blank lines between allowed); text above or below the quote stays."""
    out = []
    for ln in lines:
        if ln.rstrip("\r") == "-- ":
            break
        out.append(ln.rstrip("\r"))
    keep = [not ln.lstrip().startswith(">") for ln in out]
    for i in range(len(out)):
        if keep[i] or (i and not keep[i - 1]):
            continue  # not the first line of a quote block
        j = i - 1
        while j >= 0 and not out[j].strip():
            j -= 1
        if j >= 0 and _WROTE.search(out[j]):
            keep[j] = False
            # "On <date>, <sender>" wrapped onto up to 4 lines ("<email>" / "wrote:"): back to its "On" line
            k = next((k for k in range(j, max(-1, j - 4), -1) if _HEAD_START.match(out[k])), None)
            if k is not None and all(out[x].strip() for x in range(k, j)):
                for x in range(k, j):
                    keep[x] = False
        else:
            while j >= 0 and _HEADER_LINE.match(out[j]):
                keep[j] = False
                j -= 1
    return [ln for ln, k in zip(out, keep) if k]


def own_text(msg, prefer_html=False):
    """The message's own words: text/plain if there is one, else the HTML without <blockquote>s; quotes, their headers
    and the signature removed (_strip_quotes), whitespace collapsed. prefer_html: the HTML part first (a draft
    written in the HTML editor, whose text/plain copy Roundcube generates from it)."""
    parts = [p for p in iter_parts(msg) if p.get_content_disposition() != "attachment"]
    plain = [p for p in parts if p.get_content_type() == "text/plain"]
    if plain and not (prefer_html and any(p.get_content_type() == "text/html" for p in parts)):
        lines = part_text(plain[0]).splitlines()
    else:
        rich = [p for p in parts if p.get_content_type() == "text/html"]
        if not rich:
            return ""
        h = _HTMLLines()
        h.feed(part_text(rich[0]))
        h.close()
        lines = h.result()
    return norm(" ".join(_strip_quotes(lines)))


def html_parts(msg):
    return [part_text(p) for p in iter_parts(msg)
            if p.get_content_type() == "text/html" and p.get_content_disposition() != "attachment"]


def attached_message_ids(msg):
    """Message-IDs of attached messages (message/rfc822 parts or .eml files)."""
    mids = []
    for part in iter_parts(msg):
        inner = None
        filename = (part.get_filename() or "").lower()
        if part.get_content_type() == "message/rfc822":
            payload = part.get_payload()
            inner = payload[0] if isinstance(payload, list) and payload else None
        elif filename.endswith(".eml"):
            raw = part.get_payload(decode=True) or b""
            inner = email.message_from_bytes(raw, policy=policy.default)
        if inner is not None:
            mids.append(norm_mid(str(inner.get("Message-ID", ""))))
    return mids


def references(msg):
    refs = " ".join(str(msg.get(h, "")) for h in ("In-Reply-To", "References"))
    return set(re.findall(r"<[^<>\s]+>", refs))
