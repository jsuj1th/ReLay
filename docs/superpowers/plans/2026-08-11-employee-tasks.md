# Employee Tasks Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let managers assign one-off and recurring tasks to one or many employees, text them a signed link, chase the ones that miss their deadline, and record Done (with optional note or photo proof) or Can't-do (with a reason).

**Architecture:** A new Django app `apps.tasks` holds a single `Task` model. Recurring tasks use a self-FK: a task with `recurrence` set and `series=None` is the series head, and an hourly management command clones it forward at its `notify_time` and chases overdue tasks. Employees have no login, so the completion page is reached through a `django.core.signing` token in the URL — the same trick `public_schedule` already uses. SMS goes out through the existing `queue_notification` pipeline in `apps.messaging`.

**Tech Stack:** Django 5.2, SQLite locally / Postgres in prod, Telnyx SMS via `apps.messaging.sms.send_sms`, Django `TestCase` for tests, Pillow for `ImageField`.

**Spec:** `docs/superpowers/specs/2026-08-11-employee-tasks-design.md`

## Global Constraints

- Python/Django only. Do **not** add any new package to `requirements.txt` — everything needed (Django 5.2.15, django-storages 1.14.6, Pillow 12.3.0) is already installed.
- Run tests with `python manage.py test <label>`. The default settings module is `lms.settings.local` (set in `manage.py:9`). There is no pytest in this repo — use `django.test.TestCase`.
- `USE_TZ = True` and `TIME_ZONE = "America/Chicago"`. Any `datetime` built from a `date` plus a `time` must be passed through `timezone.make_aware(...)` before comparison with `timezone.now()`.
- Never send SMS from `Task.save()`. Sending is always an explicit call at the view or command level.
- Every test that can reach `apps.messaging.sms.send_sms` must patch it. A populated `TELNYX_API_KEY` in a developer's `.env` would otherwise make the suite send live texts.
- No channel abstraction. All outbound employee messages go through `notify_task_assigned` and `notify_task_pending`; all admin messages go through `send_task_admin_alert`. Adding Teams or email later is a branch inside those functions — do not build a channel registry.
- Follow existing code style: 4-space indent, double-quoted strings, module-level `logger = logging.getLogger(__name__)`, `logger.info(...)` on state changes.
- Mark any deliberate simplification with a `# ponytail:` comment naming the ceiling and the upgrade path. This codebase already uses that convention (see `apps/accounts/models.py:33`, `apps/shifts/models.py:52`).
- The brand palette used by every template: background `#EAE3D7`, panel `#F1EADD`, border `#E4DACB` / `#D6CBBA`, text `#2B2521`, muted `#9A8D7E`, brand `#8A3A2E`, green `#5F7A52`, alert `#C1440E`. Fonts: `'Spectral', serif` for headings, `'IBM Plex Sans', sans-serif` for body, `'IBM Plex Mono', monospace` for labels.
- Commit after every task, using the `type: subject` message style already in `git log`.

---

### Task 1: The `tasks` app, the `Task` model, and media settings

**Files:**
- Create: `apps/tasks/__init__.py`
- Create: `apps/tasks/apps.py`
- Create: `apps/tasks/models.py`
- Create: `apps/tasks/admin.py`
- Create: `apps/tasks/migrations/__init__.py`
- Create: `apps/tasks/tests.py`
- Modify: `lms/settings/base.py` (INSTALLED_APPS around line 13-28; add MEDIA + SITE_BASE_URL after the STATIC block near line 78)
- Modify: `lms/settings/production.py` (after the S3 block, around line 43)
- Modify: `lms/urls.py`

**Interfaces:**
- Consumes: `apps.accounts.models.Employee`, `apps.locations.models.Location`.
- Produces:
  - `apps.tasks.models.Task` with `Task.Proof`, `Task.Recurrence`, `Task.Status` text-choice classes.
  - `Task.token` → `str`, `Task.link_path` → `str` (e.g. `/task/<token>/`), `Task.link_url` → `str` (absolute, using `settings.SITE_BASE_URL`).
  - `Task.deadline` → aware `datetime`, `Task.is_overdue` → `bool`, `Task.is_recurring_head` → `bool`.
  - `apps.tasks.models.task_from_token(token: str) -> Task | None`.
  - `settings.SITE_BASE_URL` → `str`, `settings.MEDIA_URL` → `str`, `settings.MEDIA_ROOT` → `Path`.

- [ ] **Step 1: Create the app package skeleton**

Create `apps/tasks/__init__.py` and `apps/tasks/migrations/__init__.py` as empty files.

Create `apps/tasks/apps.py`:

```python
from django.apps import AppConfig


class TasksConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.tasks"
```

- [ ] **Step 2: Register the app and add the new settings**

In `lms/settings/base.py`, add `"apps.tasks",` to `INSTALLED_APPS` immediately after `"apps.shifts",`.

In the same file, directly below the `STATIC_ROOT = BASE_DIR / "staticfiles"` line, add:

```python
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

# Absolute base for links texted to employees. Notifications are also sent from
# a management command, where there is no request to build a URL from.
SITE_BASE_URL = env("SITE_BASE_URL", default="http://localhost:8000").rstrip("/")
```

In `lms/settings/production.py`, directly below the `STATIC_URL = f"https://{AWS_S3_CUSTOM_DOMAIN}/static/"` line, add:

```python
# Task proof photos go to the same bucket under media/, kept separate from static.
STORAGES = {
    "default": {
        "BACKEND": "storages.backends.s3boto3.S3Boto3Storage",
        "OPTIONS": {"location": "media", "default_acl": "public-read"},
    },
    "staticfiles": {"BACKEND": "storages.backends.s3boto3.S3Boto3Storage"},
}
MEDIA_URL = f"https://{AWS_S3_CUSTOM_DOMAIN}/media/"
```

`lms/settings/singlebox.py` already sets a `FileSystemStorage` default — leave it alone.

In `lms/urls.py`, serve uploaded files in development. Add these imports at the top:

```python
from django.conf import settings
from django.conf.urls.static import static
```

and append below the existing `urlpatterns` list:

```python
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
```

- [ ] **Step 3: Write the failing tests**

Create `apps/tasks/tests.py`:

```python
from datetime import time, timedelta

from django.test import TestCase
from django.utils import timezone

from apps.accounts.models import Employee
from apps.tasks.models import Task, task_from_token


class TaskModelTests(TestCase):
    def setUp(self):
        self.emp = Employee.objects.create(
            name="Ada", phone="+15550001111", employee_type=Employee.Type.PROVIDER,
        )
        self.task = Task.objects.create(
            title="Restock room 3",
            employee=self.emp,
            due_date=timezone.localdate(),
        )

    def test_defaults_are_open_one_off_and_proofless(self):
        self.assertEqual(self.task.status, Task.Status.OPEN)
        self.assertEqual(self.task.proof, Task.Proof.NONE)
        self.assertEqual(self.task.recurrence, Task.Recurrence.ONCE)
        self.assertEqual(self.task.notify_time, time(8, 0))
        self.assertFalse(self.task.nag_until_done)
        self.assertIsNone(self.task.due_time)
        self.assertIsNone(self.task.series)
        self.assertIsNone(self.task.pending_notified_at)

    def test_token_round_trips_to_the_same_task(self):
        self.assertEqual(task_from_token(self.task.token), self.task)

    def test_tampered_token_returns_none(self):
        self.assertIsNone(task_from_token("not-a-real-token"))

    def test_link_url_is_absolute_and_contains_the_token(self):
        self.assertTrue(self.task.link_url.startswith("http"))
        self.assertIn(self.task.token, self.task.link_url)

    def test_deadline_without_due_time_is_end_of_day(self):
        local = timezone.localtime(self.task.deadline)
        self.assertEqual(local.date(), self.task.due_date)
        self.assertEqual((local.hour, local.minute), (23, 59))

    def test_deadline_uses_due_time_when_set(self):
        self.task.due_time = time(14, 30)
        local = timezone.localtime(self.task.deadline)
        self.assertEqual((local.hour, local.minute), (14, 30))

    def test_is_overdue_only_for_open_tasks_past_the_deadline(self):
        yesterday = Task.objects.create(
            title="Late", employee=self.emp,
            due_date=timezone.localdate() - timedelta(days=1),
        )
        self.assertTrue(yesterday.is_overdue)

        yesterday.status = Task.Status.DONE
        self.assertFalse(yesterday.is_overdue)

        self.assertFalse(self.task.is_overdue)  # due today, end of day not reached

    def test_occurrences_are_unique_per_series_and_date(self):
        from django.db import IntegrityError, transaction

        tomorrow = timezone.localdate() + timedelta(days=1)
        Task.objects.create(
            title="Restock room 3", employee=self.emp,
            due_date=tomorrow, series=self.task,
        )
        # atomic() so the broken transaction doesn't poison the rest of the test case
        with self.assertRaises(IntegrityError), transaction.atomic():
            Task.objects.create(
                title="Restock room 3", employee=self.emp,
                due_date=tomorrow, series=self.task,
            )
```

