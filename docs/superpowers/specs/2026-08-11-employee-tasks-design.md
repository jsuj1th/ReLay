# Employee Tasks — Design

**Date:** 2026-08-11
**Status:** Approved, ready for implementation plan

## Problem

Managers need to assign one-off and recurring work to employees, notify them by
SMS, chase the ones that go past their deadline, and see completion status.
Employees have no web login, so completion must happen through an
unauthenticated signed link — the same mechanism the public schedule already
uses.

## Requirements

1. Any user with an admin dashboard login can create tasks.
2. Tasks are one-off or recurring (daily / weekly).
3. Every task has exactly one employee responsible for it.
4. Assignment sends a notification. SMS now; Teams or email may be added later.
5. A task still open past its deadline triggers a "pending" notification.
6. Some tasks keep notifying every 24 hours until they are done.
7. Recurring tasks notify at a predefined time of day.
8. A single assignment action can hand the same task to several employees.

## Scope

In scope: task CRUD on the dashboard, bulk assignment to multiple employees,
SMS on assignment and on overdue, per-task 24-hour nagging, Done / Can't-do with
optional proof, per-location tagging, recurrence via an hourly management
command, admin alerts for blocked and overdue tasks, and a per-employee task
section on the employee detail page.

Out of scope: replying `DONE` over SMS, accept/in-progress states, task
reassignment, admin-authored custom proof prompts, per-channel employee
notification preferences, bulk editing.

**No channel abstraction.** Every outbound message funnels through
`notify_task_assigned` and `notify_task_pending`. Adding Teams or email later is
a branch inside those two functions. A channel registry built for one channel is
speculative structure and is deliberately not built.

## Data model

New app `apps/tasks`, single model.

```python
class Task(models.Model):
    class Proof(models.TextChoices):
        NONE  = "NONE",  "No proof"
        NOTE  = "NOTE",  "Written note"
        PHOTO = "PHOTO", "Photo"

    class Recurrence(models.TextChoices):
        ONCE   = "",       "One-off"
        DAILY  = "DAILY",  "Daily"
        WEEKLY = "WEEKLY", "Weekly"

    class Status(models.TextChoices):
        OPEN    = "OPEN",    "Open"
        DONE    = "DONE",    "Done"
        BLOCKED = "BLOCKED", "Can't do"

    title          = CharField(max_length=200)
    description    = TextField(blank=True)
    employee       = FK("accounts.Employee", on_delete=CASCADE, related_name="tasks")
    location       = FK("locations.Location", on_delete=SET_NULL, null=True, blank=True)
    due_date       = DateField()
    due_time       = TimeField(null=True, blank=True)   # blank = end of day
    notify_time    = TimeField(default=time(8, 0))      # recurring: when it fires
    nag_until_done = BooleanField(default=False)
    proof          = CharField(choices=Proof.choices,      default=Proof.NONE)
    recurrence     = CharField(choices=Recurrence.choices, default=Recurrence.ONCE, blank=True)
    series         = FK("self", on_delete=CASCADE, null=True, blank=True,
                        related_name="occurrences")
    status              = CharField(choices=Status.choices, default=Status.OPEN)
    completed_at        = DateTimeField(null=True, blank=True)
    pending_notified_at = DateTimeField(null=True, blank=True)
    proof_note     = TextField(blank=True)
    proof_photo    = ImageField(upload_to="task_proof/", null=True, blank=True)
    blocked_reason = TextField(blank=True)
    created_at     = DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["due_date", "id"]
        constraints = [UniqueConstraint(fields=["series", "due_date"],
                                        name="uniq_occurrence_per_series_date")]
```

**Recurrence without a second model.** A task with `recurrence` set and
`series=None` is the *series head* — it is itself the first real assigned task.
Generated occurrences carry `series=<head>`. This avoids a separate template
model and a second set of admin forms. The unique constraint on
`(series, due_date)` makes generation idempotent at the database level, which is
what allows an hourly cron.

**Derived properties:**

```python
@property
def deadline(self):
    """Aware datetime the task is late after. No due_time means end of day."""

@property
def is_overdue(self):
    """OPEN and past its deadline."""
```

