"""Outbound SMTP and inbound IMAP for every mailbox type (password or XOAUTH2)."""

import asyncio
import base64
import imaplib
import random
import re
import ssl
import time
import uuid
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, formatdate, getaddresses

import aiosmtplib

from app.core.crypto import decrypt_json, encrypt_json
from app.models import Mailbox
from app.services import oauth


@dataclass
class Conn:
    host: str
    port: int
    security: str  # ssl | starttls | none
    username: str
    password: str = ""
    xoauth_token: str = ""


async def _fresh_token(mb: Mailbox) -> str:
    """Return a valid OAuth access token, refreshing (and persisting on the object) when expired."""
    secrets = decrypt_json(mb.secrets_enc)
    if secrets.get("access_token") and int(secrets.get("expires_at", 0)) > time.time():
        return secrets["access_token"]
    if not secrets.get("refresh_token"):
        raise RuntimeError("OAuth refresh token missing — reconnect this mailbox")
    new = await oauth.refresh(mb.provider, secrets["refresh_token"])
    secrets.update(new)
    mb.secrets_enc = encrypt_json(secrets)  # caller commits
    return new["access_token"]


async def smtp_conn(mb: Mailbox) -> Conn:
    secrets = decrypt_json(mb.secrets_enc)
    if mb.provider in ("google", "microsoft"):
        host, port, sec = oauth.PROVIDERS[mb.provider]["smtp"]
        return Conn(host, port, sec, mb.email, xoauth_token=await _fresh_token(mb))
    return Conn(mb.smtp_host or "", mb.smtp_port or 465, mb.smtp_security, mb.smtp_username or mb.email,
                password=secrets.get("smtp_password", ""))


async def imap_conn(mb: Mailbox) -> Conn | None:
    secrets = decrypt_json(mb.secrets_enc)
    if mb.provider in ("google", "microsoft"):
        host, port, sec = oauth.PROVIDERS[mb.provider]["imap"]
        return Conn(host, port, sec, mb.email, xoauth_token=await _fresh_token(mb))
    if not mb.imap_host:
        return None
    return Conn(mb.imap_host, mb.imap_port or 993, mb.imap_security, mb.imap_username or mb.email,
                password=secrets.get("imap_password", ""))


def _xoauth2(user: str, token: str) -> str:
    return base64.b64encode(f"user={user}\x01auth=Bearer {token}\x01\x01".encode()).decode()


async def _smtp_client(c: Conn) -> aiosmtplib.SMTP:
    client = aiosmtplib.SMTP(
        hostname=c.host, port=c.port, timeout=30,
        use_tls=c.security == "ssl", start_tls=c.security == "starttls" or None,
    )
    await client.connect()
    if c.xoauth_token:
        # A raw AUTH skips aiosmtplib's own EHLO, and STARTTLS wipes the earlier one (RFC 3207),
        # so greet again or Microsoft answers "503 5.5.2 Send hello first".
        await client.ehlo()
        resp = await client.execute_command(b"AUTH", b"XOAUTH2", _xoauth2(c.username, c.xoauth_token).encode())
        if resp.code != 235:
            raise aiosmtplib.SMTPAuthenticationError(resp.code, resp.message)
    elif c.password:
        await client.login(c.username, c.password)
    return client


