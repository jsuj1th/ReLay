# Employee Tasks — Design

**Date:** 2026-08-11
**Status:** Approved, ready for implementation plan

## Problem

Managers need to assign one-off and recurring work to employees, notify them by
SMS, and see completion status. Employees have no web login, so completion must
happen through an unauthenticated signed link — the same mechanism the public
schedule already uses.

## Scope

In scope: task CRUD on the dashboard, SMS with a completion link, Done / Can't-do
with optional proof, per-location tagging, daily/weekly recurrence via a
management command, and a per-employee task section on the employee detail page.

Out of scope: replying `DONE` over SMS, accept/in-progress states, task
reassignment, admin-authored custom proof prompts, task comments or threads.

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
    proof          = CharField(choices=Proof.choices,      default=Proof.NONE)
    recurrence     = CharField(choices=Recurrence.choices, default=Recurrence.ONCE, blank=True)
    series         = FK("self", on_delete=CASCADE, null=True, blank=True,
                        related_name="occurrences")
    status         = CharField(choices=Status.choices, default=Status.OPEN)
    completed_at   = DateTimeField(null=True, blank=True)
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
Generated occurrences carry `series=<head>`. This avoids a separate
template model and a second set of admin forms. The unique constraint on
`(series, due_date)` makes generation idempotent at the database level.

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

`GET /task/<token>/` renders title, description, due date, location, and the
employee's name, plus two actions:

- **Done** — submits `action=done`. If `task.proof == NOTE`, a non-empty
  `proof_note` is required. If `task.proof == PHOTO`, a `proof_photo` upload is
  required. Server-side validation; re-render the page with an error when
  missing. Sets `status=DONE` and `completed_at=now()`.
- **Can't do** — submits `action=blocked` with a required non-empty
  `blocked_reason`. Sets `status=BLOCKED`.

If `status != OPEN`, the page shows the recorded outcome (status, timestamp,
note or reason) instead of the buttons, and POSTs are rejected with the same
read-only render. This makes a double-tap or a re-opened link harmless.

The view is CSRF-protected via the normal Django form token; it is exempt from
`login_required`.

## SMS

Add to `apps/messaging/notifications.py`, following the `notify_shift_*` family:

```python
def notify_task_assigned(task, send_immediately=False):
    if task.due_date == timezone.localdate():
        send_immediately = True
    message = f"Task: {task.title} | due {task.due_date:%a, %b %d} | {link}"
    return queue_notification(
        employee=task.employee,
        notification_type=NotificationQueue.NotificationType.TASK_ASSIGNED,
        message_body=message,
        related_object_id=task.id,
        send_immediately=send_immediately,
    )
```

Requires a new `TASK_ASSIGNED` choice on
`apps.messaging.models.NotificationQueue.NotificationType` (migration).

The link is an absolute URL. Because notifications are also sent from a
management command with no `request`, build it from `settings.SITE_BASE_URL`
(new setting, defaulting to the existing local dev host) rather than
`request.build_absolute_uri`.

**Can't-do alerts.** When a task moves to `BLOCKED`, alert the active
`AdminContact` rows using the existing fan-out in
`apps/messaging/leave_alerts.py` — same email/SMS channel handling. Completion
raises no alert; it is visible on the dashboard.

`Task.save()` does not send SMS. Sending is explicit at the call sites (dashboard
create view, generation command) so tests and bulk edits stay quiet.

## Recurrence generation

`python manage.py generate_tasks [--date YYYY-MM-DD]`, default target date is
tomorrow.

For each series head (`recurrence != ""`, `series=None`) whose employee is
active:

1. Skip if the target date is not after the head's `due_date`.
2. Skip unless the cadence matches — `DAILY` always matches; `WEEKLY` matches
   when `target.weekday() == head.due_date.weekday()`.
3. `get_or_create` an occurrence for `(series=head, due_date=target)` copying
   title, description, employee, location, proof; status `OPEN`.
4. Call `notify_task_assigned` only for occurrences actually created.

The unique constraint plus `get_or_create` makes re-runs safe. No Celery beat
container is added; the command is wired to cron or an ECS scheduled task at
deploy time.

## Dashboard

Views and routes in `apps/dashboard` (`urls.py` + `views.py`), all
`@login_required`, matching the existing shift views:

| Route | Name | Purpose |
|---|---|---|
| `tasks/` | `dashboard:tasks` | list, filters for status / employee / location |
| `tasks/new/` | `dashboard:task_create` | create, sends SMS on save |
| `tasks/<pk>/edit/` | `dashboard:task_edit` | edit |
| `tasks/<pk>/delete/` | `dashboard:task_delete` | delete |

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

Uploads are validated by `ImageField` and capped by
`DATA_UPLOAD_MAX_MEMORY_SIZE`.

## Tests

`apps/tasks/tests.py`, Django `TestCase`, no new frameworks:

1. A valid token renders the task page; a tampered token returns 404.
2. `action=done` on a `proof=NONE` task sets `status=DONE` and `completed_at`.
3. `action=done` on a `proof=NOTE` task with an empty note is rejected and the
   task stays `OPEN`.
4. `action=blocked` with a reason sets `status=BLOCKED` and fans out to active
   admin contacts (assert the alert helper was called).
5. Posting to an already-`DONE` task does not change `completed_at`.
6. `generate_tasks` run twice for the same date creates exactly one occurrence
   and queues exactly one notification.
7. `generate_tasks` skips a `WEEKLY` head when the weekday does not match.

## Risks

- **Link leakage.** A forwarded link lets anyone mark the task done. Accepted:
  same trust model as the existing public schedule link, and the blast radius is
  one task. Upgrade path is a per-task stored token that can be revoked.
- **Series head deletion** cascades to its occurrences. Acceptable — deleting a
  recurring task should end the series — but it is destructive, so the delete
  view warns when occurrences exist.
- **No scheduler is provisioned by this work.** If `generate_tasks` is never
  wired to cron, recurring tasks silently stop after the head. Deploy step, not
  a code step; called out in the implementation plan.
