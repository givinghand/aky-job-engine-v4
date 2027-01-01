from __future__ import annotations

import email
import email.policy
import html
import imaplib
import os
import re
import smtplib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr
from typing import Any, Protocol

from ..net import to_text
from ..settings import Settings
from ..state.idempotency import DefiniteFailure

IMAP_HOST, SMTP_HOST = "imap.gmail.com", "smtp.gmail.com"
MAX_ATTACHMENTS = 20_000_000
MAX_SUBMISSION = 12_000_000  # a mail with a 5 MB file, encoded, and its text
KEY_HEADER = "X-Engine-Key"


class AuthRevoked(DefiniteFailure):
    """Google refuses the app password. Nothing was sent."""


@dataclass
class Incoming:
    message_id: str
    thread_id: str
    sender: str
    subject: str
    text: str
    auto: bool = False
    links: list[tuple[str, str]] = field(default_factory=list)  # (address, visible text)


@dataclass
class Submission:
    message_id: str
    subject: str
    text: str
    files: list[tuple[str, bytes]]
    too_large: bool = False


File = tuple[str, bytes, str]  # name, content, media type


class Mail(Protocol):
    def send(
        self, to: str, subject: str, body: str, key: str, thread_id: str | None = None, files: tuple[File, ...] = ()
    ) -> str: ...
    def find_sent(self, key: str, subject: str) -> str | None: ...
    def incoming(self, days: int = 3) -> list[Incoming]: ...
    def thread_of(self, message_id: str) -> str: ...


class FakeMail:
    """DRY_RUN transport. It has no network code at all."""

    def __init__(self) -> None:
        self.sent: dict[str, str] = {}
        self.replies: list[Incoming] = []

    def send(
        self, to: str, subject: str, body: str, key: str, thread_id: str | None = None, files: tuple[File, ...] = ()
    ) -> str:
        if not to.endswith(".invalid"):
            raise DefiniteFailure("DRY_RUN_REAL_ADDRESS")
        self.sent[key] = to
        return f"SIM-{key}"

    def find_sent(self, key: str, subject: str) -> str | None:
        return f"SIM-{key}" if key in self.sent else None

    def incoming(self, days: int = 3) -> list[Incoming]:
        return self.replies

    def thread_of(self, message_id: str) -> str:
        return f"thread-{message_id}"


