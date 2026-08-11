import logging

from django.db import models
from django.contrib.auth import get_user_model

logger = logging.getLogger(__name__)
User = get_user_model()


class Leave(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        APPROVED = "APPROVED", "Approved"
        EXTREME = "EXTREME", "Approved (Extreme Coverage)"
        REJECTED = "REJECTED", "Rejected"
        CANCELLED = "CANCELLED", "Cancelled"

    employee = models.ForeignKey(
        "accounts.Employee",
        on_delete=models.CASCADE,
        related_name="leaves",
    )
    start_date = models.DateField()
    end_date = models.DateField()
    reason = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    # Snapshot of ratio at time of decision (internal — never shown to employee via SMS)
    ratio_before = models.JSONField(null=True, blank=True)
    ratio_after = models.JSONField(null=True, blank=True)
    # Human-readable rejection reason (internal, shown only on dashboard)
    internal_note = models.TextField(blank=True)
    approved_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="Null means auto-processed via SMS",
    )
    # True when nobody at the employee's location was scheduled on these days at
    # the time of the request: the ratio numbers are a fallback guess, not a real
    # snapshot, so the dashboard says "No schedule" and the tallies skip it.
    unscheduled_day = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.employee.name}: {self.start_date} – {self.end_date} [{self.status}]"

    @property
    def duration_days(self):
        return (self.end_date - self.start_date).days + 1

    @property
    def ratio_display(self):
        """Coverage snapshot for the dashboard."""
        if self.unscheduled_day:
            return "No schedule"
        if self.ratio_before and self.ratio_after:
            return (f"{self.ratio_before.get('providers')}P:{self.ratio_before.get('mas')}MA → "
                    f"{self.ratio_after.get('providers')}P:{self.ratio_after.get('mas')}MA")
        if self.ratio_after:
            return f"{self.ratio_after.get('providers')}P:{self.ratio_after.get('mas')}MA"
        return "—"

    def save(self, *args, **kwargs):
        """Leave is usually requested for days already scheduled, so approving it
        clears the employee off the schedule for those days. The ratio snapshot on
        the leaves page already tells the approver what coverage this costs.
        ponytail: hard delete, no undo — un-approving won't put the shift back.
        Soft-delete the shifts if managers start asking to restore them."""
        from apps.shifts.models import Shift

        if self._state.adding and self.employee_id:
            # Record it now: approving below deletes the shifts we'd be looking at.
            self.unscheduled_day = not Shift.objects.filter(
                employee__location_id=self.employee.location_id,
                date__gte=self.start_date,
                date__lte=self.end_date,
            ).exists()

        super().save(*args, **kwargs)
        if self.status in (self.Status.APPROVED, self.Status.EXTREME):
            removed, _ = Shift.objects.filter(
                employee_id=self.employee_id,
                date__gte=self.start_date,
                date__lte=self.end_date,
            ).delete()
            if removed:
                logger.info(
                    "Leave %s approved for %s: removed %d shift(s) %s–%s",
                    self.pk, self.employee_id, removed, self.start_date, self.end_date,
                )
