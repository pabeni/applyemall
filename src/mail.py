"""Changes Requested replies: build, clean up after editing, send."""

from __future__ import annotations

import asyncio
import re
import shlex
import tempfile
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, getaddresses, make_msgid, formatdate, parseaddr
from pathlib import Path

from . import safety
from .config import MailCfg

ATTRIBUTION_RE = re.compile(r"^On .* wrote:\s*$")
QUOTE_PREFIX = ">"


class MailError(Exception):
    pass


@dataclass
class Draft:
    from_: str
    to: list[str]
    cc: list[str]
    subject: str
    in_reply_to: str
    references: list[str] = field(default_factory=list)
    body: str = ""

    def headers_text(self) -> str:
        h = [f"From: {self.from_}", f"To: {', '.join(self.to)}"]
        h.append(f"Cc: {', '.join(self.cc)}")
        h.append(f"Subject: {self.subject}")
        h.append(f"In-Reply-To: {self.in_reply_to}")
        h.append(f"References: {' '.join(self.references)}")
        return "\n".join(h)

    def as_text(self) -> str:
        return self.headers_text() + "\n\n" + self.body

    @classmethod
    def parse(cls, text: str) -> "Draft":
        head, sep, body = text.partition("\n\n")
        if not sep:
            raise MailError("draft has no blank line between headers and body")
        headers: dict[str, str] = {}
        last = None
        for line in head.splitlines():
            if line[:1] in (" ", "\t") and last:
                headers[last] += " " + line.strip()
                continue
            name, colon, value = line.partition(":")
            if not colon:
                raise MailError(f"bad header line: {line!r}")
            last = name.strip().lower()
            headers[last] = value.strip()

        def addrs(v: str) -> list[str]:
            return [formataddr(a) for a in getaddresses([v]) if a[1]]

        return cls(
            from_=headers.get("from", ""),
            to=addrs(headers.get("to", "")),
            cc=addrs(headers.get("cc", "")),
            subject=headers.get("subject", ""),
            in_reply_to=headers.get("in-reply-to", ""),
            references=headers.get("references", "").split(),
            body=body,
        )


def _addr_key(a: str) -> str:
    return parseaddr(a)[1].lower()


def message_body(msg: EmailMessage) -> str:
    part = msg.get_body(preferencelist=("plain",)) if msg.is_multipart() else msg
    if part is None:
        return ""
    try:
        text = part.get_content()
    except (LookupError, KeyError):
        payload = part.get_payload(decode=True) or b""
        text = payload.decode("utf-8", "replace")
    return text.replace("\r\n", "\n")


def strip_signature(text: str) -> str:
    idx = text.rfind("\n-- \n")
    if idx >= 0:
        return text[: idx + 1]
    return text


def quote(text: str) -> str:
    out = []
    for line in text.rstrip("\n").split("\n"):
        out.append(QUOTE_PREFIX + (" " + line if line else ""))
    return "\n".join(out)


def build_reply(orig: EmailMessage, me: str, cc_always: list[str] | None = None,
                pw_bot: bool = True, preface: str = "") -> Draft:
    """Reply-all draft quoting the whole original message body."""
    orig_from = str(orig.get("From", "")).strip()
    to = [formataddr(a) for a in getaddresses([orig_from]) if a[1]]
    seen = {_addr_key(me)} | {_addr_key(a) for a in to}
    cc: list[str] = []
    raw_cc = [str(v) for v in (orig.get_all("To") or []) + (orig.get_all("Cc") or [])]
    for name, addr in getaddresses(raw_cc) + getaddresses(list(cc_always or [])):
        if not addr or addr.lower() in seen:
            continue
        seen.add(addr.lower())
        cc.append(formataddr((name, addr)))

    subject = " ".join(str(orig.get("Subject", "")).split())
    if not subject.lower().startswith("re:"):
        subject = "Re: " + subject
    msgid = str(orig.get("Message-ID", "")).strip()
    if msgid and not msgid.startswith("<"):
        msgid = f"<{msgid}>"
    refs = str(orig.get("References", "")).split()
    if msgid and msgid not in refs:
        refs.append(msgid)

    name = parseaddr(orig_from)[0] or parseaddr(orig_from)[1]
    date = str(orig.get("Date", "")).strip()
    body_parts = []
    if preface:
        body_parts.append(preface.rstrip("\n") + "\n")
    body_parts.append(f"On {date}, {name} wrote:" if date else f"{name} wrote:")
    body_parts.append(quote(strip_signature(message_body(orig))))
    body = "\n".join(body_parts) + "\n\n"
    if pw_bot:
        body += "pw-bot: cr\n"
    return Draft(from_=me, to=to, cc=cc, subject=subject, in_reply_to=msgid,
                 references=refs, body=body)


