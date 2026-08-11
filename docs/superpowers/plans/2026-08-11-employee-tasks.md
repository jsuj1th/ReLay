# Employee Tasks Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let managers assign one-off and recurring tasks to employees, text them a signed link, and record Done (with optional note or photo proof) or Can't-do (with a reason).

**Architecture:** A new Django app `apps.tasks` holds a single `Task` model. Recurring tasks use a self-FK: a task with `recurrence` set and `series=None` is the series head, and a nightly management command clones it forward. Employees have no login, so the completion page is reached through a `django.core.signing` token in the URL — the same trick `public_schedule` already uses. SMS goes out through the existing `queue_notification` pipeline in `apps.messaging`.

**Tech Stack:** Django 5.2, SQLite locally / Postgres in prod, Telnyx SMS via `apps.messaging.sms.send_sms`, Django `TestCase` for tests, Pillow for `ImageField`.

**Spec:** `docs/superpowers/specs/2026-08-11-employee-tasks-design.md`

## Global Constraints

- Python/Django only. Do **not** add any new package to `requirements.txt` — everything needed (Django 5.2.15, django-storages 1.14.6, Pillow 12.3.0) is already installed.
- Run tests with `python manage.py test <label>`. The default settings module is `lms.settings.local` (set in `manage.py:9`). There is no pytest in this repo — use `django.test.TestCase`.
- Follow existing code style: 4-space indent, double-quoted strings, module-level `logger = logging.getLogger(__name__)`, `logger.info(...)` on state changes.
- Mark any deliberate simplification with a `# ponytail:` comment naming the ceiling and the upgrade path. This codebase already uses that convention (see `apps/accounts/models.py:33`, `apps/shifts/models.py:52`).
- The brand palette used by every template: background `#EAE3D7`, panel `#F1EADD`, border `#E4DACB` / `#D6CBBA`, text `#2B2521`, muted `#9A8D7E`, brand `#8A3A2E`, green `#5F7A52`, alert `#C1440E`. Fonts: `'Spectral', serif` for headings, `'IBM Plex Sans', sans-serif` for body, `'IBM Plex Mono', monospace` for labels.
- Never send SMS from `Task.save()`. Sending is always an explicit call at the view or command level.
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
from datetime import timedelta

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
        self.assertIsNone(self.task.series)

    def test_token_round_trips_to_the_same_task(self):
        self.assertEqual(task_from_token(self.task.token), self.task)

    def test_tampered_token_returns_none(self):
        self.assertIsNone(task_from_token("not-a-real-token"))

    def test_link_url_is_absolute_and_contains_the_token(self):
        self.assertTrue(self.task.link_url.startswith("http"))
        self.assertIn(self.task.token, self.task.link_url)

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

from django.conf import settings
from django.core import signing
from django.db import models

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
Expected: PASS, 5 tests.

- [ ] **Step 8: Register the model in Django admin**

Create `apps/tasks/admin.py`:

```python
from django.contrib import admin

from .models import Task


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = ("title", "employee", "due_date", "status", "recurrence", "location")
    list_filter = ("status", "recurrence", "proof", "location")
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

### Task 2: SMS notification for a new task

**Files:**
- Modify: `apps/messaging/models.py:78-84` (the `NotificationType` choices)
- Modify: `apps/messaging/notifications.py` (add after `notify_shift_updated`, around line 296)
- Create: `apps/messaging/migrations/00XX_task_assigned_choice.py` (generated)
- Modify: `apps/tasks/tests.py` (append a new test class)

**Interfaces:**
- Consumes: `Task.title`, `Task.due_date`, `Task.employee`, `Task.link_url` from Task 1; `queue_notification(employee, notification_type, message_body, related_object_id=None, send_immediately=False, batch_window_minutes=10)` from `apps/messaging/notifications.py:25`.
- Produces: `apps.messaging.notifications.notify_task_assigned(task, send_immediately=False) -> NotificationQueue | None` and the `NotificationQueue.NotificationType.TASK_ASSIGNED` choice.

- [ ] **Step 1: Write the failing test**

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
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python manage.py test apps.tasks.tests.TaskNotificationTests -v 2`
Expected: FAIL — `ImportError: cannot import name 'notify_task_assigned'`.

- [ ] **Step 3: Add the notification type**

