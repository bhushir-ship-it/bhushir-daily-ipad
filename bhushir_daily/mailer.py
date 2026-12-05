"""Send the EPUB to the Kindle's Send-to-Kindle address."""

from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

from .config import EmailConfig

log = logging.getLogger(__name__)

# Amazon's documented attachment limit for Send to Kindle by email.
MAX_BYTES = 50 * 1024 * 1024


def send_to_kindle(epub_path: Path, subject: str, cfg: EmailConfig) -> None:
    size = epub_path.stat().st_size
    if size > MAX_BYTES:
        raise RuntimeError(f"{epub_path.name} is {size / 1e6:.1f} MB, over Kindle's 50 MB limit; "
                           "set images: false or lower max_articles")

    recipients = kindle_addresses(cfg.kindle_address)
    data = epub_path.read_bytes()
    ctx = ssl.create_default_context()
    if cfg.smtp_port == 465:
        server = smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, context=ctx, timeout=60)
    else:
        server = smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=60)
        server.starttls(context=ctx)
    failed = []
    with server as s:
        s.login(cfg.sender, cfg.password)
        # One email per Kindle, so a bad address can't stop the others.
        for to in recipients:
            msg = EmailMessage()
            msg["From"] = cfg.sender
            msg["To"] = to
            msg["Subject"] = subject
            msg.set_content(f"{subject}\n\nDelivered by bhushir-daily.")
            msg.add_attachment(data, maintype="application", subtype="epub+zip",
                               filename=epub_path.name)
            try:
                s.send_message(msg)
                log.info("sent %s to %s", epub_path.name, to)
            except smtplib.SMTPException as e:
                log.error("sending to %s failed: %s", to, e)
                failed.append(to)
    if failed and len(failed) == len(recipients):
        raise RuntimeError(f"could not send to any Kindle: {', '.join(failed)}")


def kindle_addresses(value: str) -> list[str]:
    """KINDLE_EMAIL may hold several addresses separated by commas or spaces."""
    parts = [p.strip() for p in value.replace(";", ",").replace(" ", ",").split(",")]
    return [p for p in parts if p]