def _is_quote(line: str) -> bool:
    return line.startswith(QUOTE_PREFIX)


def _is_pwbot(line: str) -> bool:
    return line.strip().lower().startswith("pw-bot:")


def _is_meta(line: str) -> bool:
    return (not line.strip()) or _is_quote(line) or _is_pwbot(line) \
        or bool(ATTRIBUTION_RE.match(line))


def snip_quotes(lines: list[str], context: int = 8) -> list[str]:
    """Shorten long quoted runs that precede a comment to their last lines."""
    out: list[str] = []
    i = 0
    while i < len(lines):
        if not _is_quote(lines[i]):
            out.append(lines[i])
            i += 1
            continue
        j = i
        while j < len(lines) and _is_quote(lines[j]):
            j += 1
        run = lines[i:j]
        if len(run) > context + 2:
            out.append("> [...]")
            run = run[-context:]
        out.extend(run)
        i = j
    return out


def clean_after_edit(body: str, original_body: str, snip: bool = False) -> str | None:
    """Return the body to send, or None when the user added nothing."""
    if body.strip() == original_body.strip():
        return None
    lines = body.rstrip("\n").split("\n")
    user = [i for i, line in enumerate(lines) if not _is_meta(line)]
    if not user:
        return None
    last = user[-1]
    tail_pwbot = [line for line in lines[last + 1:] if _is_pwbot(line)]
    kept = lines[: last + 1]
    if snip:
        kept = snip_quotes(kept)
    text = "\n".join(kept).rstrip() + "\n"
    if tail_pwbot:
        text += "\n" + "\n".join(tail_pwbot) + "\n"
    return text


def to_email(draft: Draft) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = draft.from_
    msg["To"] = ", ".join(draft.to)
    if draft.cc:
        msg["Cc"] = ", ".join(draft.cc)
    msg["Subject"] = draft.subject
    if draft.in_reply_to:
        msg["In-Reply-To"] = draft.in_reply_to
    if draft.references:
        msg["References"] = " ".join(draft.references)
    domain = parseaddr(draft.from_)[1].partition("@")[2] or None
    msg["Message-ID"] = make_msgid(domain=domain)
    msg["Date"] = formatdate(localtime=True)
    cte = "7bit" if draft.body.isascii() else "8bit"
    msg.set_content(draft.body, cte=cte)
    return msg


async def _run(argv: list[str], data: bytes | None, timeout: float = 180) -> str:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.PIPE if data is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(data), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise MailError(f"{argv[0]} timed out")
    text = out.decode("utf-8", "replace")
    if proc.returncode != 0:
        raise MailError(f"{' '.join(argv[:2])} failed ({proc.returncode}): {text[-800:]}")
    return text


async def send(draft: Draft, cfg: MailCfg, dry_run: bool) -> str:
    """Send the draft. Returns a short report. Raises MailError on failure."""
    if not draft.to:
        raise MailError("no recipients")
    if dry_run:
        return f"dry-run: would send '{draft.subject}' to {', '.join(draft.to + draft.cc)}"
    safety.check_mail()
    msg = to_email(draft)
    if cfg.sendmail_cmd:
        await _run(shlex.split(cfg.sendmail_cmd), bytes(msg))
        return f"sent via {cfg.sendmail_cmd.split()[0]}"
    # git send-email: pass recipients explicitly (sendemail.suppresscc may be
    # "all"), never prompt, and thread under the original message.
    with tempfile.TemporaryDirectory(prefix="applyemall-mail-") as tmp:
        path = Path(tmp) / "reply.eml"
        cte = "7bit" if draft.body.isascii() else "8bit"
        path.write_text(
            "From applyemall Mon Sep 17 00:00:00 2001\n"
            f"From: {draft.from_}\nSubject: {draft.subject}\n"
            "MIME-Version: 1.0\nContent-Type: text/plain; charset=UTF-8\n"
            f"Content-Transfer-Encoding: {cte}\n\n{draft.body}")
        argv = ["git", "send-email", "--confirm=never", "--suppress-cc=all", "--no-thread",
                "--8bit-encoding=UTF-8", "--no-format-patch", "--quiet",
                f"--from={draft.from_}"]
        if draft.in_reply_to:
            argv.append(f"--in-reply-to={draft.in_reply_to}")
        argv += [f"--to={a}" for a in draft.to] + [f"--cc={a}" for a in draft.cc]
        argv.append(str(path))
        out = await _run(argv, None)
    return "sent via git send-email" + (f": {out.strip()[-200:]}" if out.strip() else "")