In `apps/messaging/models.py`, inside `NotificationQueue.NotificationType`, add after the `LEAVE_CANCELLED` line:

```python
        TASK_ASSIGNED = "TASK_ASSIGNED", "Task Assigned"
```

`notification_type` is `max_length=20` and `"TASK_ASSIGNED"` is 13 characters, so the column does not need widening.

- [ ] **Step 4: Generate the migration**

Run: `python manage.py makemigrations messaging`
Expected: a new migration altering `notificationqueue.notification_type` choices.

- [ ] **Step 5: Write the notification helper**

In `apps/messaging/notifications.py`, add after `notify_shift_updated` (immediately before `notify_leave_approved`):

```python
def notify_task_assigned(task, send_immediately=False):
    """Text an employee a newly assigned task and its completion link.
    Tasks due today always send now. Not gated by the shift SMS switch — that
    toggle is about schedules, and a task with no text is a task nobody sees.
    """
    if task.due_date == timezone.localdate():
        send_immediately = True

    message = (
        f"Task: {task.title} | due {task.due_date.strftime('%a, %b %d')} "
        f"| mark done: {task.link_url}"
    )

    return queue_notification(
        employee=task.employee,
        notification_type=NotificationQueue.NotificationType.TASK_ASSIGNED,
        message_body=message,
        related_object_id=task.id,
        send_immediately=send_immediately,
    )
```

`NotificationQueue` and `timezone` are already imported at the top of that module.

- [ ] **Step 6: Run the tests to verify they pass**

Run: `python manage.py test apps.tasks -v 2`
Expected: PASS, 7 tests.

- [ ] **Step 7: Commit**

```bash
git add apps/messaging apps/tasks/tests.py
git commit -m "feat: text employees their assigned tasks with a completion link"
```

---

### Task 3: Admin alert when an employee can't do a task

**Files:**
- Create: `apps/tasks/alerts.py`
- Modify: `apps/tasks/tests.py` (append a new test class)

**Interfaces:**
- Consumes: `apps.messaging.models.AdminContact` (with its `wants_email` / `wants_sms` properties) and `NotificationSetting.load()`; `apps.messaging.sms.send_sms(to, text) -> bool`.
- Produces: `apps.tasks.alerts.send_task_blocked_alert(task) -> tuple[int, int]` returning `(emails_sent, texts_sent)`.

This mirrors `send_leave_alert` in `apps/messaging/leave_alerts.py:47`. It is a plain function called from the view, **not** a signal — unlike leaves, tasks change status from exactly one place.

- [ ] **Step 1: Write the failing test**

Append to `apps/tasks/tests.py`:

```python
class TaskBlockedAlertTests(TestCase):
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

    def test_alert_emails_and_texts_active_contacts(self):
        from unittest.mock import patch

        from apps.messaging.models import AdminContact
        from apps.tasks.alerts import send_task_blocked_alert

        AdminContact.objects.create(
            name="Manager", email="mgr@example.com", phone="+15559990000",
            channel=AdminContact.Channel.BOTH, is_active=True,
        )
        AdminContact.objects.create(
            name="Retired", email="old@example.com",
            channel=AdminContact.Channel.EMAIL, is_active=False,
        )

        with patch("apps.tasks.alerts.send_sms", return_value=True) as sms:
            emails, texts = send_task_blocked_alert(self.task)

        self.assertEqual((emails, texts), (1, 1))
        sent_text = sms.call_args[0][1]
        self.assertIn("Ada", sent_text)
        self.assertIn("Supply closet is locked", sent_text)

    def test_alert_is_skipped_when_admin_alerts_are_off(self):
        from apps.messaging.models import AdminContact, NotificationSetting
        from apps.tasks.alerts import send_task_blocked_alert

        setting = NotificationSetting.load()
        setting.leave_alerts_enabled = False
        setting.save(update_fields=["leave_alerts_enabled"])
        AdminContact.objects.create(
            name="Manager", email="mgr@example.com",
            channel=AdminContact.Channel.EMAIL, is_active=True,
        )

        self.assertEqual(send_task_blocked_alert(self.task), (0, 0))
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python manage.py test apps.tasks.tests.TaskBlockedAlertTests -v 2`
Expected: FAIL — `ModuleNotFoundError: No module named 'apps.tasks.alerts'`.