`pending_notified_at` is dedicated to overdue reminders. It stays null until the
first pending notification, which is what distinguishes "first time late" (alert
the admins) from "still late" (nag the employee only).

Migrations live in `apps/tasks/migrations/`.

## Employee link

Reuse the signed-token pattern from `public_schedule_path` in
`apps/dashboard/views.py:1184` — no token table, no employee login.

```python
TASK_SALT = "task-link"
token = signing.dumps(task.pk, salt=TASK_SALT)          # -> /task/<token>/
pk    = signing.loads(token, salt=TASK_SALT, max_age=60 * 60 * 24 * 30)
```

Route registered in `lms/urls.py` next to `schedule/<str:token>/`:

```python
path("task/<str:token>/", task_page, name="task_page"),
```

A `BadSignature` or `SignatureExpired` returns 404. A 30-day max age bounds the
link's lifetime; recurring occurrences each get their own link.

## Completion page

`GET /task/<token>/` renders title, description, deadline, location, and the
employee's name, plus two actions:

- **Done** — submits `action=done`. If `task.proof == NOTE`, a non-empty
  `proof_note` is required. If `task.proof == PHOTO`, a `proof_photo` upload is
  required. Server-side validation; re-render the page with an error when
  missing. Sets `status=DONE` and `completed_at=now()`.
- **Can't do** — submits `action=blocked` with a required non-empty
  `blocked_reason`. Sets `status=BLOCKED`.

If `status != OPEN`, the page shows the recorded outcome instead of the buttons,
and POSTs are rejected with the same read-only render. A double-tap or a
re-opened link is harmless.

Both terminal states stop all further notification: the pending sweep only looks
at `OPEN` tasks.

## Notifications

Added to `apps/messaging/notifications.py`, following the `notify_shift_*`
family and using the existing `queue_notification` pipeline:

```python
def notify_task_assigned(task, send_immediately=False)
def notify_task_pending(task)
```

Both require new choices on
`apps.messaging.models.NotificationQueue.NotificationType`: `TASK_ASSIGNED` and
`TASK_PENDING`.

**Timing.** One-off tasks text on save, from the dashboard view — the employee
gets lead time to plan. Recurring occurrences are created *and* texted at
`notify_time` on their due date. Consequence: a recurring occurrence does not
exist as a row until its notify time, so the dashboard shows the series head
rather than tomorrow's copy. Acceptable for now; a look-ahead is a later change.

**Pending.** A task that is `OPEN` past its `deadline` gets a pending text.
Without `nag_until_done` that is the only one. With it, one every 24 hours until
the task leaves `OPEN`. `pending_notified_at` gates both, which is what makes an
hourly cron safe.

Links are absolute URLs. Because notifications are also sent from a management
command with no `request`, they are built from `settings.SITE_BASE_URL` (new
setting) rather than `request.build_absolute_uri`.

`Task.save()` never sends. Sending is explicit at the call sites — the dashboard
create view and the hourly command — so tests and bulk edits stay quiet.

## Admin alerts

`apps/tasks/alerts.py` exposes `send_task_admin_alert(task, event)` where
`event` is `"blocked"` or `"pending"`. It fans out to active `AdminContact` rows
on each contact's chosen channel, reusing the email/SMS handling from
`apps/messaging/leave_alerts.py`.

- **Blocked** — fires when the employee reports they can't do the task.
- **Pending** — fires on the *first* pending notification only, never on
  subsequent 24-hour nags. A nagging task would otherwise spam the manager every
  day it stays open.

Completion raises no admin alert; it is visible on the dashboard.

## Hourly command

`python manage.py run_tasks [--now YYYY-MM-DDTHH:MM]`, run hourly from cron or
an EventBridge-scheduled ECS task. One command, two passes:

**Pass 1 — generate and notify recurring occurrences.** For each series head
whose employee is active: if the cadence matches today (`DAILY` always;
`WEEKLY` when `today.weekday() == head.due_date.weekday()`), today is after the
head's own `due_date`, and the current local time is at or past
`head.notify_time`, `get_or_create` an occurrence for `(series=head,
due_date=today)` copying title, description, employee, location, due_time,
notify_time, nag_until_done and proof. Send `notify_task_assigned` only for
occurrences actually created.

