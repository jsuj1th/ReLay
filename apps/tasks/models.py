import logging
from datetime import datetime, time

from django.conf import settings
from django.core import signing
from django.db import models
from django.utils import timezone

logger = logging.getLogger(__name__)

# Employees have no login, so the completion page is reached by a signed link —
# same mechanism as the public schedule (apps/dashboard/views.py:1184).
TASK_SALT = "task-link"
LINK_MAX_AGE = 60 * 60 * 24 * 30  # 30 days


class Task(models.Model):
    """A piece of work assigned to one employee, completed via a texted link.

    Recurrence uses one model, not a template plus instances: a task with a
    recurrence and no `series` is the series head and is itself the first real
    assignment; generated copies point back at it through `series`.
    ponytail: single model keeps one admin form; split it if heads ever need
    fields that occurrences do not.
    """

    class Proof(models.TextChoices):
        NONE = "NONE", "No proof"
        NOTE = "NOTE", "Written note"
        PHOTO = "PHOTO", "Photo"

    class Recurrence(models.TextChoices):
        ONCE = "", "One-off"
        DAILY = "DAILY", "Daily"
        WEEKLY = "WEEKLY", "Weekly"

    class Status(models.TextChoices):
        OPEN = "OPEN", "Open"
        DONE = "DONE", "Done"
        BLOCKED = "BLOCKED", "Can't do"

    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    employee = models.ForeignKey(
        "accounts.Employee", on_delete=models.CASCADE, related_name="tasks",
    )
    location = models.ForeignKey(
        "locations.Location",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tasks",
    )
    due_date = models.DateField()
    due_time = models.TimeField(
        null=True, blank=True,
        help_text="Deadline time of day. Blank means end of day.",
    )
    notify_time = models.TimeField(
        default=time(8, 0),
        help_text="Recurring tasks are created and texted at this time on their due date.",
    )
    nag_until_done = models.BooleanField(
        default=False,
        help_text="Keep texting every 24 hours after the deadline until it's done.",
    )
    proof = models.CharField(max_length=10, choices=Proof.choices, default=Proof.NONE)
    recurrence = models.CharField(
        max_length=10, choices=Recurrence.choices, default=Recurrence.ONCE, blank=True,
    )
    series = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="occurrences",
        help_text="Set on generated copies; points at the recurring original.",
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    completed_at = models.DateTimeField(null=True, blank=True)
    # Dedicated to overdue chasing: null means "never chased", which is how the
    # first pending notification is told apart from the 24-hour nags. Only the
    # first one alerts the admins.
    pending_notified_at = models.DateTimeField(null=True, blank=True)
    proof_note = models.TextField(blank=True)
    proof_photo = models.ImageField(upload_to="task_proof/", null=True, blank=True)
    blocked_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["due_date", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["series", "due_date"],
                name="uniq_occurrence_per_series_date",
            ),
        ]

    def __str__(self):
        return f"{self.title} — {self.employee.name} ({self.due_date})"

    @property
    def is_recurring_head(self):
        return bool(self.recurrence) and self.series_id is None

    @property
    def deadline(self):
        """Aware datetime this task is late after. No due_time means end of day."""
        naive = datetime.combine(self.due_date, self.due_time or time(23, 59))
        return timezone.make_aware(naive, timezone.get_current_timezone())

    @property
    def is_overdue(self):
        return self.status == self.Status.OPEN and timezone.now() > self.deadline

    @property
    def token(self):
        return signing.dumps(self.pk, salt=TASK_SALT)

    @property
    def link_path(self):
        return f"/task/{self.token}/"

    @property
    def link_url(self):
        return f"{settings.SITE_BASE_URL}{self.link_path}"


def task_from_token(token):
    """Resolve a signed link token to its Task, or None if invalid/expired/gone."""
    try:
        pk = signing.loads(token, salt=TASK_SALT, max_age=LINK_MAX_AGE)
    except signing.BadSignature:
        logger.info("Rejected task link: bad or expired signature")
        return None
    return Task.objects.filter(pk=pk).select_related("employee", "location").first()