- [ ] **Step 3: Write the alert module**

Create `apps/tasks/alerts.py`:

```python
"""Tell the admin contacts when an employee says they can't do a task.

Mirrors apps/messaging/leave_alerts.py, but is called directly from the
completion view rather than from a signal: a task's status changes in exactly
one place.
"""
import logging

from django.conf import settings
from django.core.mail import send_mail

from apps.messaging.sms import send_sms

logger = logging.getLogger(__name__)


def send_task_blocked_alert(task):
    """Notify every active admin contact. Returns (emails_sent, texts_sent).
    ponytail: reuses the existing leave_alerts_enabled switch as the single
    "alert the admins" master toggle; give tasks their own flag if the two ever
    need to be turned off independently.
    """
    from apps.messaging.models import AdminContact, NotificationSetting

    if not NotificationSetting.load().leave_alerts_enabled:
        return 0, 0

    contacts = AdminContact.objects.filter(is_active=True)
    subject = f"[Relay] Task blocked — {task.employee.name}"
    body = "\n".join([
        f"Employee: {task.employee.name}",
        f"Task:     {task.title}",
        f"Due:      {task.due_date:%b %d, %Y}",
        f"Location: {task.location.name if task.location else '—'}",
        f"Reason:   {task.blocked_reason or '—'}",
    ])
    sms_text = (
        f"RELAY: {task.employee.name} can't do \"{task.title}\" "
        f"(due {task.due_date:%b %d}). Reason: {task.blocked_reason or '—'}"
    )

    emails = [c.email for c in contacts if c.wants_email]
    if emails:
        try:
            send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, emails, fail_silently=False)
        except Exception as e:  # a mail outage must never break the employee's submit
            logger.error("Task blocked alert email failed (task=%s): %s", task.pk, e)
            emails = []

    texts = 0
    for contact in contacts:
        if contact.wants_sms and send_sms(contact.phone, sms_text):
            texts += 1

    logger.info("Task blocked alert: task=%s emails=%d texts=%d", task.pk, len(emails), texts)
    return len(emails), texts
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python manage.py test apps.tasks -v 2`
Expected: PASS, 9 tests.

- [ ] **Step 5: Commit**

```bash
git add apps/tasks/alerts.py apps/tasks/tests.py
git commit -m "feat: alert admin contacts when a task is marked can't-do"
```

---

### Task 4: The employee completion page

**Files:**
- Create: `apps/tasks/views.py`
- Create: `templates/tasks/task_page.html`
- Modify: `lms/urls.py`
- Modify: `apps/tasks/tests.py` (append a new test class)

**Interfaces:**
- Consumes: `task_from_token(token)`, `Task.Status`, `Task.Proof` from Task 1; `send_task_blocked_alert(task)` from Task 3.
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
        with patch("apps.tasks.views.send_task_blocked_alert") as alert:
            self.client.post(task.link_path, {"action": "blocked", "blocked_reason": "Closet locked"})
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.BLOCKED)
        self.assertEqual(task.blocked_reason, "Closet locked")
        alert.assert_called_once()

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

from .alerts import send_task_blocked_alert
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
                send_task_blocked_alert(task)

    return render(request, "tasks/task_page.html", {"task": task, "error": error})