def build_message(
    mb: Mailbox, *, to: str, subject: str, html: str, text: str, message_id: str,
    in_reply_to: str | None = None, references: str | None = None, unsubscribe_url: str | None = None,
    cc: list[str] | None = None,
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((mb.from_name or "", mb.email))
    msg["To"] = to
    if cc:
        msg["Cc"] = ", ".join(cc)  # aiosmtplib delivers to every To + Cc address
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = message_id
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = references or in_reply_to
    if unsubscribe_url:
        msg["List-Unsubscribe"] = f"<{unsubscribe_url}>"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg.set_content(text or " ")
    msg.add_alternative(f"<!doctype html><html><body>{html}</body></html>", subtype="html")
    return msg


def new_message_id(mb: Mailbox) -> str:
    domain = mb.email.rsplit("@", 1)[-1]
    return f"<{uuid.uuid4().hex}@{domain}>"


async def send(mb: Mailbox, msg: EmailMessage) -> None:
    client = await _smtp_client(await smtp_conn(mb))
    try:
        await client.send_message(msg)
    finally:
        try:
            await client.quit()
        except aiosmtplib.SMTPException:
            client.close()


# ── IMAP (sync imaplib run in a thread) ─────────────────────────

def _imap_login(c: Conn) -> imaplib.IMAP4:
    if c.security == "ssl":
        imap = imaplib.IMAP4_SSL(c.host, c.port, ssl_context=ssl.create_default_context(), timeout=30)
    else:
        imap = imaplib.IMAP4(c.host, c.port, timeout=30)
        if c.security == "starttls":
            imap.starttls(ssl.create_default_context())
    if c.xoauth_token:
        raw = f"user={c.username}\x01auth=Bearer {c.xoauth_token}\x01\x01".encode()
        imap.authenticate("XOAUTH2", lambda _: raw)
    else:
        imap.login(c.username, c.password)
    return imap


async def test_connection(mb: Mailbox) -> dict:
    """Try SMTP login and (if configured) IMAP login. Returns {smtp: ok/err, imap: ok/err/None}."""
    out: dict = {"smtp": None, "imap": None}
    try:
        client = await _smtp_client(await smtp_conn(mb))
        await client.quit()
        out["smtp"] = "ok"
    except Exception as e:  # noqa: BLE001 — surface any failure to the user
        out["smtp"] = f"{type(e).__name__}: {e}"[:300]
    try:
        c = await imap_conn(mb)
        if c:
            imap = await asyncio.to_thread(_imap_login, c)
            await asyncio.to_thread(imap.logout)
            out["imap"] = "ok"
    except Exception as e:  # noqa: BLE001
        out["imap"] = f"{type(e).__name__}: {e}"[:300]
    return out


def text_body(m) -> str:
    """The readable text of an email: its text/plain part, else its text/html part converted to text.
    `m` must be parsed with email.policy.default (the legacy Message class has no get_body())."""
    from app.services.renderer import html_to_text

    part = m.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        content = part.get_content()
    except Exception:  # noqa: BLE001 — unknown charset / broken encoding
        raw = part.get_payload(decode=True) or b""
        content = raw.decode(part.get_content_charset() or "utf-8", errors="replace")
    if not isinstance(content, str):
        return ""
    if part.get_content_type() == "text/html":
        content = html_to_text(content)
    return content.replace("\r\n", "\n").replace("\r", "\n")


# Where the quoted earlier email starts in a reply (Gmail/Apple "On … wrote:", Outlook header blocks, "> " lines).
_QUOTE_STARTS = [
    re.compile(r"^[ \t]*On\b[^\n]*(?:\n[^\n]*){0,3}?\bwrote:[ \t]*$", re.M),
    re.compile(r"^[ \t]*-{2,}[ \t]*Original Message[ \t]*-{2,}", re.M | re.I),
    re.compile(r"^[ \t]*_{10,}[ \t]*$", re.M),
    re.compile(r"^[ \t]*From:[^\n]*\n(?:[^\n]*\n){0,3}?[ \t]*(?:Sent|Date):", re.M),
    re.compile(r"^[ \t]*>", re.M),
]


def addresses(*headers: str) -> list[str]:
    """Lower-cased email addresses in From/To/Cc header values, de-duplicated, in order."""
    out: list[str] = []
    for _, a in getaddresses([h for h in headers if h]):
        a = a.strip().lower()
        if "@" in a and a not in out:
            out.append(a)
    return out


def strip_quoted(text: str) -> str:
    """Just what the person wrote: cut the quoted thread below their reply. Falls back to the whole text
    if cutting would leave nothing (e.g. they replied inline inside the quote)."""
    text = (text or "").replace("\r\n", "\n").strip()
    cut = min((m.start() for rx in _QUOTE_STARTS if (m := rx.search(text))), default=len(text))
    return text[:cut].strip() or text


def fetch_reply_bodies(c: Conn, message_ids: list[str]) -> dict[str, str]:
    """Find the replies to our sent emails (by Message-ID) in INBOX and return {message_id: reply text}.
    Used to recover replies that were detected but stored without their text."""
    import email
    import email.policy

    imap = _imap_login(c)
    out: dict[str, str] = {}
    try:
        imap.select("INBOX", readonly=True)
        for mid in message_ids:
            uids: list[bytes] = []
            for header in ("In-Reply-To", "References"):
                typ, data = imap.uid("search", None, "HEADER", header, f'"{mid}"')
                uids = (data[0] or b"").split() if typ == "OK" and data else []
                if uids:
                    break
            for uid in reversed(uids):  # newest first
                typ, msg_data = imap.uid("fetch", uid.decode(), "(BODY.PEEK[])")
                if typ != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                    continue
                m = email.message_from_bytes(msg_data[0][1], policy=email.policy.default)
                if (m.get("Auto-Submitted") or "").lower().startswith("auto-"):
                    continue
                body = text_body(m)
                if body.strip():
                    out[mid] = body
                    break
        return out
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass


def fetch_headers_since(c: Conn, last_uid: int, limit: int = 200) -> tuple[list[dict], int]:
    """Fetch new INBOX messages' key headers (+ the text body) with UID > last_uid."""
    import email
    import email.policy

    imap = _imap_login(c)
    try:
        imap.select("INBOX", readonly=True)
        typ, data = imap.uid("search", None, f"UID {last_uid + 1}:*")
        uids = [int(u) for u in (data[0] or b"").split() if int(u) > last_uid][-limit:]
        found = []
        for uid in uids:
            typ, msg_data = imap.uid("fetch", str(uid), "(BODY.PEEK[])")
            if typ != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                continue
            # policy.default gives EmailMessage (get_body, decoded headers); the legacy default dropped every
            # multipart reply's text (e.g. all Gmail replies).
            m = email.message_from_bytes(msg_data[0][1], policy=email.policy.default)
            try:
                body = text_body(m)
            except Exception:  # noqa: BLE001 — never lose the reply over a malformed body
                body = ""
            found.append({
                "uid": uid,
                "from": str(m.get("From", "")),
                "to": str(m.get("To") or ""),
                "cc": str(m.get("Cc") or ""),
                "subject": str(m.get("Subject", "")),
                "in_reply_to": str(m.get("In-Reply-To") or "").strip(),
                "references": str(m.get("References") or "").split(),
                "auto_submitted": str(m.get("Auto-Submitted") or "").lower(),
                "content_type": m.get_content_type(),
                "body": body[:20000],
            })
        return found, max(uids) if uids else last_uid
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass


# ── Warmup: find warmup emails in the recipient's mailbox, rescue them from spam ──

# Spam folder names to try when the server doesn't flag one with the RFC 6154 \Junk attribute.
_JUNK_NAMES = {"[gmail]/spam", "[google mail]/spam", "junk", "junk email", "junk e-mail", "spam", "bulk mail",
               "inbox.junk", "inbox.spam", "inbox/junk", "inbox/spam", "junk mail"}
_LIST_RE = re.compile(r'^\((?P<flags>[^)]*)\)\s+(?:"(?:[^"\\]|\\.)*"|NIL)\s+(?P<name>.*)$', re.I)


def _imap_quote(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _unquote(name: str) -> str:
    name = name.strip()
    if len(name) >= 2 and name[0] == name[-1] == '"':
        name = re.sub(r"\\(.)", r"\1", name[1:-1])
    return name


def _junk_folder(imap: imaplib.IMAP4) -> str | None:
    """The mailbox's spam folder: the one flagged \\Junk, else a well-known spam folder name."""
    typ, data = imap.list()
    if typ != "OK":
        return None
    by_name: list[str] = []
    for item in data or []:
        if isinstance(item, tuple):  # name sent as a literal: (b'(\\Flags) "/" {11}', b'Junk Folder')
            line = item[0].decode(errors="replace").rsplit("{", 1)[0] + '"' + item[1].decode(errors="replace") + '"'
        elif isinstance(item, bytes):
            line = item.decode(errors="replace")
        else:
            continue
        m = _LIST_RE.match(line)
        if not m:
            continue
        name = _unquote(m["name"])
        if "\\junk" in m["flags"].lower():
            return name
        by_name.append(name)
    return next((n for n in by_name if n.lower() in _JUNK_NAMES), None)


def _find_uid(imap: imaplib.IMAP4, message_id: str) -> str | None:
    typ, data = imap.uid("search", None, "HEADER", "Message-ID", f'"{message_id}"')
    uids = (data[0] or b"").split() if typ == "OK" and data else []
    return uids[-1].decode() if uids else None


def warmup_check(c: Conn, message_ids: list[str], star_ratio: float = 0.3) -> dict[str, str]:
    """Look for each warmup email (by Message-ID) in the mailbox. Found in INBOX → "inbox". Found in the spam
    folder → moved to INBOX (the "not spam" signal providers learn from) → "spam". Not found → not in the result.
    Every found email is marked read, and some are starred / marked important, like a person engaging with it."""
    imap = _imap_login(c)
    out: dict[str, str] = {}
    try:
        caps = {str(x).upper() for x in imap.capabilities}
        gmail = "X-GM-EXT-1" in caps

        def engage(uid: str) -> None:
            imap.uid("STORE", uid, "+FLAGS", r"(\Seen)")
            if random.random() < star_ratio:
                imap.uid("STORE", uid, "+FLAGS", r"(\Flagged)")
                if gmail:
                    imap.uid("STORE", uid, "+X-GM-LABELS", r"(\Important)")

        typ, _ = imap.select("INBOX")
        if typ != "OK":
            raise RuntimeError("Could not open INBOX")
        for mid in message_ids:
            uid = _find_uid(imap, mid)
            if uid:
                engage(uid)
                out[mid] = "inbox"

        left = [m for m in message_ids if m not in out]
        junk = _junk_folder(imap) if left else None
        if junk:
            typ, _ = imap.select(_imap_quote(junk))
            if typ == "OK":
                expunge = False
                for mid in left:
                    uid = _find_uid(imap, mid)
                    if not uid:
                        continue
                    imap.uid("STORE", uid, "+FLAGS", r"(\Seen)")
                    if "MOVE" in caps:
                        typ, _ = imap.uid("MOVE", uid, "INBOX")
                    else:
                        typ, _ = imap.uid("COPY", uid, "INBOX")
                        if typ == "OK":
                            imap.uid("STORE", uid, "+FLAGS", r"(\Deleted)")
                            expunge = True
                    out[mid] = "spam"  # it landed in spam; we moved it out (or tried to)
                if expunge:
                    imap.expunge()
        return out
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass
