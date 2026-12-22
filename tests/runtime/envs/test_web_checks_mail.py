"""The pure helpers of the mail checks: message text and the Sieve parser, on invented messages and scripts."""
import datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser

import pytest

from duplexcua.envs.web.checks import mail_text as M
from duplexcua.envs.web.checks import sieve as S


def parsed(message: EmailMessage) -> EmailMessage:
    """The message as a mail server returns it."""
    return BytesParser(policy=policy.default).parsebytes(message.as_bytes())


def reply(plain=None, html=None) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = "Re:  Picnic   plans"
    message["To"] = "Ada <ADA@example.org>, bo@example.org"
    message["Cc"] = "cy@example.org"
    message["In-Reply-To"] = "<one@example.org>"
    message["References"] = "<zero@example.org> <one@example.org>"
    if plain is not None:
        message.set_content(plain)
    if html is not None:
        (message.add_alternative if plain is not None else message.set_content)(html, subtype="html")
    return parsed(message)


def test_headers():
    message = reply("hello")
    assert M.subject_of(message) == "Re: Picnic plans"
    assert M.addresses(message, "To") == {"ada@example.org", "bo@example.org"}
    assert M.addresses(message, "To", "Cc", "Bcc") == {"ada@example.org", "bo@example.org", "cy@example.org"}
    assert M.references(message) == {"<zero@example.org>", "<one@example.org>"}


def test_own_text_drops_quote_header_and_signature():
    plain = ("Saturday works.\n\nOn Mon, 3 Jan 2030, Ada <ada@example.org>\nwrote:\n> Which day suits you?\n> Tell me.\n"
             "\nSee you there.\n-- \nBo\n")
    assert M.own_text(reply(plain)) == "Saturday works. See you there."
    headed = "Fine.\n\nFrom: Ada\nSent: Monday\nSubject: Picnic\n\n> Which day?\n"
    assert M.own_text(reply(headed)) == "Fine."
    assert M.body_text(reply("a\n> quoted")) == "a > quoted"


def test_own_text_of_html_and_bold_text():
    html = ("<html><head><title>t</title></head><body><p>Bring <b>two</b> <span style='font-weight: 700'>chairs</span>"
            "</p><blockquote><p>old words</p></blockquote><div>please</div></body></html>")
    message = reply(html=html)
    assert M.own_text(message) == "Bring two chairs please"
    page = M.html_parse(M.html_parts(message)[0])
    assert page.text() == "Bring two chairs old words please" and page.bold_text() == "two chairs"
    both = reply("plain words", "<p>html words</p>")
    assert M.own_text(both) == "plain words" and M.own_text(both, prefer_html=True) == "html words"
    assert M.own_text(parsed(EmailMessage())) == ""


def test_attached_message_ids():
    inner = EmailMessage()
    inner["Message-ID"] = "<inner@example.org>"
    inner.set_content("the original")
    outer = EmailMessage()
    outer.set_content("see attached")
    outer.add_attachment(inner)
    outer.add_attachment(inner.as_bytes(), maintype="application", subtype="octet-stream", filename="copy.EML")
    message = parsed(outer)
    assert M.attached_message_ids(message) == ["<inner@example.org>", "<inner@example.org>"]
    assert M.body_text(message) == "see attached"


SCRIPT = '''
require ["fileinto", "vacation", "date", "relational", "copy", "imap4flags"];
# rule:[away]
if allof (currentdate :value "ge" "date" "2030-07-01", currentdate :value "lt" "date" "2030-07-15")
{
    vacation :subject "Away" :days 1 text:
Back on the 15th.
..dot line
.
;
}
if allof (header :contains "from" "ada@example", date :value "gt" "received" "date" "2030-06-30")
{
    redirect :copy "bo@example.org";
}
elsif address :is "from" ["cy@example.org", "di@example.org"] { fileinto :flags "\\\\Seen" "Lists"; stop; }
if false { fileinto "Never"; }
if not true { keep; }
'''


def test_sieve_actions_and_conditions():
    actions = {a.name: (a, conds, siblings) for a, conds, siblings in S.sieve_actions(S.parse_sieve(SCRIPT))
               if a.name not in ("require", "stop")}
    assert set(actions) == {"vacation", "redirect", "fileinto", "keep"}
    vacation, conds, _ = actions["vacation"]
    assert vacation.tagged(":subject") == "Away" and vacation.tagged(":days") == "1"
    assert vacation.positional() == ["Back on the 15th.\n.dot line"]
    assert S.date_bounds(conds) == (datetime.date(2030, 7, 1), datetime.date(2030, 7, 14))
    redirect, conds, _ = actions["redirect"]
    assert redirect.tagged(":copy") is True and redirect.positional() == ["bo@example.org"]
    assert S.date_bounds(conds) == (datetime.date(2030, 7, 1), None)
    assert [S.sender_test_matches(t, "ada@example.org") for t in S.conjuncts(conds)] == [True, False]
    assert not S.is_disabled(conds)
    assert S.is_disabled(actions["keep"][1])


def test_sieve_sender_tests():
    def first_test(script):
        return S.parse_sieve(script)[0].tests[0]
    assert S.sender_test_matches(first_test('if address :is "from" ["a@x.org", "b@x.org"] { keep; }'), "b@x.org")
    assert S.sender_test_matches(first_test('if header "From" "b@x.org" { keep; }'), "b@x.org")
    assert S.sender_test_matches(first_test('if header :matches "from" "*b@x.org*" { keep; }'), "b@x.org")
    assert not S.sender_test_matches(first_test('if header :contains "from" "x.org" { keep; }'), "b@x.org")
    assert not S.sender_test_matches(first_test('if header :is "to" "b@x.org" { keep; }'), "b@x.org")
    assert not S.sender_test_matches(first_test('if size :over 1M { keep; }'), "b@x.org")
    assert S.as_list("a") == ["a"] and S.as_list(["a"]) == ["a"]


@pytest.mark.parametrize("script", ['if header "a" { keep }', "keep; ?", 'fileinto ["a" "b";'])
def test_sieve_syntax_errors(script):
    with pytest.raises(ValueError):
        S.parse_sieve(script)