```

A POST to an already-actioned task falls through to a plain re-render of the recorded outcome — a double tap or a re-opened link is harmless.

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
    .outcome { border-top:1px solid #E4DACB; margin-top:20px; padding-top:16px; }
  </style>
</head>
<body>
  <div class="card">
    <span class="label">Task for {{ task.employee.name }}</span>
    <h1>{{ task.title }}</h1>
    <div style="color:#9A8D7E;">Due {{ task.due_date|date:"D, M j" }}{% if task.location %} · {{ task.location.name }}{% endif %}</div>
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
        <p style="color:#9A8D7E;font-size:14px;">Nothing else to do here — your manager can see this.</p>
      </div>
    {% endif %}
  </div>
</body>
</html>
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `python manage.py test apps.tasks -v 2`
Expected: PASS, 18 tests.

- [ ] **Step 7: Check the page by hand**

Run: `python manage.py shell -c "from apps.tasks.models import Task; print(Task.objects.first().link_path if Task.objects.exists() else 'create a task in /admin first')"`

Start the server (`python manage.py runserver`), open the printed path, and confirm the page renders and both buttons work.

- [ ] **Step 8: Commit**

```bash
git add apps/tasks/views.py templates/tasks lms/urls.py apps/tasks/tests.py
git commit -m "feat: employee task completion page behind a signed link"
```

---

### Task 5: `generate_tasks` management command

**Files:**
- Create: `apps/tasks/management/__init__.py`
- Create: `apps/tasks/management/commands/__init__.py`
- Create: `apps/tasks/management/commands/generate_tasks.py`
- Modify: `apps/tasks/tests.py` (append a new test class)

**Interfaces:**
- Consumes: `Task`, `Task.Recurrence`, `Task.Status` from Task 1; `notify_task_assigned(task)` from Task 2.
- Produces: the command `python manage.py generate_tasks [--date YYYY-MM-DD]`.

- [ ] **Step 1: Write the failing tests**

Append to `apps/tasks/tests.py`:

```python
class GenerateTasksCommandTests(TestCase):
    def setUp(self):
        self.emp = Employee.objects.create(
            name="Ada", phone="+15550001111", employee_type=Employee.Type.PROVIDER,
        )
        self.today = timezone.localdate()
        self.tomorrow = self.today + timedelta(days=1)

    def run_command(self, target):
        from unittest.mock import patch

        from django.core.management import call_command

        with patch(
            "apps.tasks.management.commands.generate_tasks.notify_task_assigned"
        ) as notify:
            call_command("generate_tasks", "--date", target.isoformat())
        return notify

    def test_daily_head_creates_one_occurrence_and_one_sms(self):
        head = Task.objects.create(
            title="Open the clinic", employee=self.emp,
            due_date=self.today, recurrence=Task.Recurrence.DAILY,
        )
        notify = self.run_command(self.tomorrow)

        occurrences = head.occurrences.all()
        self.assertEqual(occurrences.count(), 1)
        self.assertEqual(occurrences[0].due_date, self.tomorrow)
        self.assertEqual(occurrences[0].title, "Open the clinic")
        self.assertEqual(occurrences[0].status, Task.Status.OPEN)
        self.assertEqual(occurrences[0].recurrence, Task.Recurrence.ONCE)
        self.assertEqual(notify.call_count, 1)

    def test_running_twice_is_idempotent(self):
        head = Task.objects.create(
            title="Open the clinic", employee=self.emp,
            due_date=self.today, recurrence=Task.Recurrence.DAILY,
        )
        self.run_command(self.tomorrow)
        notify = self.run_command(self.tomorrow)

        self.assertEqual(head.occurrences.count(), 1)
        self.assertEqual(notify.call_count, 0)

    def test_weekly_head_is_skipped_on_a_non_matching_weekday(self):
        head = Task.objects.create(
            title="Deep clean", employee=self.emp,
            due_date=self.today, recurrence=Task.Recurrence.WEEKLY,
        )
        self.run_command(self.tomorrow)
        self.assertEqual(head.occurrences.count(), 0)

        self.run_command(self.today + timedelta(days=7))
        self.assertEqual(head.occurrences.count(), 1)

    def test_one_off_tasks_are_never_cloned(self):
        head = Task.objects.create(
            title="One time thing", employee=self.emp, due_date=self.today,
        )
        self.run_command(self.tomorrow)
        self.assertEqual(head.occurrences.count(), 0)

    def test_inactive_employees_are_skipped(self):
        self.emp.is_active = False
        self.emp.save(update_fields=["is_active"])
        head = Task.objects.create(
            title="Open the clinic", employee=self.emp,
            due_date=self.today, recurrence=Task.Recurrence.DAILY,
        )
        self.run_command(self.tomorrow)
        self.assertEqual(head.occurrences.count(), 0)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python manage.py test apps.tasks.tests.GenerateTasksCommandTests -v 2`
Expected: FAIL — `CommandError: Unknown command: 'generate_tasks'`.

- [ ] **Step 3: Write the command**

Create `apps/tasks/management/__init__.py` and `apps/tasks/management/commands/__init__.py` as empty files.

Create `apps/tasks/management/commands/generate_tasks.py`:

```python
"""Create the next occurrence of every recurring task and text the assignee.

Run nightly from cron or an ECS scheduled task:
    python manage.py generate_tasks

Safe to re-run: occurrences are unique per (series, due_date), so a second run
for the same date creates nothing and texts nobody.
"""
import logging
from datetime import date, timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.messaging.notifications import notify_task_assigned
from apps.tasks.models import Task

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Create tomorrow's occurrences of recurring tasks and notify employees."

    def add_arguments(self, parser):
        parser.add_argument(
            "--date",
            dest="target",
            help="Target date as YYYY-MM-DD. Defaults to tomorrow.",
        )

    def handle(self, *args, **options):
        target = (
            date.fromisoformat(options["target"])
            if options.get("target")
            else timezone.localdate() + timedelta(days=1)
        )

        heads = (
            Task.objects.filter(series__isnull=True, employee__is_active=True)
            .exclude(recurrence=Task.Recurrence.ONCE)
            .select_related("employee")
        )

        created = 0
        for head in heads:
            if target <= head.due_date:
                continue
            if (head.recurrence == Task.Recurrence.WEEKLY
                    and target.weekday() != head.due_date.weekday()):
                continue

            occurrence, was_created = Task.objects.get_or_create(
                series=head,
                due_date=target,
                defaults={
                    "title": head.title,
                    "description": head.description,
                    "employee": head.employee,
                    "location": head.location,
                    "proof": head.proof,
                },
            )
            if was_created:
                notify_task_assigned(occurrence)
                created += 1

        logger.info("generate_tasks: created=%d target=%s", created, target)
        self.stdout.write(f"Created {created} task(s) for {target}.")
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python manage.py test apps.tasks -v 2`
Expected: PASS, 23 tests.

- [ ] **Step 5: Document the deploy hook**

Add to `docs/DEPLOY_RUNBOOK.md`, at the end of the file:

```markdown
## Recurring tasks

