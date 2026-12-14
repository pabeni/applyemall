"""Modal dialogs."""

from __future__ import annotations

from rich.markup import escape
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from ..mail import Draft


class ConfirmModal(ModalScreen[bool]):
    BINDINGS = [Binding("y", "answer(True)", "Yes"), Binding("n", "answer(False)", "No"),
                Binding("escape", "answer(False)", "Cancel")]

    def __init__(self, message: str, title: str = "Confirm"):
        super().__init__()
        self.message, self.title_text = message, title

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog") as v:
            v.border_title = self.title_text
            with VerticalScroll(classes="scroll"):
                yield Static(escape(self.message))
            with Horizontal(classes="buttons"):
                yield Button("Yes [y]", id="yes", variant="primary")
                yield Button("No [n]", id="no")

    def action_answer(self, value: bool) -> None:
        self.dismiss(value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")


class MessageModal(ModalScreen[None]):
    BINDINGS = [Binding("escape,q,enter", "close", "Close")]

    def __init__(self, title: str, text: str):
        super().__init__()
        self.title_text, self.text = title, text

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog") as v:
            v.border_title = self.title_text
            with VerticalScroll(classes="scroll", id="message-scroll"):
                yield Static(escape(self.text), id="message-text")
            with Horizontal(classes="buttons"):
                yield Button("Close", id="close")

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)


class MailPreviewModal(ModalScreen[str]):
    BINDINGS = [Binding("s", "choose('send')", "Send"), Binding("e", "choose('edit')", "Edit"),
                Binding("escape", "choose('cancel')", "Cancel")]

    def __init__(self, draft: Draft, dry_run: bool, then: str):
        super().__init__()
        self.draft, self.dry_run, self.then = draft, dry_run, then

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog") as v:
            v.border_title = "Send this reply?" + ("  [DRY-RUN: nothing is sent]" if self.dry_run else "")
            yield Static(escape(self.draft.headers_text()))
            with VerticalScroll(classes="scroll"):
                yield Static(escape(self.draft.body))
            yield Static(escape(self.then))
            with Horizontal(classes="buttons"):
                yield Button("Send [s]", id="send", variant="error" if not self.dry_run else "primary")
                yield Button("Edit again [e]", id="edit")
                yield Button("Cancel [esc]", id="cancel")

    def action_choose(self, value: str) -> None:
        self.dismiss(value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id)


class ApplyModal(ModalScreen[str | None]):
    BINDINGS = [Binding("y", "choose('this')", "Apply this"), Binding("u", "choose('upto')", "Up to here"),
                Binding("escape,n", "choose(None)", "Cancel")]

    def __init__(self, text: str, can_upto: bool, dry_run: bool):
        super().__init__()
        self.text, self.can_upto, self.dry_run = text, can_upto, dry_run

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog") as v:
            v.border_title = "Apply and push" + ("  [DRY-RUN: nothing is pushed]" if self.dry_run else "")
            with VerticalScroll(classes="scroll"):
                yield Static(escape(self.text))
            with Horizontal(classes="buttons"):
                yield Button("Apply only this [y]", id="this", variant="primary")
                yield Button("Apply all ready up to here [u]", id="upto", disabled=not self.can_upto)
                yield Button("Cancel [n]", id="cancel")

    def action_choose(self, value: str | None) -> None:
        if value == "upto" and not self.can_upto:
            return
        self.dismiss(value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None if event.button.id == "cancel" else event.button.id)
