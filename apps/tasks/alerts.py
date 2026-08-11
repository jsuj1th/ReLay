"""Tell the admin contacts when a task goes wrong — the employee can't do it, or
it blew past its deadline.

Mirrors apps/messaging/leave_alerts.py, but is called directly from the
completion view and the hourly command rather than from a signal: a task's
status changes in exactly two known places.
"""
import logging

from django.conf import settings
from django.core.mail import send_mail

from apps.messaging.sms import send_sms

logger = logging.getLogger(__name__)

HEADLINES = {
    "blocked": "Task blocked",
    "pending": "Task overdue",
}


def send_task_admin_alert(task, event):
    """Notify every active admin contact. Returns (emails_sent, texts_sent).

    `event` is "blocked" or "pending". Callers fire "pending" only on the first
    overdue notification, never on the 24-hour nags — otherwise a nagging task
    mails the manager every single day.

    ponytail: reuses the existing leave_alerts_enabled switch as the single
    "alert the admins" master toggle; give tasks their own flag if the two ever
    need to be turned off independently.
    """
    from apps.messaging.models import AdminContact, NotificationSetting

    if not NotificationSetting.load().leave_alerts_enabled:
        return 0, 0

    headline = HEADLINES.get(event, "Task update")
    detail = task.blocked_reason if event == "blocked" else "Still open past its deadline."

    contacts = AdminContact.objects.filter(is_active=True)
    subject = f"[Relay] {headline} — {task.employee.name}"
    body = "\n".join([
        f"Employee: {task.employee.name}",
        f"Task:     {task.title}",
        f"Due:      {task.due_date:%b %d, %Y}" + (f" {task.due_time:%I:%M %p}" if task.due_time else ""),
        f"Location: {task.location.name if task.location else '—'}",
        f"Detail:   {detail or '—'}",
    ])
    sms_text = (
        f"RELAY: {headline.lower()} — {task.employee.name}, \"{task.title}\" "
        f"(due {task.due_date:%b %d}). {detail or ''}".strip()
    )

    emails = [c.email for c in contacts if c.wants_email]
    if emails:
        try:
            send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, emails, fail_silently=False)
        except Exception as e:  # a mail outage must never break the employee's submit
            logger.error("Task %s alert email failed (task=%s): %s", event, task.pk, e)
            emails = []

    texts = 0
    for contact in contacts:
        if contact.wants_sms and send_sms(contact.phone, sms_text):
            texts += 1

    logger.info("Task %s alert: task=%s emails=%d texts=%d", event, task.pk, len(emails), texts)
    return len(emails), texts