`generate_tasks` must run once a night or recurring tasks silently stop after
their first occurrence. Nothing in the app schedules it.

    python manage.py generate_tasks

Wire it to cron on singlebox, or an EventBridge-scheduled ECS task in
production. It is idempotent — a re-run for the same date is a no-op.
```

- [ ] **Step 6: Commit**

```bash
git add apps/tasks/management apps/tasks/tests.py docs/DEPLOY_RUNBOOK.md
git commit -m "feat: generate_tasks command for recurring task occurrences"
```

---

### Task 6: Manager dashboard — task list, form, and employee detail section

**Files:**
- Modify: `apps/dashboard/forms.py` (append `TaskForm`)
- Modify: `apps/dashboard/views.py` (append the four task views at the end)
- Modify: `apps/dashboard/urls.py`
- Create: `templates/dashboard/tasks.html`
- Create: `templates/dashboard/task_form.html`
- Modify: `templates/dashboard/employee_detail.html` (add a Tasks section before `{% endblock %}` at line 225)
- Modify: `templates/base.html` (add a nav link after the Shifts link, around line 868)
- Create: `apps/dashboard/test_tasks_dashboard.py`

**Interfaces:**
- Consumes: `Task` and its choice classes from Task 1; `notify_task_assigned` from Task 2.
- Produces: URL names `dashboard:tasks`, `dashboard:task_create`, `dashboard:task_edit`, `dashboard:task_delete`; `apps.dashboard.forms.TaskForm`.

- [ ] **Step 1: Write the failing tests**

Create `apps/dashboard/test_tasks_dashboard.py`:

```python
from datetime import timedelta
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
        Task.objects.create(title="Open one", employee=self.emp,
                            due_date=timezone.localdate())
        Task.objects.create(title="Finished one", employee=self.emp,
                            due_date=timezone.localdate(), status=Task.Status.DONE)
        r = self.client.get("/dashboard/tasks/", {"status": "DONE"})
        self.assertContains(r, "Finished one")
        self.assertNotContains(r, "Open one")

    def test_create_saves_the_task_and_texts_the_employee(self):
        with patch("apps.dashboard.views.notify_task_assigned") as notify:
            r = self.client.post("/dashboard/tasks/new/", {
                "title": "Restock room 3",
                "description": "",
                "employee": self.emp.id,
                "location": "",
                "due_date": (timezone.localdate() + timedelta(days=1)).isoformat(),
                "proof": Task.Proof.NOTE,
                "recurrence": "",
            })
        self.assertEqual(r.status_code, 302)
        task = Task.objects.get(title="Restock room 3")
        self.assertEqual(task.proof, Task.Proof.NOTE)
        notify.assert_called_once_with(task)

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