**Pass 2 — pending reminders.** For each `OPEN` task past its `deadline`: if
`pending_notified_at` is null, send `notify_task_pending`, stamp
`pending_notified_at`, and fire the admin `"pending"` alert. Otherwise, if
`nag_until_done` and at least 24 hours have elapsed, send
`notify_task_pending` and re-stamp. Otherwise skip.

The unique constraint plus `pending_notified_at` makes re-runs no-ops. No Celery
beat container is added.

## Dashboard

Views and routes in `apps/dashboard` (`urls.py` + `views.py`), all
`@login_required` — which satisfies requirement 1: any admin login can assign.

| Route | Name | Purpose |
|---|---|---|
| `tasks/` | `dashboard:tasks` | list, filters for status / employee / location |
| `tasks/new/` | `dashboard:task_create` | create, bulk-assignable, sends SMS on save |
| `tasks/<pk>/edit/` | `dashboard:task_edit` | edit a single task |
| `tasks/<pk>/delete/` | `dashboard:task_delete` | delete |

**Bulk assignment.** The create form's employee field is a
`ModelMultipleChoiceField`; the view loops and creates one independent task per
selected employee, texting each. The edit form stays single-employee — bulk
editing is a separate feature and is out of scope.

Templates: `templates/dashboard/tasks.html` and
`templates/dashboard/task_form.html`, following `shifts.html` /
`shift_form.html` structure and the existing design system.

The employee detail page (`templates/dashboard/employee_detail.html`) gains a
Tasks section listing that employee's open tasks and recent completions, with a
link through to the filtered task list.

Navigation: a Tasks entry in `templates/base.html` beside Shifts.

Register `Task` in a new `apps/tasks/admin.py`.

## Media storage for photo proof

Production (`lms/settings/production.py`) configures S3 for **static files
only**; there is no `MEDIA_ROOT` or media storage backend. Photo proof requires:

- `MEDIA_URL` / `MEDIA_ROOT` in `lms/settings/base.py`, served in local dev.
- An S3 media backend in `production.py` (`STORAGES["default"]`) with its own
  prefix. `singlebox.py` already sets a local-disk default.

`Pillow` is already in `requirements.txt`, so `ImageField` needs no new
dependency.

## Tests

`apps/tasks/tests.py` and `apps/dashboard/test_tasks_dashboard.py`, Django
`TestCase`, no new frameworks:

1. A valid token renders the task page; a tampered token returns 404.
2. `action=done` on a `proof=NONE` task sets `status=DONE` and `completed_at`.
3. `action=done` on a `proof=NOTE` task with an empty note is rejected and the
   task stays `OPEN`.
4. `action=blocked` with a reason sets `status=BLOCKED` and alerts admins.
5. Posting to an already-`DONE` task does not change `completed_at`.
6. `deadline` respects `due_time` and falls back to end of day without it.
7. `run_tasks` creates a recurring occurrence only once its `notify_time` has
   passed, and creates exactly one across two runs in the same hour.
8. `run_tasks` skips a `WEEKLY` head when the weekday does not match.
9. A task past its deadline gets one pending text and one admin alert; a second
   run sends neither.
10. A `nag_until_done` task re-notifies after 24 hours but not before, and the
    admin is alerted only on the first pending.
11. A `DONE` task past its deadline is never chased.
12. Bulk assignment to three employees creates three tasks and three texts.

## Risks

- **Link leakage.** A forwarded link lets anyone mark the task done. Accepted:
  same trust model as the existing public schedule link, and the blast radius is
  one task. Upgrade path is a per-task stored token that can be revoked.
- **Series head deletion** cascades to its occurrences. Acceptable — deleting a
  recurring task should end the series — but it is destructive, so the delete
  view warns when occurrences exist.
- **No scheduler is provisioned by this work.** If `run_tasks` is never wired to
  cron, recurring tasks never generate and nothing is ever chased. Deploy step,
  not a code step; called out in the implementation plan.
- **SMS volume.** A `nag_until_done` task texts daily forever until someone acts
  on it. There is no cap. Deliberate — that is what the flag is for — but it is
  real money, so the flag defaults off.