- [ ] **Step 4: Run the tests to verify they fail**

Run: `python manage.py test apps.tasks -v 2`
Expected: FAIL — `ModuleNotFoundError: No module named 'apps.tasks.models'` (or an ImportError for `Task`).

- [ ] **Step 5: Write the model**

Create `apps/tasks/models.py`:

```python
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
```

Note: `signing.SignatureExpired` subclasses `BadSignature`, so the one `except` covers both.

- [ ] **Step 6: Create the migration**

Run: `python manage.py makemigrations tasks`
Expected: creates `apps/tasks/migrations/0001_initial.py`.

- [ ] **Step 7: Run the tests to verify they pass**

Run: `python manage.py test apps.tasks -v 2`
Expected: PASS, 8 tests.

- [ ] **Step 8: Register the model in Django admin**

Create `apps/tasks/admin.py`:

```python
from django.contrib import admin

from .models import Task


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = ("title", "employee", "due_date", "status", "recurrence", "location")
    list_filter = ("status", "recurrence", "proof", "nag_until_done", "location")
    search_fields = ("title", "employee__name")
    date_hierarchy = "due_date"
```

- [ ] **Step 9: Verify the app boots**

Run: `python manage.py check`
Expected: `System check identified no issues`.

- [ ] **Step 10: Commit**

```bash
git add apps/tasks lms/settings/base.py lms/settings/production.py lms/urls.py
git commit -m "feat: add Task model, tasks app, and media settings"
```

---

### Task 2: Assignment and pending SMS

**Files:**
- Modify: `apps/messaging/models.py:78-84` (the `NotificationType` choices)
- Modify: `apps/messaging/notifications.py` (add after `notify_shift_updated`, around line 296)
- Create: `apps/messaging/migrations/00XX_task_notification_types.py` (generated)
- Modify: `apps/tasks/tests.py` (append a new test class)

**Interfaces:**
- Consumes: `Task.title`, `Task.due_date`, `Task.deadline`, `Task.employee`, `Task.link_url` from Task 1; `queue_notification(employee, notification_type, message_body, related_object_id=None, send_immediately=False, batch_window_minutes=10)` from `apps/messaging/notifications.py:25`.
- Produces:
  - `apps.messaging.notifications.notify_task_assigned(task, send_immediately=False) -> NotificationQueue | None`
  - `apps.messaging.notifications.notify_task_pending(task) -> NotificationQueue | None`
  - `NotificationQueue.NotificationType.TASK_ASSIGNED` and `.TASK_PENDING`

- [ ] **Step 1: Write the failing tests**

Append to `apps/tasks/tests.py`:

```python
class TaskNotificationTests(TestCase):
    def setUp(self):
        self.emp = Employee.objects.create(
            name="Ada", phone="+15550001111", employee_type=Employee.Type.PROVIDER,
        )

    def test_assignment_queues_an_sms_containing_the_link(self):
        from apps.messaging.models import NotificationQueue
        from apps.messaging.notifications import notify_task_assigned

        task = Task.objects.create(
            title="Restock room 3", employee=self.emp,
            due_date=timezone.localdate() + timedelta(days=3),
        )
        notification = notify_task_assigned(task)

        self.assertIsNotNone(notification)
        self.assertEqual(
            notification.notification_type,
            NotificationQueue.NotificationType.TASK_ASSIGNED,
        )
        self.assertEqual(notification.related_object_id, task.id)
        self.assertIn("Restock room 3", notification.message_body)
        self.assertIn(task.token, notification.message_body)

    def test_task_due_today_sends_immediately(self):
        from unittest.mock import patch

        from apps.messaging.notifications import notify_task_assigned

        task = Task.objects.create(
            title="Urgent", employee=self.emp, due_date=timezone.localdate(),
        )
        # Patch the sender: an immediate notification really tries to text, and a
        # populated TELNYX_API_KEY in .env would make the suite send live SMS.
        with patch("apps.messaging.notifications.send_sms", return_value=True):
            notification = notify_task_assigned(task)
        self.assertLessEqual(notification.scheduled_send_at, timezone.now())

    def test_pending_sends_immediately_and_says_it_is_overdue(self):
        from unittest.mock import patch

        from apps.messaging.models import NotificationQueue
        from apps.messaging.notifications import notify_task_pending

        task = Task.objects.create(
            title="Restock room 3", employee=self.emp,
            due_date=timezone.localdate() - timedelta(days=1),
        )
        with patch("apps.messaging.notifications.send_sms", return_value=True):
            notification = notify_task_pending(task)

        self.assertEqual(
            notification.notification_type,
            NotificationQueue.NotificationType.TASK_PENDING,
        )
        self.assertIn("PENDING", notification.message_body)
        self.assertIn("Restock room 3", notification.message_body)
        self.assertIn(task.token, notification.message_body)
        self.assertLessEqual(notification.scheduled_send_at, timezone.now())
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python manage.py test apps.tasks.tests.TaskNotificationTests -v 2`
Expected: FAIL — `ImportError: cannot import name 'notify_task_assigned'`.

- [ ] **Step 3: Add the notification types**

In `apps/messaging/models.py`, inside `NotificationQueue.NotificationType`, add after the `LEAVE_CANCELLED` line:

```python
        TASK_ASSIGNED = "TASK_ASSIGNED", "Task Assigned"
        TASK_PENDING = "TASK_PENDING", "Task Pending"
```

`notification_type` is `max_length=20` and the longest new value is 13 characters, so the column does not need widening.

- [ ] **Step 4: Generate the migration**

Run: `python manage.py makemigrations messaging`
Expected: a new migration altering `notificationqueue.notification_type` choices.

- [ ] **Step 5: Write the notification helpers**

In `apps/messaging/notifications.py`, add after `notify_shift_updated` (immediately before `notify_leave_approved`):

```python
def _task_deadline_label(task):
    """'Fri, Aug 14' or 'Fri, Aug 14 2:30 PM' when the task has a deadline time."""
    label = task.due_date.strftime("%a, %b %d")
    if task.due_time:
        return f"{label} {task.due_time.strftime('%-I:%M %p')}"
    return label


def notify_task_assigned(task, send_immediately=False):
    """Text an employee a newly assigned task and its completion link.
    Tasks due today always send now. Not gated by the shift SMS switch — that
    toggle is about schedules, and a task with no text is a task nobody sees.
    """
    if task.due_date == timezone.localdate():
        send_immediately = True

    message = (
        f"Task: {task.title} | due {_task_deadline_label(task)} "
        f"| mark done: {task.link_url}"
    )

    return queue_notification(
        employee=task.employee,
        notification_type=NotificationQueue.NotificationType.TASK_ASSIGNED,
        message_body=message,
        related_object_id=task.id,
        send_immediately=send_immediately,
    )


def notify_task_pending(task):
    """Chase an employee whose task is past its deadline. Always sends now —
    batching a message that is already late defeats the point."""
    message = (
        f"PENDING: {task.title} was due {_task_deadline_label(task)} "
        f"and is still open. Mark done: {task.link_url}"
    )

    return queue_notification(
        employee=task.employee,
        notification_type=NotificationQueue.NotificationType.TASK_PENDING,
        message_body=message,
        related_object_id=task.id,
        send_immediately=True,
    )
```

`NotificationQueue` and `timezone` are already imported at the top of that module.

- [ ] **Step 6: Run the tests to verify they pass**

Run: `python manage.py test apps.tasks -v 2`
Expected: PASS, 11 tests.

- [ ] **Step 7: Commit**

```bash
git add apps/messaging apps/tasks/tests.py
git commit -m "feat: task assignment and pending SMS notifications"
```