- [ ] **Step 3: Add the form**

Append to `apps/dashboard/forms.py`:

```python
class TaskForm(forms.ModelForm):
    """Create/edit an assigned task. Proof and recurrence are the manager's call."""

    class Meta:
        model = Task
        fields = ("title", "description", "employee", "location", "due_date",
                  "proof", "recurrence")
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "employee": forms.Select(attrs={"class": "form-control"}),
            "location": forms.Select(attrs={"class": "form-control"}),
            "due_date": forms.DateInput(attrs={"type": "date", "class": "form-control"}),
            "proof": forms.Select(attrs={"class": "form-control"}),
            "recurrence": forms.Select(attrs={"class": "form-control"}),
        }
        help_texts = {
            "proof": "What the employee must submit when marking this done.",
            "recurrence": "Repeats are generated nightly by the generate_tasks command.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(
            is_active=True
        ).order_by("name")
        self.fields["location"].required = False
        self.fields["description"].required = False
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
    form = TaskForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        task = form.save()
        logger.info("Task created: id=%s employee=%s", task.pk, task.employee.name)
        notify_task_assigned(task)
        messages.success(request, f"Task assigned to {task.employee.name}. SMS queued.")
        return redirect("dashboard:tasks")
    return render(request, "dashboard/task_form.html", {"form": form, "action": "Add"})


@login_required
def task_edit(request, pk):
    task = get_object_or_404(Task, pk=pk)
    form = TaskForm(request.POST or None, instance=task)
    if request.method == "POST" and form.is_valid():
        form.save()
        logger.info("Task updated: id=%s", task.pk)
        messages.success(request, "Task updated. No SMS sent — use Add to notify.")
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

Add these to the imports at the top of `apps/dashboard/views.py`:

```python
from apps.tasks.models import Task
from apps.messaging.notifications import notify_task_assigned
```

and add `TaskForm` to the existing `from .forms import ...` line.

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
        </td>
        <td>{{ task.employee.name }}</td>
        <td>{{ task.due_date|date:"M j" }}</td>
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
  <div class="section-label" style="margin-top:4px">the employee gets a text with a link to mark it done</div>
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
          <td style="color:#9A8D7E;">{{ task.due_date|date:"M j" }}</td>
          <td style="text-align:right;">
            {% if task.status == "DONE" %}<span style="color:#5F7A52;">Done</span>
            {% elif task.status == "BLOCKED" %}<span style="color:#C1440E;">Can't do</span>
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
Expected: PASS, 7 tests.

- [ ] **Step 12: Run the whole suite**

Run: `python manage.py test`
Expected: PASS, no regressions in the existing tests.

- [ ] **Step 13: Check the dashboard by hand**

Start `python manage.py runserver`, log in, and confirm: the Tasks nav link works, a task can be created, the filters work, the employee detail page shows the Tasks section, and delete asks for confirmation.

- [ ] **Step 14: Commit**

```bash
git add apps/dashboard templates/dashboard/tasks.html templates/dashboard/task_form.html templates/dashboard/employee_detail.html templates/base.html
git commit -m "feat: task management dashboard and per-employee task list"
```

---

### Task 7: Update the task tracker

**Files:**
- Modify: `TASKS.md`

- [ ] **Step 1: Record the shipped feature**

In `TASKS.md`, add to the `## Completed` list:

```markdown
- [x] **Employee tasks:** assign one-off and recurring tasks, SMS with a signed completion link, Done (with note/photo proof) or Can't-do (with reason), per-employee task list on the employee page
```

Add to the `## Backlog` list:

```markdown
- [ ] **Task completion over SMS:** let employees reply `DONE <code>` instead of opening the link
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
- Schedule `python manage.py generate_tasks` nightly (cron on singlebox, EventBridge → ECS task in production). Without it, recurring tasks stop after their first occurrence.
- Confirm the S3 bucket policy allows `media/` uploads from the ECS task role if photo proof is used.