class Gmail:
    """Gmail over IMAP and SMTP with an app password. It does not expire until the account password changes.

    Reading opens every folder read-only and leaves messages unread."""

    def __init__(  # nosec B107
        self,
        address: str = "",
        password: str = "",
        imap: Callable[..., Any] = imaplib.IMAP4_SSL,
        smtp: Callable[..., Any] = smtplib.SMTP_SSL,
    ) -> None:
        env = os.environ.get
        self.address = address or env("CANDIDATE_EMAIL", "").strip()
        self.password = re.sub(r"\s", "", password or env("GMAIL_APP_PASSWORD", ""))  # Google shows it in four groups
        self._imap_type, self._smtp_type = imap, smtp
        self._imap: Any = None
        self._folders: dict[str, str] = {}

    def _open(self) -> Any:
        if self._imap:
            return self._imap
        if not (self.address and self.password):
            raise AuthRevoked("GMAIL_NOT_CONFIGURED")
        try:
            box = self._imap_type(IMAP_HOST, 993, timeout=60)
        except OSError:
            raise DefiniteFailure("GMAIL_NETWORK") from None
        try:
            box.login(self.address, self.password)
        except imaplib.IMAP4.error:
            raise AuthRevoked("GMAIL_PASSWORD_REFUSED") from None
        for row in box.list()[1]:  # folder names follow the account's language, their flags do not
            line = row.decode("ascii", "replace") if isinstance(row, bytes) else ""
            if m := re.match(r'\((.*?)\) "." (".*"|\S+)$', line):
                for flag in ("\\All", "\\Sent"):
                    if flag in m[1].split():
                        self._folders[flag] = m[2]
        self._imap = box
        return box

    def check(self) -> None:
        self._open()

    def _search(self, folder: str, *criteria: str) -> list[bytes]:
        box = self._open()
        name = "INBOX" if folder == "INBOX" else self._folders.get(folder)
        if not name:
            raise DefiniteFailure("GMAIL_FOLDER_HIDDEN")  # "Show in IMAP" is off for All Mail or Sent
        if box.select(name, readonly=True)[0] != "OK":
            raise DefiniteFailure("GMAIL_FOLDER_REFUSED")
        state, data = box.uid("SEARCH", None, *criteria)
        if state != "OK":
            raise DefiniteFailure("GMAIL_SEARCH_REFUSED")
        return data[0].split() if data and data[0] else []

    def _fetch(self, uid: bytes, what: str) -> tuple[str, bytes]:
        state, data = self._open().uid("FETCH", uid, what)
        part = next((x for x in data or [] if isinstance(x, tuple)), None)
        if state != "OK":
            raise DefiniteFailure("GMAIL_FETCH_REFUSED")
        if part:  # attributes stand before the literal and sometimes after it
            around = [part[0], *(x for x in data if isinstance(x, bytes))]
            return b" ".join(around).decode("ascii", "replace"), part[1]
        return b" ".join(x for x in data or [] if isinstance(x, bytes)).decode("ascii", "replace"), b""

    def send(
        self, to: str, subject: str, body: str, key: str, thread_id: str | None = None, files: tuple[File, ...] = ()
    ) -> str:
        if "\n" in to or "\n" in subject or parseaddr(to)[1] != to:
            raise DefiniteFailure("BAD_HEADER")
        if not (self.address and self.password):
            raise AuthRevoked("GMAIL_NOT_CONFIGURED")
        if sum(len(f[1]) for f in files) > MAX_ATTACHMENTS:
            raise DefiniteFailure("ATTACHMENTS_TOO_LARGE")
        m = EmailMessage()
        m["From"], m["To"], m["Subject"], m[KEY_HEADER] = self.address, to, subject, key
        m["Message-ID"] = message_id = make_msgid(domain="mail.gmail.com")
        if thread_id and (ref := self._first_of(thread_id)):
            m["In-Reply-To"] = m["References"] = ref
        m.set_content(body)
        for name, raw, mime in files:
            main, _, sub = mime.partition("/")
            m.add_attachment(raw, maintype=main, subtype=sub, filename=name)
        try:
            server = self._smtp_type(SMTP_HOST, 465, timeout=60)
        except (OSError, smtplib.SMTPException):
            raise DefiniteFailure("GMAIL_NETWORK") from None
        try:
            try:
                server.login(self.address, self.password)
            except smtplib.SMTPAuthenticationError:
                raise AuthRevoked("GMAIL_PASSWORD_REFUSED") from None
            except (OSError, smtplib.SMTPException):
                raise DefiniteFailure("GMAIL_LOGIN_FAILED") from None
            try:
                server.send_message(m)
            except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
                raise DefiniteFailure("GMAIL_REFUSED_MESSAGE") from None
            except (OSError, smtplib.SMTPException):
                raise RuntimeError("GMAIL_NO_ANSWER") from None  # outcome unknown
        finally:
            try:
                server.quit()
            except (OSError, smtplib.SMTPException):
                pass  # the message was already accepted or refused above
        return message_id

    def _first_of(self, thread_id: str) -> str | None:
        if not thread_id.isdigit():
            return None
        found = self._search("\\All", "X-GM-THRID", thread_id)
        if not found:
            return None
        raw = self._fetch(found[0], "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")[1]
        return str(email.message_from_bytes(raw, policy=email.policy.default)["Message-ID"] or "") or None

    def find_sent(self, key: str, subject: str) -> str | None:
        since = (datetime.now() - timedelta(days=8)).strftime("%d-%b-%Y")
        for uid in reversed(self._search("\\Sent", "SINCE", since)[-200:]):
            raw = self._fetch(uid, f"(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID {KEY_HEADER})])")[1]
            m = email.message_from_bytes(raw, policy=email.policy.default)
            if m[KEY_HEADER] == key:
                return str(m["Message-ID"])
        return None

    def thread_of(self, message_id: str) -> str:
        found = self._search("\\All", "HEADER", "Message-ID", _quoted(message_id))
        if not found:
            raise DefiniteFailure("GMAIL_MESSAGE_NOT_FOUND")
        return _attr(self._fetch(found[0], "(X-GM-THRID)")[0], "X-GM-THRID")

    def alerts(self, senders: tuple[str, ...], days: int = 3) -> list[Incoming]:
        """Only messages of the named job-alert senders, also when a filter keeps them out of the inbox."""
        return self._read("\\All", f"from:({' OR '.join(senders)}) newer_than:{days}d")

    def incoming(self, days: int = 3) -> list[Incoming]:
        return self._read("INBOX", f"newer_than:{days}d")

    def own(self, tag: str, days: int = 3, skip: Callable[[str], bool] = lambda _: False) -> list[Submission]:
        """Mail the account itself sent, with this tag in its subject. Only the Sent folder is searched: a message
        that merely claims the owner's address never lands there. Nothing is changed or marked."""
        out = []
        for uid in self._search("\\Sent", "X-GM-RAW", _quoted(f"subject:{tag} newer_than:{days}d"))[-20:]:
            info = self._fetch(uid, "(X-GM-MSGID RFC822.SIZE)")[0]
            message_id = _attr(info, "X-GM-MSGID")
            if skip(message_id):
                continue
            if int(_attr(info, "RFC822.SIZE")) > MAX_SUBMISSION:
                out.append(Submission(message_id, "", "", [], too_large=True))
                continue
            m = email.message_from_bytes(self._fetch(uid, "(BODY.PEEK[])")[1], policy=email.policy.default)
            if parseaddr(str(m["From"] or ""))[1].lower() != self.address.lower():
                continue
            files = [
                (str(p.get_filename()), bytes(p.get_payload(decode=True) or b"")) for p in m.walk() if p.get_filename()
            ]
            out.append(Submission(message_id, str(m["Subject"] or ""), _body(m), files))
        return out

    def newest_with_attachment(self) -> int:
        """Proof that own mail and its attached files can be read: how many files the newest such mail has, 0 if none."""
        found = self._search("\\Sent", "X-GM-RAW", _quoted("has:attachment newer_than:60d"))
        if not found:
            return 0
        m = email.message_from_bytes(self._fetch(found[-1], "(BODY.PEEK[])")[1], policy=email.policy.default)
        return sum(bool(p.get_filename() and p.get_payload(decode=True)) for p in m.walk())

    def _read(self, folder: str, query: str) -> list[Incoming]:
        out = []
        for uid in self._search(folder, "X-GM-RAW", _quoted(query))[-500:]:
            info, raw = self._fetch(uid, "(X-GM-MSGID X-GM-THRID BODY.PEEK[])")
            m = email.message_from_bytes(raw, policy=email.policy.default)
            out.append(
                Incoming(
                    _attr(info, "X-GM-MSGID"),
                    _attr(info, "X-GM-THRID"),
                    parseaddr(str(m["From"] or ""))[1].lower(),
                    str(m["Subject"] or ""),
                    _body(m),
                    str(m["Auto-Submitted"] or "no").lower() != "no",
                    _links(m),
                )
            )
        return out


