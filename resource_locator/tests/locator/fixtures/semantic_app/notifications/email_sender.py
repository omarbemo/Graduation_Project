"""Send transactional emails over SMTP."""
import smtplib
from email.message import EmailMessage


def send_email(host: str, to: str, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["To"], msg["Subject"], msg["From"] = to, subject, "noreply@example.com"
    msg.set_content(body)
    with smtplib.SMTP(host) as smtp:
        smtp.send_message(msg)