---

### Task 3: Admin alerts for blocked and pending tasks

**Files:**
- Create: `apps/tasks/alerts.py`
- Modify: `apps/tasks/tests.py` (append a new test class)

**Interfaces:**
- Consumes: `apps.messaging.models.AdminContact` (with its `wants_email` / `wants_sms` properties) and `NotificationSetting.load()`; `apps.messaging.sms.send_sms(to, text) -> bool`.
- Produces: `apps.tasks.alerts.send_task_admin_alert(task, event) -> tuple[int, int]` returning `(emails_sent, texts_sent)`. `event` is the string `"blocked"` or `"pending"`.

This mirrors `send_leave_alert` in `apps/messaging/leave_alerts.py:47`. It is a plain function called from the view and the command, **not** a signal — unlike leaves, tasks change status from exactly two known places.

- [ ] **Step 1: Write the failing tests**

Append to `apps/tasks/tests.py`:

```python
class TaskAdminAlertTests(TestCase):
    def setUp(self):
        self.emp = Employee.objects.create(
            name="Ada", phone="+15550001111", employee_type=Employee.Type.PROVIDER,
        )
        self.task = Task.objects.create(
            title="Restock room 3", employee=self.emp,
            due_date=timezone.localdate(),
            status=Task.Status.BLOCKED,
            blocked_reason="Supply closet is locked",
        )

    def test_blocked_alert_emails_and_texts_active_contacts(self):
        from unittest.mock import patch

        from apps.messaging.models import AdminContact
        from apps.tasks.alerts import send_task_admin_alert

        AdminContact.objects.create(
            name="Manager", email="mgr@example.com", phone="+15559990000",
            channel=AdminContact.Channel.BOTH, is_active=True,
        )
        AdminContact.objects.create(
            name="Retired", email="old@example.com",
            channel=AdminContact.Channel.EMAIL, is_active=False,
        )

        with patch("apps.tasks.alerts.send_sms", return_value=True) as sms:
            emails, texts = send_task_admin_alert(self.task, "blocked")

        self.assertEqual((emails, texts), (1, 1))
        sent_text = sms.call_args[0][1]
        self.assertIn("Ada", sent_text)
        self.assertIn("Supply closet is locked", sent_text)

    def test_pending_alert_says_overdue_not_blocked(self):
        from unittest.mock import patch

        from apps.messaging.models import AdminContact
        from apps.tasks.alerts import send_task_admin_alert

        AdminContact.objects.create(
            name="Manager", phone="+15559990000",
            channel=AdminContact.Channel.SMS, is_active=True,
        )
        with patch("apps.tasks.alerts.send_sms", return_value=True) as sms:
            send_task_admin_alert(self.task, "pending")

        sent_text = sms.call_args[0][1]
        self.assertIn("overdue", sent_text.lower())

    def test_alert_is_skipped_when_admin_alerts_are_off(self):
        from apps.messaging.models import AdminContact, NotificationSetting
        from apps.tasks.alerts import send_task_admin_alert

        setting = NotificationSetting.load()
        setting.leave_alerts_enabled = False
        setting.save(update_fields=["leave_alerts_enabled"])
        AdminContact.objects.create(
            name="Manager", email="mgr@example.com",
            channel=AdminContact.Channel.EMAIL, is_active=True,
        )

        self.assertEqual(send_task_admin_alert(self.task, "blocked"), (0, 0))
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python manage.py test apps.tasks.tests.TaskAdminAlertTests -v 2`
Expected: FAIL — `ModuleNotFoundError: No module named 'apps.tasks.alerts'`.

- [ ] **Step 3: Write the alert module**

Create `apps/tasks/alerts.py`:

```python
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
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python manage.py test apps.tasks -v 2`
Expected: PASS, 14 tests.

- [ ] **Step 5: Commit**

```bash
git add apps/tasks/alerts.py apps/tasks/tests.py
git commit -m "feat: alert admin contacts on blocked and overdue tasks"
```

---

### Task 4: The employee completion page

**Files:**
- Create: `apps/tasks/views.py`
- Create: `templates/tasks/task_page.html`
- Modify: `lms/urls.py`
- Modify: `apps/tasks/tests.py` (append a new test class)

**Interfaces:**
- Consumes: `task_from_token(token)`, `Task.Status`, `Task.Proof` from Task 1; `send_task_admin_alert(task, event)` from Task 3.
- Produces: `apps.tasks.views.task_page(request, token)` served at the URL name `task_page` (path `/task/<str:token>/`).

- [ ] **Step 1: Write the failing tests**

Append to `apps/tasks/tests.py`:

```python
class TaskPageTests(TestCase):
    def setUp(self):
        self.emp = Employee.objects.create(
            name="Ada", phone="+15550001111", employee_type=Employee.Type.PROVIDER,
        )

    def make(self, **kwargs):
        defaults = dict(
            title="Restock room 3", employee=self.emp, due_date=timezone.localdate(),
        )
        return Task.objects.create(**{**defaults, **kwargs})

    def test_valid_link_shows_the_task(self):
        task = self.make()
        r = self.client.get(task.link_path)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Restock room 3")

    def test_tampered_token_404s(self):
        self.assertEqual(self.client.get("/task/bogus-token/").status_code, 404)

    def test_done_marks_the_task_complete(self):
        task = self.make()
        r = self.client.post(task.link_path, {"action": "done"})
        self.assertEqual(r.status_code, 200)
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.DONE)
        self.assertIsNotNone(task.completed_at)

    def test_note_proof_rejects_an_empty_note(self):
        task = self.make(proof=Task.Proof.NOTE)
        r = self.client.post(task.link_path, {"action": "done", "proof_note": "   "})
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.OPEN)
        self.assertContains(r, "describe what you did")

    def test_note_proof_accepts_a_filled_note(self):
        task = self.make(proof=Task.Proof.NOTE)
        self.client.post(task.link_path, {"action": "done", "proof_note": "All stocked"})
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.DONE)
        self.assertEqual(task.proof_note, "All stocked")

    def test_photo_proof_rejects_a_missing_photo(self):
        task = self.make(proof=Task.Proof.PHOTO)
        self.client.post(task.link_path, {"action": "done"})
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.OPEN)

    def test_blocked_records_the_reason_and_alerts_admins(self):
        from unittest.mock import patch

        task = self.make()
        with patch("apps.tasks.views.send_task_admin_alert") as alert:
            self.client.post(task.link_path, {"action": "blocked", "blocked_reason": "Closet locked"})
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.BLOCKED)
        self.assertEqual(task.blocked_reason, "Closet locked")
        alert.assert_called_once_with(task, "blocked")

    def test_blocked_requires_a_reason(self):
        task = self.make()
        r = self.client.post(task.link_path, {"action": "blocked", "blocked_reason": ""})
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.OPEN)
        self.assertContains(r, "tell us why")

    def test_reposting_a_done_task_does_not_change_it(self):
        task = self.make()
        self.client.post(task.link_path, {"action": "done"})
        task.refresh_from_db()
        first_completed_at = task.completed_at

        self.client.post(task.link_path, {"action": "blocked", "blocked_reason": "changed my mind"})
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.DONE)
        self.assertEqual(task.completed_at, first_completed_at)
```

`alert.assert_called_once_with(task, "blocked")` compares by primary key, since Django model equality is pk-based — the view's instance and the test's are equal.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python manage.py test apps.tasks.tests.TaskPageTests -v 2`
Expected: FAIL — 404 on every request, because `/task/<token>/` is not routed yet.

- [ ] **Step 3: Write the view**

Create `apps/tasks/views.py`:

```python
import logging

from django.http import Http404
from django.shortcuts import render
from django.utils import timezone

from .alerts import send_task_admin_alert
from .models import Task, task_from_token

logger = logging.getLogger(__name__)


