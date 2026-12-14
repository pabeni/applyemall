"""Headless UI flow with mocked HTTP (Suie, patchwork, lore), all in dry-run."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import httpx

from applyemall.config import Config, PatchworkCfg
from applyemall.sources.suie import parse_html
from applyemall.ui.app import ApplyEmAllApp
from applyemall.ui.main_screen import MainScreen
from applyemall.ui.modals import ConfirmModal, MailPreviewModal
from applyemall.ui.patch_screen import PatchScreen
from applyemall.ui.series_screen import SeriesScreen

ME = "Me Maintainer <me@example.org>"
EDITOR = r'''
import sys
p = sys.argv[1]
text = open(p).read()
head, body = text.split("\n\n", 1)
lines = body.split("\n")
i = next(i for i, l in enumerate(lines) if l.startswith("> "))
lines.insert(i + 1, "\nPlease fix this.\n")
open(p, "w").write(head + "\n\n" + "\n".join(lines))
'''


def raw_mail(msgid: str, subject: str, body: str) -> bytes:
    return (f"From git@z Thu Jan  1 00:00:00 1970\nFrom: Author One <one@example.com>\n"
            f"To: netdev@vger.kernel.org\nCc: Reviewer <rev@example.com>\n"
            f"Subject: {subject}\nDate: Mon, 07 Dec 2026 10:00:00 +0000\n"
            f"Message-ID: <{msgid}>\n\n{body}").encode()


def make_handler(fixture_html: str):
    series = {s.id: s for s in parse_html(fixture_html).series}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://suie.test/suie.html":
            return httpx.Response(200, text=fixture_html)
        m = re.match(r"https://pw\.test/api/series/(\d+)/$", url)
        if m:
            s = series[int(m.group(1))]
            cover = None
            if s.id == 1235019:
                cover = {"id": 9, "msgid": "<cover1@example.org>", "name": "[PATCH net 0/3] " + s.title,
                         "mbox": "https://pw.test/cover/9/mbox/"}
            return httpx.Response(200, json={"id": s.id, "cover_letter": cover, "patches": [
                {"id": p.id, "msgid": f"<p{p.id}@example.org>", "name": p.name,
                 "mbox": f"https://pw.test/patch/{p.id}/mbox/"} for p in s.patches]})
        if url == "https://pw.test/cover/9/mbox/":
            return httpx.Response(200, content=raw_mail(
                "cover1@example.org", "[PATCH net 0/3] cover",
                "This is the cover letter.\n\nAuthor One (3):\n  x\n"))
        m = re.match(r"https://pw\.test/api/patches/(\d+)/$", url)
        if m:
            return httpx.Response(200, json={"id": int(m.group(1)), "content": "Commit message.",
                                             "diff": "diff --git a/x.c b/x.c\n--- a/x.c\n+++ b/x.c\n"
                                                     "@@ -1 +1 @@\n-int a;\n+int b;\n"})
        m = re.match(r"https://lore\.kernel\.org/all/(.+)/raw$", url)
        if m:
            msgid = m.group(1)
            return httpx.Response(200, content=raw_mail(
                msgid, "[PATCH net 1/3] tcp: thing",
                "Commit message.\n\nSigned-off-by: Author One <one@example.com>\n---\n"
                "diff --git a/x.c b/x.c\n@@ -1 +1 @@\n-int a;\n+int b;\n-- \n2.47.0\n"))
        return httpx.Response(404)

    return handler


async def wait_for(pilot, cond, tries: int = 100):
    for _ in range(tries):
        await pilot.pause(0.05)
        if cond():
            return
    raise AssertionError("condition not met")


async def test_ui_flow(tmp_path: Path, fixture_html: str):
    editor = tmp_path / "editor.py"
    editor.write_text(EDITOR)
    cfg = Config(dry_run=True)
    cfg.suie.url = "https://suie.test/suie.html"
    cfg.patchwork = PatchworkCfg(url="https://pw.test")
    cfg.mail.from_ = ME
    cfg.mail.editor = f"{sys.executable} {editor}"
    app = ApplyEmAllApp(cfg, transport=httpx.MockTransport(make_handler(fixture_html)),
                        start_queue=False)
    async with app.run_test(size=(180, 50)) as pilot:
        review = app.main.query_one("#review")
        await wait_for(pilot, lambda: review.row_count == 2)
        await pilot.press("down", "enter")
        await wait_for(pilot, lambda: isinstance(app.screen, SeriesScreen))
        scr = app.screen
        assert scr.series.id == 1235019
        await wait_for(pilot, lambda: "cover letter" in str(scr.query_one("#cover").render()))
        assert scr.query_one("#patches").row_count == 3

        # Awaiting upstream, dry-run
        await pilot.press("u")
        await wait_for(pilot, lambda: isinstance(app.screen, ConfirmModal))
        await pilot.press("y")
        await wait_for(pilot, lambda: isinstance(app.screen, MainScreen))
        act = app.store.actions()[0]
        assert act["action"] == "state:awaiting-upstream" and act["dry_run"] == 1
        assert review.row_count == 2  # dry-run does not hide the series

        # open the series again, then its first patch, then Changes Requested on it
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, SeriesScreen))
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(app.screen, PatchScreen))
        await wait_for(pilot, lambda: "+int b;" in app.screen.text)
        await pilot.press("c")
        await wait_for(pilot, lambda: isinstance(app.screen, MailPreviewModal), tries=200)
        d = app.screen.draft
        assert "Please fix this." in d.body
        assert d.in_reply_to == "<p15064749@example.org>"
        assert d.to == ["Author One <one@example.com>"]
        assert "2.47.0" not in d.body
        await pilot.press("s")
        await wait_for(pilot, lambda: isinstance(app.screen, MainScreen))
        await wait_for(pilot, lambda: app.store.actions()[0]["action"] == "state:changes-requested")
        acts = app.store.actions()
        assert [a["action"] for a in acts[:2]] == ["state:changes-requested", "mail-cr"]
        assert all(a["dry_run"] for a in acts)
        assert app.request_log.non_get() == []
