"""Single patch view."""

from __future__ import annotations

from rich.markup import escape
from rich.syntax import Syntax
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.screen import Screen
from textual.widgets import Footer, Header, Static

from ..models import Patch, Series
from .series_screen import patch_acks, patch_badge

MAX_LINES = 20000


class PatchScreen(Screen):
    BINDINGS = [
        Binding("escape", "app.pop_screen", "Back"),
        Binding("c", "cr", "Changes req. (reply to this patch)"),
    ]

    def __init__(self, series: Series, patch: Patch):
        super().__init__()
        self.series, self.patch = series, patch
        self.text = ""

    def compose(self) -> ComposeResult:
        p = self.patch
        checks = "; ".join(f"{c.context}: {c.state}" for c in p.checks_failed + p.checks_missing)
        yield Header()
        yield Static(
            f"[b]{escape(p.name)}[/b]\nauthor {escape(p.author or '-')}  delegate "
            f"{escape(p.delegate or '-')}  checks {patch_badge(p)} {escape(checks)}\n"
            f"acks / reviews: {escape(patch_acks(p))}\n"
            f"maintainers: {escape(', '.join(p.maintainers) or '-')}", id="patch-header")
        with VerticalScroll(id="diff-scroll"):
            yield Static("loading…", id="diff")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#diff-scroll").focus()
        self.load()

    @work(group="patch")
    async def load(self) -> None:
        w = self.query_one("#diff", Static)
        try:
            d = await self.app.pw.get_patch(self.patch.id)
        except Exception as e:  # noqa: BLE001
            w.update(f"[red]cannot load patch: {escape(str(e))}[/red]")
            return
        text = (d.get("content") or "").rstrip() + "\n---\n" + (d.get("diff") or "")
        lines = text.split("\n")
        if len(lines) > MAX_LINES:
            text = "\n".join(lines[:MAX_LINES]) + f"\n… {len(lines) - MAX_LINES} more lines"
        self.text = text
        w.update(Syntax(text, "diff", theme="ansi_dark", word_wrap=False))

    def action_cr(self) -> None:
        self.app.do_changes_requested(self.series, patch_id=self.patch.id)