def task_page(request, token):
    """Public, login-free page an employee reaches from their task SMS.

    Reachable by anyone holding the link — same trust model as the public
    schedule, and the blast radius is one task.
    ponytail: signed token over a stored per-task token; add a revocable token
    row if a link ever needs to be killed early.
    """
    task = task_from_token(token)
    if task is None:
        raise Http404("Invalid or expired task link")

    error = None
    if request.method == "POST" and task.status == Task.Status.OPEN:
        action = request.POST.get("action")
        if action == "done":
            note = (request.POST.get("proof_note") or "").strip()
            photo = request.FILES.get("proof_photo")
            if task.proof == Task.Proof.NOTE and not note:
                error = "Please describe what you did."
            elif task.proof == Task.Proof.PHOTO and not photo:
                error = "Please attach a photo."
            else:
                task.status = Task.Status.DONE
                task.completed_at = timezone.now()
                task.proof_note = note
                if photo:
                    task.proof_photo = photo
                task.save()
                logger.info("Task done: id=%s employee=%s", task.pk, task.employee.name)
        elif action == "blocked":
            reason = (request.POST.get("blocked_reason") or "").strip()
            if not reason:
                error = "Please tell us why."
            else:
                task.status = Task.Status.BLOCKED
                task.blocked_reason = reason
                task.save()
                logger.info("Task blocked: id=%s employee=%s", task.pk, task.employee.name)
                send_task_admin_alert(task, "blocked")

    return render(request, "tasks/task_page.html", {"task": task, "error": error})
```

A POST to an already-actioned task falls through to a plain re-render of the recorded outcome — a double tap or a re-opened link is harmless. Both terminal states also stop the pending sweep, which only looks at `OPEN` tasks.

- [ ] **Step 4: Route the URL**

In `lms/urls.py`, add the import alongside the existing `from apps.dashboard.views import public_schedule`:

```python
from apps.tasks.views import task_page
```

and add this entry to `urlpatterns`, directly below the `schedule/<str:token>/` line:

```python
    path("task/<str:token>/", task_page, name="task_page"),
