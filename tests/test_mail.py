from email import policy
from email.parser import BytesParser

import pytest

from applyemall import mail
from applyemall.config import MailCfg
from applyemall.safety import ExternalWriteBlocked

ME = "Me Maintainer <me@example.org>"

COVER = b"""From git@z Thu Jan  1 00:00:00 1970
From: Alice Author <alice@example.com>
To: netdev@vger.kernel.org
Cc: Bob <bob@example.com>, Me Maintainer <ME@example.org>,
 carol@example.com
Subject: [PATCH net-next v2 0/2] net: make
 things faster
Date: Mon, 07 Dec 2026 10:00:00 +0000
Message-ID: <20261207100000.1-0-alice@example.com>
References: <20261201000000.1-0-alice@example.com>

This series makes things faster.

Patch 1 does A.
Patch 2 does B.

Alice Author (2):
  net: do A
  net: do B

 net/core/dev.c | 2 +-
-- 
2.47.0
"""


def orig():
    return BytesParser(policy=policy.default).parsebytes(COVER.split(b"\n", 1)[1])


def test_build_reply_headers():
    d = mail.build_reply(orig(), ME, cc_always=["netdev@vger.kernel.org", "x@example.org"])
    assert d.to == ["Alice Author <alice@example.com>"]
    assert d.cc == ["netdev@vger.kernel.org", "Bob <bob@example.com>", "carol@example.com",
                    "x@example.org"]
    assert d.subject == "Re: [PATCH net-next v2 0/2] net: make things faster"
    assert d.in_reply_to == "<20261207100000.1-0-alice@example.com>"
    assert d.references == ["<20261201000000.1-0-alice@example.com>",
                            "<20261207100000.1-0-alice@example.com>"]


def test_build_reply_body():
    d = mail.build_reply(orig(), ME, preface="Build fails:\n  x.c:1: error")
    lines = d.body.split("\n")
    assert lines[0] == "Build fails:"
    assert "On Mon, 07 Dec 2026 10:00:00 +0000, Alice Author wrote:" in lines
    assert "> This series makes things faster." in lines
    assert ">" in lines  # blank quoted line
    assert "> 2.47.0" not in d.body  # signature stripped
    assert d.body.endswith("pw-bot: cr\n")
    assert "pw-bot" not in mail.build_reply(orig(), ME, pw_bot=False).body


def test_draft_roundtrip():
    d = mail.build_reply(orig(), ME)
    back = mail.Draft.parse(d.as_text())
    assert back == d


def test_clean_unchanged_and_no_comment():
    d = mail.build_reply(orig(), ME)
    assert mail.clean_after_edit(d.body, d.body) is None
    # only removed some quoted lines: still nothing to say
    trimmed = "\n".join(l for l in d.body.split("\n") if "Patch 1" not in l)
    assert mail.clean_after_edit(trimmed, d.body) is None


def test_clean_trims_trailing_quote_keeps_pwbot():
    d = mail.build_reply(orig(), ME)
    body = d.body.replace("> Patch 1 does A.\n", "> Patch 1 does A.\n\nPlease split A.\n\n")
    out = mail.clean_after_edit(body, d.body)
    assert "Please split A." in out
    assert "> Patch 2 does B." not in out
    assert "> Patch 1 does A." in out
    assert out.rstrip().endswith("pw-bot: cr")


def test_snip():
    lines = [f"> l{i}" for i in range(30)] + ["comment"]
    out = mail.snip_quotes(lines, context=5)
    assert out[0] == "> [...]"
    assert out[1:6] == [f"> l{i}" for i in range(25, 30)]


async def test_send_dry_run_and_guard():
    d = mail.build_reply(orig(), ME)
    r = await mail.send(d, MailCfg(from_=ME), dry_run=True)
    assert r.startswith("dry-run")
    with pytest.raises(ExternalWriteBlocked):
        await mail.send(d, MailCfg(from_=ME), dry_run=False)


async def test_send_stub_command(tmp_path, monkeypatch):
    # a purely local "sendmail" that writes the message to a file
    monkeypatch.delenv("APPLYEMALL_NO_EXTERNAL_WRITES")
    out = tmp_path / "sent.eml"
    d = mail.build_reply(orig(), ME)
    d.body = "Hello ünïcode\n"
    cfg = MailCfg(from_=ME, sendmail_cmd=f"sh -c 'cat > {out}'")
    await mail.send(d, cfg, dry_run=False)
    msg = BytesParser(policy=policy.default).parsebytes(out.read_bytes())
    assert msg["In-Reply-To"] == "<20261207100000.1-0-alice@example.com>"
    assert msg["To"] == "Alice Author <alice@example.com>"
    assert msg.get_content() == "Hello ünïcode\n"
