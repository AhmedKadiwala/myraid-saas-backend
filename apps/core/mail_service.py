"""Reusable transactional email service over central Django SMTP."""

import logging
import time
from typing import Any

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.db import IntegrityError
from django.template.loader import render_to_string
from django.utils import timezone

from .branding import get_brand_context
from .models import EmailDeliveryLog

logger = logging.getLogger(__name__)


def normalize_email_preserve_plus(raw_email: str) -> str:
    """
    Normalize email whitespace and casing while preserving local-part +tags intact.
    For example, 'kadiwalaahmed7864+owner@Gmail.com' -> 'kadiwalaahmed7864+owner@gmail.com'.
    """
    cleaned = str(raw_email or "").strip()
    if "@" not in cleaned:
        return cleaned.lower()
    local, domain = cleaned.rsplit("@", 1)
    return f"{local.lower()}@{domain.lower()}"


def send_transactional_email(
    *,
    category: str,
    recipient_email: str,
    subject: str,
    template_prefix: str,
    context: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
    actor=None,
    tenant=None,
    reply_to: list[str] | None = None,
    max_retries: int = 2,
) -> tuple[bool, int | None, str]:
    """
    Send a multi-part (HTML + text) email through the central Django SMTP configuration.

    Features:
    - Idempotency key deduplication (never re-sends an already-sent idempotent email)
    - Centralized branding context injection
    - Configurable retries on transient SMTP failures
    - Explicit EmailDeliveryLog audit trail (never silently claims delivery on error)
    """
    recipient = normalize_email_preserve_plus(recipient_email)
    if idempotency_key:
        existing = EmailDeliveryLog.objects.filter(
            idempotency_key=idempotency_key,
            status=EmailDeliveryLog.Status.SENT,
        ).first()
        if existing:
            return True, existing.id, ""

    ctx = {
        "brand": get_brand_context(),
        "subject": subject,
        "recipient_email": recipient,
        **(context or {}),
    }
    text_body = render_to_string(f"emails/{template_prefix}.txt", ctx)
    html_body = render_to_string(f"emails/{template_prefix}.html", ctx)

    log_entry = None
    if idempotency_key:
        try:
            log_entry, _ = EmailDeliveryLog.objects.get_or_create(
                idempotency_key=idempotency_key,
                defaults={
                    "category": category,
                    "recipient_email": recipient,
                    "subject": subject[:255],
                    "status": EmailDeliveryLog.Status.QUEUED,
                    "actor": actor,
                    "tenant": tenant,
                },
            )
        except IntegrityError:
            log_entry = EmailDeliveryLog.objects.filter(idempotency_key=idempotency_key).first()
    if log_entry is None:
        log_entry = EmailDeliveryLog.objects.create(
            category=category,
            recipient_email=recipient,
            subject=subject[:255],
            status=EmailDeliveryLog.Status.QUEUED,
            actor=actor,
            tenant=tenant,
        )

    from_email = getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@myraid.local")
    last_error = ""
    attempts = 0
    for attempt in range(1, max(1, max_retries) + 1):
        attempts = attempt
        try:
            msg = EmailMultiAlternatives(
                subject=subject,
                body=text_body,
                from_email=from_email,
                to=[recipient],
                reply_to=reply_to or [ctx["brand"]["support_email"]],
            )
            msg.attach_alternative(html_body, "text/html")
            msg.send(fail_silently=False)
            log_entry.status = EmailDeliveryLog.Status.SENT
            log_entry.attempts = attempts
            log_entry.sent_at = timezone.now()
            log_entry.error_message = ""
            log_entry.save(update_fields=["status", "attempts", "sent_at", "error_message", "updated_at"])
            return True, log_entry.id, ""
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {str(exc)[:400]}"
            logger.warning(
                "SMTP delivery attempt %d/%d failed for category=%s recipient=%s: %s",
                attempt,
                max_retries,
                category,
                recipient,
                last_error,
            )
            if attempt < max_retries:
                time.sleep(0.2 * attempt)

    log_entry.status = EmailDeliveryLog.Status.FAILED
    log_entry.attempts = attempts
    log_entry.error_message = last_error
    log_entry.save(update_fields=["status", "attempts", "error_message", "updated_at"])
    return False, log_entry.id, "Email delivery failed. Check SMTP diagnostics for details."


def test_smtp_connection(*, send_test_to: str | None = None, actor=None) -> dict[str, Any]:
    """
    Verify Django SMTP connectivity (without exposing secrets).
    Optionally dispatches a real test email if send_test_to is supplied.
    """
    backend = getattr(settings, "EMAIL_BACKEND", "")
    host = getattr(settings, "EMAIL_HOST", "")
    port = getattr(settings, "EMAIL_PORT", 0)
    use_tls = bool(getattr(settings, "EMAIL_USE_TLS", False))
    use_ssl = bool(getattr(settings, "EMAIL_USE_SSL", False))
    has_user = bool(getattr(settings, "EMAIL_HOST_USER", ""))
    has_password = bool(getattr(settings, "EMAIL_HOST_PASSWORD", ""))

    info: dict[str, Any] = {
        "backend": backend,
        "host": host,
        "port": port,
        "use_tls": use_tls,
        "use_ssl": use_ssl,
        "credentials_configured": has_user and has_password,
        "connected": False,
        "test_email_sent": False,
        "message": "",
    }
    try:
        conn = get_connection(fail_silently=False)
        conn.open()
        conn.close()
        info["connected"] = True
        info["message"] = "SMTP connection succeeded."
    except Exception as exc:
        info["message"] = f"SMTP connection failed: {type(exc).__name__}: {str(exc)[:240]}"
        return info

    if send_test_to:
        ok, log_id, err = send_transactional_email(
            category=EmailDeliveryLog.Category.SMTP_TEST,
            recipient_email=send_test_to,
            subject=f"[{get_brand_context()['brand_name']}] SMTP Diagnostics Test",
            template_prefix="notification",
            context={
                "heading": "SMTP Diagnostics Test Passed",
                "message": "Your central Gmail/SMTP transactional email configuration delivered this test message.",
            },
            actor=actor,
            max_retries=1,
        )
        info["test_email_sent"] = ok
        info["log_id"] = log_id
        if not ok:
            info["message"] = err
    return info


def send_mail_from_user(actor, recipient_email: str, subject: str, body: str) -> bool:
    """
    Backwards-compatible helper preserved for legacy callers; delegates to central SMTP.
    """
    ok, _, _ = send_transactional_email(
        category=EmailDeliveryLog.Category.NOTIFICATION,
        recipient_email=recipient_email,
        subject=subject,
        template_prefix="notification",
        context={"heading": subject, "message": body},
        actor=actor,
        reply_to=[actor.email] if actor and getattr(actor, "email", None) else None,
    )
    return ok