```

- [ ] **Step 5: Write the template**

Create `templates/tasks/task_page.html`. This is a standalone page, not a dashboard page — it does **not** extend `base.html`, because `base.html` renders the manager sidebar.

```html
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{{ task.title }} — Relay</title>
  <link href="https://fonts.googleapis.com/css2?family=Spectral:wght@600&family=IBM+Plex+Sans:wght@400;600&family=IBM+Plex+Mono:wght@400&display=swap" rel="stylesheet">
  <style>
    body { background:#EAE3D7; color:#2B2521; font-family:'IBM Plex Sans',sans-serif;
           margin:0; padding:24px 16px; }
    .card { max-width:480px; margin:0 auto; background:#F1EADD; border:1px solid #E4DACB;
            padding:24px; }
    h1 { font-family:'Spectral',serif; font-size:24px; margin:0 0 4px; }
    .label { font-family:'IBM Plex Mono',monospace; font-size:11px; text-transform:uppercase;
             letter-spacing:0.08em; color:#9A8D7E; display:block; margin:16px 0 6px; }
    .desc { white-space:pre-wrap; margin:12px 0 0; }
    textarea, input[type=file] { width:100%; box-sizing:border-box; background:#FBF9F4;
             border:1px solid #D6CBBA; padding:8px 10px; font-family:inherit; font-size:15px; }
    button { font-family:'IBM Plex Sans',sans-serif; font-size:15px; font-weight:600;
             padding:12px 20px; border:1px solid #2B2521; cursor:pointer; width:100%;
             margin-top:12px; }
    .primary { background:#5F7A52; color:#FBF9F4; border-color:#5F7A52; }
    .secondary { background:transparent; color:#8A3A2E; border-color:#D6CBBA; }
    .error { background:#C1440E; color:#FBF9F4; padding:10px 12px; margin-bottom:16px; }
    .late { color:#C1440E; font-weight:600; }
    .outcome { border-top:1px solid #E4DACB; margin-top:20px; padding-top:16px; }
  </style>
</head>
<body>
  <div class="card">
    <span class="label">Task for {{ task.employee.name }}</span>
    <h1>{{ task.title }}</h1>
    <div style="color:#9A8D7E;">
      Due {{ task.due_date|date:"D, M j" }}{% if task.due_time %} at {{ task.due_time|time:"g:i A" }}{% endif %}
      {% if task.location %} · {{ task.location.name }}{% endif %}
      {% if task.is_overdue %}<span class="late"> · overdue</span>{% endif %}
    </div>
    {% if task.description %}<p class="desc">{{ task.description }}</p>{% endif %}

    {% if task.status == "OPEN" %}
      {% if error %}<div class="error">{{ error }}</div>{% endif %}

      <form method="post" enctype="multipart/form-data">
        {% csrf_token %}
        {% if task.proof == "NOTE" %}
          <span class="label">What did you do?</span>
          <textarea name="proof_note" rows="3"></textarea>
        {% elif task.proof == "PHOTO" %}
          <span class="label">Attach a photo</span>
          <input type="file" name="proof_photo" accept="image/*">
        {% endif %}
        <button class="primary" type="submit" name="action" value="done">Mark done</button>
      </form>

      <form method="post">
        {% csrf_token %}
        <span class="label">Can't do it?</span>
        <textarea name="blocked_reason" rows="2" placeholder="Tell your manager why"></textarea>
        <button class="secondary" type="submit" name="action" value="blocked">Can't do this</button>
      </form>
    {% else %}
      <div class="outcome">
        {% if task.status == "DONE" %}
          <strong style="color:#5F7A52;">Done{% if task.completed_at %} · {{ task.completed_at|date:"M j, g:i a" }}{% endif %}</strong>
          {% if task.proof_note %}<p class="desc">{{ task.proof_note }}</p>{% endif %}
          {% if task.proof_photo %}<img src="{{ task.proof_photo.url }}" alt="" style="max-width:100%;margin-top:12px;">{% endif %}
        {% else %}
          <strong style="color:#C1440E;">Reported as can't do</strong>
          <p class="desc">{{ task.blocked_reason }}</p>
        {% endif %}
        <p style="color:#9A8D7E;font-size:14px;">Nothing else to do here — your manager can see this, and you won't be texted about it again.</p>
      </div>
    {% endif %}
  </div>
</body>
</html>
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `python manage.py test apps.tasks -v 2`
Expected: PASS, 23 tests.

- [ ] **Step 7: Check the page by hand**

Run: `python manage.py shell -c "from apps.tasks.models import Task; print(Task.objects.first().link_path if Task.objects.exists() else 'create a task in /admin first')"`

Start the server (`python manage.py runserver`), open the printed path, and confirm the page renders and both buttons work.

- [ ] **Step 8: Commit**

```bash
git add apps/tasks/views.py templates/tasks lms/urls.py apps/tasks/tests.py
git commit -m "feat: employee task completion page behind a signed link"
```

---

### Task 5: `run_tasks` hourly command — recurrence and overdue chasing

**Files:**
- Create: `apps/tasks/management/__init__.py`
- Create: `apps/tasks/management/commands/__init__.py`
- Create: `apps/tasks/management/commands/run_tasks.py`
- Modify: `apps/tasks/tests.py` (append two new test classes)
- Modify: `docs/DEPLOY_RUNBOOK.md`

**Interfaces:**
- Consumes: `Task`, `Task.Recurrence`, `Task.Status`, `Task.deadline` from Task 1; `notify_task_assigned(task)` and `notify_task_pending(task)` from Task 2; `send_task_admin_alert(task, event)` from Task 3.
- Produces: the command `python manage.py run_tasks [--now YYYY-MM-DDTHH:MM]`.

The `--now` flag exists so tests can drive the clock without a freezing library. Production never passes it.

- [ ] **Step 1: Write the failing recurrence tests**

Append to `apps/tasks/tests.py`:

```python
class RunTasksRecurrenceTests(TestCase):
    def setUp(self):
        self.emp = Employee.objects.create(
            name="Ada", phone="+15550001111", employee_type=Employee.Type.PROVIDER,
        )
        self.today = timezone.localdate()
        self.yesterday = self.today - timedelta(days=1)

    def run_at(self, day, hour, minute=0):
        """Run the command as if the local clock read `day` at `hour:minute`."""
        from unittest.mock import patch

        from django.core.management import call_command

        stamp = f"{day.isoformat()}T{hour:02d}:{minute:02d}"
        with patch("apps.tasks.management.commands.run_tasks.notify_task_assigned") as assigned, \
             patch("apps.tasks.management.commands.run_tasks.notify_task_pending") as pending, \
             patch("apps.tasks.management.commands.run_tasks.send_task_admin_alert") as alert:
            call_command("run_tasks", "--now", stamp)
        return assigned, pending, alert

    def make_head(self, recurrence, notify_hour=8, due_date=None):
        return Task.objects.create(
            title="Open the clinic", employee=self.emp,
            due_date=due_date or self.yesterday,
            recurrence=recurrence,
            notify_time=time(notify_hour, 0),
        )

    def test_daily_head_fires_once_its_notify_time_has_passed(self):
        head = self.make_head(Task.Recurrence.DAILY, notify_hour=8)

        self.run_at(self.today, 7)
        self.assertEqual(head.occurrences.count(), 0)

        assigned, _, _ = self.run_at(self.today, 9)
        occurrences = head.occurrences.all()
        self.assertEqual(occurrences.count(), 1)
        self.assertEqual(occurrences[0].due_date, self.today)
        self.assertEqual(occurrences[0].title, "Open the clinic")
        self.assertEqual(occurrences[0].status, Task.Status.OPEN)
        self.assertEqual(occurrences[0].recurrence, Task.Recurrence.ONCE)
        self.assertEqual(assigned.call_count, 1)

    def test_a_second_run_the_same_day_creates_nothing(self):
        head = self.make_head(Task.Recurrence.DAILY, notify_hour=8)
        self.run_at(self.today, 9)
        assigned, _, _ = self.run_at(self.today, 10)

        self.assertEqual(head.occurrences.count(), 1)
        self.assertEqual(assigned.call_count, 0)

    def test_occurrences_inherit_the_heads_settings(self):
        head = Task.objects.create(
            title="Deep clean", employee=self.emp, due_date=self.yesterday,
            recurrence=Task.Recurrence.DAILY, notify_time=time(6, 0),
            due_time=time(17, 0), nag_until_done=True, proof=Task.Proof.PHOTO,
            description="Both treatment rooms",
        )
        self.run_at(self.today, 7)
        occurrence = head.occurrences.get()
        self.assertEqual(occurrence.due_time, time(17, 0))
        self.assertEqual(occurrence.notify_time, time(6, 0))
        self.assertTrue(occurrence.nag_until_done)
        self.assertEqual(occurrence.proof, Task.Proof.PHOTO)
        self.assertEqual(occurrence.description, "Both treatment rooms")

    def test_weekly_head_only_fires_on_its_weekday(self):
        head = self.make_head(
            Task.Recurrence.WEEKLY, due_date=self.today - timedelta(days=7),
        )
        self.run_at(self.today + timedelta(days=1), 9)
        self.assertEqual(head.occurrences.count(), 0)

        self.run_at(self.today + timedelta(days=7), 9)
        self.assertEqual(head.occurrences.count(), 1)

    def test_one_off_tasks_are_never_cloned(self):
        head = Task.objects.create(
            title="One time thing", employee=self.emp, due_date=self.yesterday,
        )
        self.run_at(self.today, 9)
        self.assertEqual(head.occurrences.count(), 0)

    def test_inactive_employees_are_skipped(self):
        head = self.make_head(Task.Recurrence.DAILY)
        self.emp.is_active = False
        self.emp.save(update_fields=["is_active"])
        self.run_at(self.today, 9)
        self.assertEqual(head.occurrences.count(), 0)
```

Add `time` to the `from datetime import ...` line at the top of the file if it is not already there.

- [ ] **Step 2: Write the failing overdue tests**

Also append to `apps/tasks/tests.py`:

```python
class RunTasksPendingTests(TestCase):
    def setUp(self):
        self.emp = Employee.objects.create(
            name="Ada", phone="+15550001111", employee_type=Employee.Type.PROVIDER,
        )
        self.today = timezone.localdate()

    def run_at(self, day, hour, minute=0):
        from unittest.mock import patch

        from django.core.management import call_command

        stamp = f"{day.isoformat()}T{hour:02d}:{minute:02d}"
        with patch("apps.tasks.management.commands.run_tasks.notify_task_assigned") as assigned, \
             patch("apps.tasks.management.commands.run_tasks.notify_task_pending") as pending, \
             patch("apps.tasks.management.commands.run_tasks.send_task_admin_alert") as alert:
            call_command("run_tasks", "--now", stamp)
        return assigned, pending, alert

    def test_task_past_its_due_time_is_chased_once_and_alerts_admins(self):
        task = Task.objects.create(
            title="Restock room 3", employee=self.emp,
            due_date=self.today, due_time=time(12, 0),
        )
        _, pending, alert = self.run_at(self.today, 11)
        self.assertEqual(pending.call_count, 0)

        _, pending, alert = self.run_at(self.today, 13)
        self.assertEqual(pending.call_count, 1)
        alert.assert_called_once_with(task, "pending")

        task.refresh_from_db()
        self.assertIsNotNone(task.pending_notified_at)

    def test_without_the_nag_flag_it_is_chased_only_once(self):
        Task.objects.create(
            title="Restock room 3", employee=self.emp,
            due_date=self.today, due_time=time(12, 0),
        )
        self.run_at(self.today, 13)
        _, pending, alert = self.run_at(self.today + timedelta(days=3), 13)

        self.assertEqual(pending.call_count, 0)
        self.assertEqual(alert.call_count, 0)

    def test_nagging_task_re_notifies_after_24_hours_but_not_before(self):
        Task.objects.create(
            title="Restock room 3", employee=self.emp,
            due_date=self.today, due_time=time(12, 0), nag_until_done=True,
        )
        self.run_at(self.today, 13)

        _, pending, alert = self.run_at(self.today, 20)
        self.assertEqual(pending.call_count, 0)

        _, pending, alert = self.run_at(self.today + timedelta(days=1), 14)
        self.assertEqual(pending.call_count, 1)
        # the admin heard about it the first time; nags are the employee's problem
        self.assertEqual(alert.call_count, 0)

    def test_a_task_due_today_with_no_due_time_is_not_yet_late(self):
        Task.objects.create(
            title="Restock room 3", employee=self.emp, due_date=self.today,
        )
        _, pending, _ = self.run_at(self.today, 23)
        self.assertEqual(pending.call_count, 0)

    def test_finished_tasks_are_never_chased(self):
        for status in (Task.Status.DONE, Task.Status.BLOCKED):
            Task.objects.create(
                title=f"Old {status}", employee=self.emp,
                due_date=self.today - timedelta(days=2), status=status,
            )
        _, pending, _ = self.run_at(self.today, 9)
        self.assertEqual(pending.call_count, 0)
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `python manage.py test apps.tasks.tests.RunTasksRecurrenceTests apps.tasks.tests.RunTasksPendingTests -v 2`
Expected: FAIL — `CommandError: Unknown command: 'run_tasks'`.

- [ ] **Step 4: Write the command**

Create `apps/tasks/management/__init__.py` and `apps/tasks/management/commands/__init__.py` as empty files.

Create `apps/tasks/management/commands/run_tasks.py`:

```python
"""Hourly task tick: create today's recurring occurrences and chase overdue work.

Run every hour from cron or an EventBridge-scheduled ECS task:
    python manage.py run_tasks

Safe to re-run: occurrences are unique per (series, due_date), and overdue
chasing is gated by pending_notified_at, so an extra run creates nothing and
texts nobody.
"""
import logging
from datetime import datetime, timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.messaging.notifications import notify_task_assigned, notify_task_pending
from apps.tasks.alerts import send_task_admin_alert
from apps.tasks.models import Task

logger = logging.getLogger(__name__)

NAG_INTERVAL = timedelta(hours=24)


class Command(BaseCommand):
    help = "Create due recurring tasks and re-notify anything past its deadline."

    def add_arguments(self, parser):
        parser.add_argument(
            "--now",
            dest="now",
            help="Pretend the local clock reads this ISO datetime. Testing only.",
        )

    def handle(self, *args, **options):
        now = timezone.now()
        if options.get("now"):
            now = timezone.make_aware(
                datetime.fromisoformat(options["now"]), timezone.get_current_timezone()
            )
        local = timezone.localtime(now)

        created = self.generate_occurrences(local.date(), local.time())
        chased = self.chase_overdue(now)

        logger.info("run_tasks: created=%d chased=%d at=%s", created, chased, local)
        self.stdout.write(f"Created {created} task(s), chased {chased} overdue task(s).")

    def generate_occurrences(self, today, time_of_day):
        """Clone each recurring head into today's occurrence, once its notify
        time has arrived, and text the assignee."""
        heads = (
            Task.objects.filter(series__isnull=True, employee__is_active=True)
            .exclude(recurrence=Task.Recurrence.ONCE)
            .select_related("employee")
        )

        created = 0
        for head in heads:
            if today <= head.due_date:
                continue
            if (head.recurrence == Task.Recurrence.WEEKLY
                    and today.weekday() != head.due_date.weekday()):
                continue
            if time_of_day < head.notify_time:
                continue

            occurrence, was_created = Task.objects.get_or_create(
                series=head,
                due_date=today,
                defaults={
                    "title": head.title,
                    "description": head.description,
                    "employee": head.employee,
                    "location": head.location,
                    "due_time": head.due_time,
                    "notify_time": head.notify_time,
                    "nag_until_done": head.nag_until_done,
                    "proof": head.proof,
                },
            )
            if was_created:
                notify_task_assigned(occurrence)
                created += 1

        return created

    def chase_overdue(self, now):
        """Text whoever is sitting on a task past its deadline. The first chase
        also alerts the admins; the 24-hour nags do not, or a stuck task would
        mail the manager every day."""
        # ponytail: filters by date in SQL and compares the exact deadline in
        # Python, because due_time is nullable. Push it into the query if the
        # open-task count ever gets large enough to matter.
        candidates = Task.objects.filter(
            status=Task.Status.OPEN, due_date__lte=timezone.localtime(now).date(),
        ).select_related("employee", "location")

        chased = 0
        for task in candidates:
            if now <= task.deadline:
                continue

            first_time = task.pending_notified_at is None
            if not first_time:
                if not task.nag_until_done:
                    continue
                if now - task.pending_notified_at < NAG_INTERVAL:
                    continue

            notify_task_pending(task)
            task.pending_notified_at = now
            task.save(update_fields=["pending_notified_at"])
            if first_time:
                send_task_admin_alert(task, "pending")
            chased += 1

        return chased
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `python manage.py test apps.tasks -v 2`
Expected: PASS, 34 tests.

- [ ] **Step 6: Document the deploy hook**

Add to `docs/DEPLOY_RUNBOOK.md`, at the end of the file:

```markdown
## Employee tasks

`run_tasks` must run every hour. Nothing in the app schedules it, and without it
recurring tasks are never created and overdue tasks are never chased.

    python manage.py run_tasks

Wire it to cron on singlebox, or an EventBridge-scheduled ECS task in
production. It is idempotent — an extra run in the same hour is a no-op.

`SITE_BASE_URL` must also be set to the real public origin, or every link texted
to an employee will point at `localhost:8000`.
```

- [ ] **Step 7: Commit**

```bash
git add apps/tasks/management apps/tasks/tests.py docs/DEPLOY_RUNBOOK.md
git commit -m "feat: hourly run_tasks command for recurrence and overdue chasing"
```

---

### Task 6: Manager dashboard — list, bulk assign, and employee detail section

**Files:**
- Modify: `apps/dashboard/forms.py` (append `TaskForm` and `TaskCreateForm`)
- Modify: `apps/dashboard/views.py` (append the four task views at the end)
- Modify: `apps/dashboard/urls.py`
- Create: `templates/dashboard/tasks.html`
- Create: `templates/dashboard/task_form.html`
- Modify: `templates/dashboard/employee_detail.html` (add a Tasks section before `{% endblock %}` at line 225)
- Modify: `templates/base.html` (add a nav link after the Shifts link, around line 868)
- Create: `apps/dashboard/test_tasks_dashboard.py`

**Interfaces:**
- Consumes: `Task` and its choice classes from Task 1; `notify_task_assigned` from Task 2.
- Produces: URL names `dashboard:tasks`, `dashboard:task_create`, `dashboard:task_edit`, `dashboard:task_delete`; `apps.dashboard.forms.TaskForm` (single employee, for edit) and `apps.dashboard.forms.TaskCreateForm` (multi-employee, for create).

- [ ] **Step 1: Write the failing tests**

Create `apps/dashboard/test_tasks_dashboard.py`:

```python
from datetime import time, timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from apps.accounts.models import Employee
from apps.tasks.models import Task


class TaskDashboardTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("mgr", password="pw12345!")
        self.client.force_login(self.user)
        self.emp = Employee.objects.create(
            name="Ada", phone="+15550001111", employee_type=Employee.Type.PROVIDER,
        )

    def form_data(self, **overrides):
        data = {
            "title": "Restock room 3",
            "description": "",
            "employees": [self.emp.id],
            "location": "",
            "due_date": (timezone.localdate() + timedelta(days=1)).isoformat(),
            "due_time": "",
            "notify_time": "08:00",
            "nag_until_done": "",
            "proof": Task.Proof.NONE,
            "recurrence": "",
        }
        data.update(overrides)
        return data

    def test_list_requires_login(self):
        self.client.logout()
        r = self.client.get("/dashboard/tasks/")
        self.assertEqual(r.status_code, 302)

    def test_list_shows_tasks(self):
        Task.objects.create(title="Restock room 3", employee=self.emp,
                            due_date=timezone.localdate())
        r = self.client.get("/dashboard/tasks/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Restock room 3")

    def test_list_filters_by_status(self):
        Task.objects.create(title="Alpha task", employee=self.emp,
                            due_date=timezone.localdate())
        Task.objects.create(title="Beta task", employee=self.emp,
                            due_date=timezone.localdate(), status=Task.Status.DONE)
        r = self.client.get("/dashboard/tasks/", {"status": "DONE"})
        self.assertContains(r, "Beta task")
        self.assertNotContains(r, "Alpha task")

    def test_create_saves_the_task_and_texts_the_employee(self):
        with patch("apps.dashboard.views.notify_task_assigned") as notify:
            r = self.client.post("/dashboard/tasks/new/",
                                 self.form_data(proof=Task.Proof.NOTE))
        self.assertEqual(r.status_code, 302)
        task = Task.objects.get(title="Restock room 3")
        self.assertEqual(task.proof, Task.Proof.NOTE)
        self.assertEqual(task.employee, self.emp)
        notify.assert_called_once_with(task)

    def test_create_stores_due_time_and_nag_flag(self):
        with patch("apps.dashboard.views.notify_task_assigned"):
            self.client.post("/dashboard/tasks/new/",
                             self.form_data(due_time="14:30", nag_until_done="on"))
        task = Task.objects.get(title="Restock room 3")
        self.assertEqual(task.due_time, time(14, 30))
        self.assertTrue(task.nag_until_done)

    def test_bulk_assign_creates_one_task_per_employee(self):
        second = Employee.objects.create(
            name="Grace", phone="+15550002222", employee_type=Employee.Type.PROVIDER,
        )
        third = Employee.objects.create(
            name="Linus", phone="+15550003333", employee_type=Employee.Type.PROVIDER,
        )
        with patch("apps.dashboard.views.notify_task_assigned") as notify:
            self.client.post(
                "/dashboard/tasks/new/",
                self.form_data(employees=[self.emp.id, second.id, third.id]),
            )
        tasks = Task.objects.filter(title="Restock room 3")
        self.assertEqual(tasks.count(), 3)
        self.assertEqual(
            sorted(t.employee.name for t in tasks), ["Ada", "Grace", "Linus"],
        )
        self.assertEqual(notify.call_count, 3)

    def test_edit_updates_without_texting(self):
        task = Task.objects.create(title="Old title", employee=self.emp,
                                   due_date=timezone.localdate())
        with patch("apps.dashboard.views.notify_task_assigned") as notify:
            self.client.post(f"/dashboard/tasks/{task.pk}/edit/", {
                "title": "New title",
                "description": "",
                "employee": self.emp.id,
                "location": "",
                "due_date": task.due_date.isoformat(),
                "due_time": "",
                "notify_time": "08:00",
                "nag_until_done": "",
                "proof": Task.Proof.NONE,
                "recurrence": "",
            })
        task.refresh_from_db()
        self.assertEqual(task.title, "New title")
        notify.assert_not_called()

    def test_delete_removes_the_task(self):
        task = Task.objects.create(title="Gone", employee=self.emp,
                                   due_date=timezone.localdate())
        self.client.post(f"/dashboard/tasks/{task.pk}/delete/")
        self.assertFalse(Task.objects.filter(pk=task.pk).exists())

    def test_employee_detail_lists_that_employees_tasks(self):
        other = Employee.objects.create(
            name="Grace", phone="+15550002222", employee_type=Employee.Type.PROVIDER,
        )
        Task.objects.create(title="Ada task", employee=self.emp,
                            due_date=timezone.localdate())
        Task.objects.create(title="Grace task", employee=other,
                            due_date=timezone.localdate())
        r = self.client.get(f"/dashboard/employees/{self.emp.pk}/")
        self.assertContains(r, "Ada task")
        self.assertNotContains(r, "Grace task")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python manage.py test apps.dashboard.test_tasks_dashboard -v 2`
Expected: FAIL — 404s, because `/dashboard/tasks/` is not routed.

- [ ] **Step 3: Add the forms**

Append to `apps/dashboard/forms.py`:

```python
class TaskForm(forms.ModelForm):
    """Edit a single assigned task. Proof, deadline and recurrence are the
    manager's call."""

    class Meta:
        model = Task
        fields = ("title", "description", "employee", "location", "due_date",
                  "due_time", "notify_time", "nag_until_done", "proof", "recurrence")
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "employee": forms.Select(attrs={"class": "form-control"}),
            "location": forms.Select(attrs={"class": "form-control"}),
            "due_date": forms.DateInput(attrs={"type": "date", "class": "form-control"}),
            "due_time": forms.TimeInput(attrs={"type": "time", "class": "form-control"}),
            "notify_time": forms.TimeInput(attrs={"type": "time", "class": "form-control"}),
            "proof": forms.Select(attrs={"class": "form-control"}),
            "recurrence": forms.Select(attrs={"class": "form-control"}),
        }
        help_texts = {
            "due_time": "Deadline time of day. Leave blank for end of day.",
            "notify_time": "Recurring tasks are created and texted at this time.",
            "nag_until_done": "Text every 24 hours after the deadline until it's done.",
            "proof": "What the employee must submit when marking this done.",
            "recurrence": "Repeats are generated hourly by the run_tasks command.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "employee" in self.fields:
            self.fields["employee"].queryset = Employee.objects.filter(
                is_active=True
            ).order_by("name")
        self.fields["location"].required = False
        self.fields["description"].required = False
        self.fields["due_time"].required = False


class TaskCreateForm(TaskForm):
    """Assignment form: the same task can be handed to several people at once,
    producing one independent task each."""

    employees = forms.ModelMultipleChoiceField(
        queryset=Employee.objects.none(),
        widget=forms.SelectMultiple(attrs={"class": "form-control", "size": 8}),
        help_text="Pick one or more. Each person gets their own copy of this task.",
    )

    class Meta(TaskForm.Meta):
        fields = tuple(f for f in TaskForm.Meta.fields if f != "employee")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employees"].queryset = Employee.objects.filter(
            is_active=True
        ).order_by("name")
```

Add `from apps.tasks.models import Task` to the imports at the top of that file.

- [ ] **Step 4: Add the views**

Append to `apps/dashboard/views.py`:

```python
# Employee tasks


@login_required
def task_list(request):
    """All assigned tasks, filterable by status, employee and location."""
    tasks = Task.objects.select_related("employee", "location")

    status = request.GET.get("status", "")
    employee_id = request.GET.get("employee", "")
    location_id = request.GET.get("location", "")
    if status:
        tasks = tasks.filter(status=status)
    if employee_id:
        tasks = tasks.filter(employee_id=employee_id)
    if location_id:
        tasks = tasks.filter(location_id=location_id)

    return render(request, "dashboard/tasks.html", {
        "tasks": tasks,
        "statuses": Task.Status.choices,
        "employees": Employee.objects.filter(is_active=True).order_by("name"),
        "locations": Location.objects.all(),
        "selected_status": status,
        "selected_employee": employee_id,
        "selected_location": location_id,
    })


@login_required
def task_create(request):
    """Assign a task to one or more employees. Each gets an independent copy."""
    form = TaskCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        fields = dict(form.cleaned_data)
        employees = fields.pop("employees")
        for employee in employees:
            task = Task.objects.create(employee=employee, **fields)
            logger.info("Task created: id=%s employee=%s", task.pk, employee.name)
            notify_task_assigned(task)
        names = ", ".join(e.name for e in employees)
        messages.success(request, f"Task assigned to {names}. SMS queued.")
        return redirect("dashboard:tasks")
    return render(request, "dashboard/task_form.html", {"form": form, "action": "Assign"})


@login_required
def task_edit(request, pk):
    task = get_object_or_404(Task, pk=pk)
    form = TaskForm(request.POST or None, instance=task)
    if request.method == "POST" and form.is_valid():
        form.save()
        logger.info("Task updated: id=%s", task.pk)
        messages.success(request, "Task updated. No SMS sent — assigning is what notifies.")
        return redirect("dashboard:tasks")
    return render(request, "dashboard/task_form.html",
                  {"form": form, "task": task, "action": "Edit"})


@login_required
def task_delete(request, pk):
    task = get_object_or_404(Task, pk=pk)
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)
    occurrences = task.occurrences.count()
    task.delete()  # cascades to occurrences — deleting a series ends the series
    logger.info("Task deleted: id=%s occurrences=%d", pk, occurrences)
    extra = f" and {occurrences} generated repeat(s)" if occurrences else ""
    messages.success(request, f"Task deleted{extra}.")
    return redirect("dashboard:tasks")
```

`fields.pop("employees")` works because every remaining key in `cleaned_data` is a `Task` model field — the form declares no other extra fields.

Add these to the imports at the top of `apps/dashboard/views.py`:

```python
from apps.tasks.models import Task
from apps.messaging.notifications import notify_task_assigned
```

and add `TaskForm, TaskCreateForm` to the existing `from .forms import ...` line.

- [ ] **Step 5: Show tasks on the employee detail page**

In `apps/dashboard/views.py`, find `employee_detail` and add this key to the context dict it renders (the one around line 1053 that includes `"public_url"`):

```python
        "tasks": Task.objects.filter(employee=employee).select_related("location")[:20],
```

- [ ] **Step 6: Route the URLs**

In `apps/dashboard/urls.py`, add after the `sms/` line:

```python
    path("tasks/", views.task_list, name="tasks"),
    path("tasks/new/", views.task_create, name="task_create"),
    path("tasks/<int:pk>/edit/", views.task_edit, name="task_edit"),
    path("tasks/<int:pk>/delete/", views.task_delete, name="task_delete"),
```

- [ ] **Step 7: Write the list template**

Create `templates/dashboard/tasks.html`:

```html
{% extends "base.html" %}
{% block title %}Tasks — Relay{% endblock %}

{% block content %}
<div class="mb-4" style="display:flex;align-items:flex-end;justify-content:space-between;gap:12px;flex-wrap:wrap;">
  <div>
    <h2 class="page-title">Tasks</h2>
    <div class="section-label" style="margin-top:4px">assigned work, and who has finished it</div>
  </div>
  <a href="{% url 'dashboard:task_create' %}" class="relay-btn">Assign a task</a>
</div>

<div style="background:#F1EADD;border:1px solid #E4DACB;padding:14px 18px;margin-bottom:20px;">
  <form method="get" class="row g-2 align-items-end">
    <div class="col-auto">
      <label style="font-family:'IBM Plex Mono',monospace;font-size:11px;text-transform:uppercase;letter-spacing:0.08em;color:#9A8D7E;display:block;margin-bottom:6px;">Status</label>
      <select name="status" style="font-family:'IBM Plex Sans',sans-serif;font-size:14px;background:#FBF9F4;border:1px solid #D6CBBA;border-radius:0;color:#2B2521;padding:6px 10px;">
        <option value="">All</option>
        {% for value, label in statuses %}
          <option value="{{ value }}" {% if selected_status == value %}selected{% endif %}>{{ label }}</option>
        {% endfor %}
      </select>
    </div>
    <div class="col-auto">
      <label style="font-family:'IBM Plex Mono',monospace;font-size:11px;text-transform:uppercase;letter-spacing:0.08em;color:#9A8D7E;display:block;margin-bottom:6px;">Employee</label>
      <select name="employee" style="font-family:'IBM Plex Sans',sans-serif;font-size:14px;background:#FBF9F4;border:1px solid #D6CBBA;border-radius:0;color:#2B2521;padding:6px 10px;">
        <option value="">All</option>
        {% for e in employees %}
          <option value="{{ e.id }}" {% if selected_employee == e.id|stringformat:"s" %}selected{% endif %}>{{ e.name }}</option>
        {% endfor %}
      </select>
    </div>
    <div class="col-auto">
      <label style="font-family:'IBM Plex Mono',monospace;font-size:11px;text-transform:uppercase;letter-spacing:0.08em;color:#9A8D7E;display:block;margin-bottom:6px;">Location</label>
      <select name="location" style="font-family:'IBM Plex Sans',sans-serif;font-size:14px;background:#FBF9F4;border:1px solid #D6CBBA;border-radius:0;color:#2B2521;padding:6px 10px;">
        <option value="">All</option>
        {% for l in locations %}
          <option value="{{ l.id }}" {% if selected_location == l.id|stringformat:"s" %}selected{% endif %}>{{ l.name }}</option>
        {% endfor %}
      </select>
    </div>
    <div class="col-auto"><button type="submit" class="relay-btn">Filter</button></div>
  </form>
</div>

<table class="table">
  <thead>
    <tr><th>Task</th><th>Assigned to</th><th>Due</th><th>Status</th><th></th></tr>
  </thead>
  <tbody>
    {% for task in tasks %}
      <tr>
        <td>
          {{ task.title }}
          {% if task.recurrence %}<span style="font-family:'IBM Plex Mono',monospace;font-size:11px;color:#9A8D7E;"> · {{ task.get_recurrence_display|lower }}</span>{% endif %}
          {% if task.nag_until_done %}<span style="font-family:'IBM Plex Mono',monospace;font-size:11px;color:#8A3A2E;"> · nags</span>{% endif %}
        </td>
        <td>{{ task.employee.name }}</td>
        <td>
          {{ task.due_date|date:"M j" }}{% if task.due_time %} {{ task.due_time|time:"g:i A" }}{% endif %}
          {% if task.is_overdue %}<span style="color:#C1440E;"> · overdue</span>{% endif %}
        </td>
        <td>
          {% if task.status == "DONE" %}<span style="color:#5F7A52;">Done</span>
          {% elif task.status == "BLOCKED" %}<span style="color:#C1440E;" title="{{ task.blocked_reason }}">Can't do</span>
          {% else %}<span style="color:#9A8D7E;">Open</span>{% endif %}
        </td>
        <td style="text-align:right;white-space:nowrap;">
          <a href="{% url 'dashboard:task_edit' task.pk %}" class="relay-btn" style="font-size:12px;padding:4px 10px;">Edit</a>
          <form method="post" action="{% url 'dashboard:task_delete' task.pk %}" class="d-inline"
                data-confirm="Delete this task{% if task.occurrences.exists %} and its {{ task.occurrences.count }} generated repeat(s){% endif %}?">
            {% csrf_token %}
            <button type="submit" class="relay-btn" style="font-size:12px;padding:4px 10px;color:#C1440E;">Delete</button>
          </form>
        </td>
      </tr>
    {% empty %}
      <tr><td colspan="5" style="color:#9A8D7E;">No tasks yet.</td></tr>
    {% endfor %}
  </tbody>
</table>
{% endblock %}
```

- [ ] **Step 8: Write the form template**

Create `templates/dashboard/task_form.html`:

```html
{% extends "base.html" %}
{% block title %}{{ action }} Task — Relay{% endblock %}

{% block content %}
<div class="mb-4">
  <h2 class="page-title">{{ action }} task</h2>
  <div class="section-label" style="margin-top:4px">each person gets a text with a link to mark it done</div>
</div>

<div style="background:#F1EADD;border:1px solid #E4DACB;padding:24px;max-width:640px;">
  <form method="post">
    {% csrf_token %}
    {{ form.as_p }}
    <button type="submit" class="relay-btn">{{ action }} task</button>
    <a href="{% url 'dashboard:tasks' %}" style="margin-left:12px;color:#8A3A2E;">Cancel</a>
  </form>
</div>
{% endblock %}
```

- [ ] **Step 9: Add the Tasks section to the employee detail page**

In `templates/dashboard/employee_detail.html`, insert this immediately before the final `{% endblock %}` (line 225):

```html
<div style="background:#F1EADD;border:1px solid #E4DACB;padding:20px;margin-top:24px;">
  <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:12px;">
    <h3 style="font-family:'Spectral',serif; font-size:20px; font-weight:600; color:#2B2521; margin:0;">Tasks</h3>
    <a href="{% url 'dashboard:tasks' %}?employee={{ employee.pk }}" style="color:#8A3A2E;font-size:14px;">See all</a>
  </div>
  <table class="table" style="margin:0;">
    <tbody>
      {% for task in tasks %}
        <tr>
          <td>{{ task.title }}</td>
          <td style="color:#9A8D7E;">{{ task.due_date|date:"M j" }}{% if task.due_time %} {{ task.due_time|time:"g:i A" }}{% endif %}</td>
          <td style="text-align:right;">
            {% if task.status == "DONE" %}<span style="color:#5F7A52;">Done</span>
            {% elif task.status == "BLOCKED" %}<span style="color:#C1440E;">Can't do</span>
            {% elif task.is_overdue %}<span style="color:#C1440E;">Overdue</span>
            {% else %}<span style="color:#9A8D7E;">Open</span>{% endif %}
          </td>
        </tr>
      {% empty %}
        <tr><td style="color:#9A8D7E;">No tasks assigned.</td></tr>
      {% endfor %}
    </tbody>
  </table>
</div>
```

- [ ] **Step 10: Add the nav link**

In `templates/base.html`, insert after the Shifts nav link (the block ending `</a>` around line 868):

```html
      <a class="nav-link {% if 'task' in request.resolver_match.url_name %}active{% endif %}" href="{% url 'dashboard:tasks' %}">
        <i class="bi bi-check2-square"></i>Tasks
      </a>
```

- [ ] **Step 11: Run the tests to verify they pass**

Run: `python manage.py test apps.dashboard.test_tasks_dashboard -v 2`
Expected: PASS, 9 tests.

- [ ] **Step 12: Run the whole suite**

Run: `python manage.py test`
Expected: PASS, no regressions in the existing tests.

- [ ] **Step 13: Check the dashboard by hand**

Start `python manage.py runserver`, log in, and confirm: the Tasks nav link works, assigning to three people at once creates three rows, the filters work, an overdue task shows the red marker, the employee detail page shows the Tasks section, and delete asks for confirmation.

- [ ] **Step 14: Commit**

```bash
git add apps/dashboard templates/dashboard/tasks.html templates/dashboard/task_form.html templates/dashboard/employee_detail.html templates/base.html
git commit -m "feat: task management dashboard with bulk assignment"
```

---

### Task 7: Update the task tracker

**Files:**
- Modify: `TASKS.md`

- [ ] **Step 1: Record the shipped feature**

In `TASKS.md`, add to the `## Completed` list:

```markdown
- [x] **Employee tasks:** assign one-off and recurring tasks to one or many employees, SMS with a signed completion link, deadline chasing with optional 24-hour nagging, admin alerts on blocked and overdue, Done (with note/photo proof) or Can't-do (with reason), per-employee task list on the employee page
```

Add to the `## Backlog` list:

```markdown
- [ ] **Teams / email task notifications:** second and third channels inside `notify_task_assigned` and `notify_task_pending`
- [ ] **Task completion over SMS:** let employees reply `DONE <code>` instead of opening the link
- [ ] **Recurring look-ahead:** show upcoming generated occurrences on the dashboard before their notify time
- [ ] **Revocable task links:** per-task stored token so a link can be killed before its 30-day expiry
```

Update the `**Last updated:**` line at the top to `2026-08-11`.

- [ ] **Step 2: Commit**

```bash
git add TASKS.md
git commit -m "docs: record employee tasks feature in the tracker"
```

---

## Deploy checklist (not code — do this after merging)

- Set `SITE_BASE_URL` in the production environment to the real public origin, e.g. `https://relay.example.com`. If it stays at the default, every texted link points at `localhost:8000`.
- Schedule `python manage.py run_tasks` **hourly** (cron on singlebox, EventBridge → ECS task in production). Without it, recurring tasks are never created and nothing overdue is ever chased.
- Confirm the S3 bucket policy allows `media/` uploads from the ECS task role if photo proof is used.
- `nag_until_done` tasks text daily with no cap until someone acts. Watch the Telnyx spend after the first week.