def _quoted(text: str) -> str:
    return '"' + re.sub(r'["\\\r\n]', "", text) + '"'


def _attr(info: str, name: str) -> str:
    m = re.search(rf"{name} (\d+)", info)
    if not m:
        raise DefiniteFailure("GMAIL_UNEXPECTED_ANSWER")
    return m[1]


def _parts(m: Any, kind: str) -> list[str]:
    """Decoded text parts of one type, attachments left out."""
    out = []
    for p in m.walk():
        if p.get_content_type() == kind and p.get_content_disposition() != "attachment":
            raw = p.get_payload(decode=True) or b""
            try:
                out.append(raw.decode(p.get_content_charset() or "utf-8", "replace"))
            except LookupError:  # a charset nobody knows
                out.append(raw.decode("utf-8", "replace"))
    return out


def _body(m: Any) -> str:
    plain = "\n".join(_parts(m, "text/plain")).strip()
    return plain or "\n".join(to_text(x) for x in _parts(m, "text/html"))


def _links(m: Any) -> list[tuple[str, str]]:
    """Every link of the HTML part with the text a reader sees on it, then the bare ones of the plain part."""
    out: list[tuple[str, str]] = []
    for text in _parts(m, "text/html"):
        for url, label in re.findall(r"(?is)<a\b[^>]*?href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", text):
            out.append((html.unescape(url), to_text(label)))
    for text in _parts(m, "text/plain"):
        out += [(u, "") for u in re.findall(r"https://[^\s\"'<>)\]]+", text)]
    return out


def configured() -> bool:
    return bool(os.environ.get("GMAIL_APP_PASSWORD", "").strip() and os.environ.get("CANDIDATE_EMAIL", "").strip())


def mailer(s: Settings) -> Mail:
    return FakeMail() if s.dry_run else Gmail()
