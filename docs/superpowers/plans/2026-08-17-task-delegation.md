# Task Delegation Implementation Plan (Plan B)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A manager can hand a task to someone else, split it across a team, and subscribe anyone to its outcome — with the previous holder's link dying the moment the task moves.

**Architecture:** Three new rows and three new `Task` fields, no new subsystem. `Task.link_version` joins the signed token payload so a transfer invalidates every link already texted. `TaskAssignment` is an append-only trail; `Task.employee` stays the single answer to "who has it now", so no existing query changes. `Task.location` (FK) becomes `Task.locations` (M2M) with a data migration, because a split can span sites. `Task.parent` is a second self-FK, deliberately distinct from `series` — `series` means "generated copy of a recurring task", `parent` means "part of a bigger task". Watcher delivery reuses `send_task_admin_alert` by giving it a recipient source, not a new notification path.

**Tech Stack:** Django 5 (`django.core.signing`, stock `django.contrib.auth`), SQLite, plain `django.test.TestCase`, server-rendered templates, Bootstrap Icons.

**Spec:** `docs/superpowers/specs/2026-08-13-roles-delegation-design.md` (sections "Task links carry a version", "The trail is an append-only table", "Multi-location", "Subtasks are one level deep", "Watchers subscribe per task"; build order items 2-4)

## Global Constraints

- Run the whole suite with `./venv/bin/python manage.py test` from `/Users/sujithjulakanti/Desktop/LMS`. It must stay green. **260 tests pass today** — that is the baseline every task adds to.
- Tests are plain `django.test.TestCase` with data built in `setUp`. No pytest, no factories, no fixtures.
- `Task.employee` remains the current assignee. `TaskAssignment` is history and must never become the source of truth for "who has it now" — no existing query may change to read it.
- **Links texted before this deploys stop working.** `task_from_token` accepts the two-element payload `[pk, link_version]` **only**. Honouring a bare-integer payload too would leave a permanent hole through which a pre-transfer link survives a transfer. This is intended; the Resend SMS button covers it.
- One level of subtasks. A task with a `parent` can never itself be split.
- The parent's close is never automatic. The last subtask closing texts the manager; her confirmation closes the parent.
- Follow existing view style in `apps/dashboard/views.py`: `@login_required`, `messages.success/error`, `logger.info` on writes, `redirect("dashboard:<name>")` after POST, `JsonResponse({"error": "Method not allowed"}, status=405)` for a GET on a POST-only view.
- Follow existing template style: the Relay palette (`#F1EADD` panel, `#E4DACB` border, `#8A3A2E` brand, `#9A8D7E` muted, `#C1440E` destructive), `'Spectral',serif` headings, `'IBM Plex Mono',monospace` labels, inline styles — these templates do not use utility classes beyond `relay-btn`, `page-title`, `section-label`.
- Every new model gets a generated migration (`makemigrations <app>`), never a hand-written one — except Task 4's data migration, whose body is given verbatim.

---

### Task 1: Versioned task links

**Files:**
- Modify: `apps/tasks/models.py` (the `Task` field block after `nag_until_done`, the `token` property at ~line 111, and `task_from_token` at ~line 123)
- Create: `apps/tasks/migrations/0004_task_link_version.py` (generated)
- Test: `apps/tasks/tests.py` (append a new `TestCase` class at the end)

**Interfaces:**
- Consumes: nothing.
- Produces: `Task.link_version` — `PositiveIntegerField(default=1)`. `Task.token` is now `signing.dumps([pk, link_version], salt=TASK_SALT)`. `task_from_token(token)` returns the `Task` only when the payload's version still matches the row's `link_version`; otherwise `None`. Task 3 increments `link_version` to kill old links.

- [ ] **Step 1: Write the failing test**

Append to `apps/tasks/tests.py`:

```python
class VersionedLinkTests(TestCase):
    """A task's link is only good for as long as that task has not moved."""

    def setUp(self):
        self.emp = Employee.objects.create(
            name="Ada", phone="+15550001111",
            employee_type=Employee.Type.PROVIDER,
        )
        self.task = Task.objects.create(
            title="Restock room 3", employee=self.emp,
            due_date=timezone.localdate(),
        )

    def test_a_new_task_starts_at_version_one(self):
        self.assertEqual(self.task.link_version, 1)

    def test_token_round_trips_while_the_version_holds(self):
        self.assertEqual(task_from_token(self.task.token), self.task)

    def test_bumping_the_version_kills_the_old_token(self):
        old_token = self.task.token
        self.task.link_version += 1
        self.task.save(update_fields=["link_version"])
        self.assertIsNone(task_from_token(old_token))

    def test_the_token_issued_after_a_bump_works(self):
        self.task.link_version += 1
        self.task.save(update_fields=["link_version"])
        self.assertEqual(task_from_token(self.task.token), self.task)

    def test_a_bare_integer_payload_is_refused(self):
        """The old pre-versioning link format must not be honoured — see the
        spec: accepting it would let a pre-transfer link outlive the transfer."""
        from django.core import signing

        from apps.tasks.models import TASK_SALT

        legacy = signing.dumps(self.task.pk, salt=TASK_SALT)
        self.assertIsNone(task_from_token(legacy))
```

Check the imports at the top of `apps/tasks/tests.py`. It already imports `Task` and `task_from_token` from `apps.tasks.models` (line 7); confirm `Employee` and `timezone` are imported there too, and add whichever is missing:

```python
from django.utils import timezone

from apps.accounts.models import Employee
```

- [ ] **Step 2: Run test to verify it fails**

Run: `./venv/bin/python manage.py test apps.tasks.tests.VersionedLinkTests -v 2`
Expected: FAIL — `AttributeError`/`FieldError` on `link_version`.

- [ ] **Step 3: Add the field**

In `apps/tasks/models.py`, add to `Task` directly after `nag_until_done`:

```python
    # Joins the signed link payload. Transfer bumps it, and every link already
    # texted stops verifying — the previous assignee cannot mark work done that
    # is no longer theirs.
    link_version = models.PositiveIntegerField(
        default=1,
        help_text="Bumped on transfer to invalidate links already sent.",
    )
```

- [ ] **Step 4: Version the token and the resolver**

In `apps/tasks/models.py`, replace the `token` property:

```python
    @property
    def token(self):
        return signing.dumps([self.pk, self.link_version], salt=TASK_SALT)
```

and replace `task_from_token` entirely:

```python
def task_from_token(token):
    """Resolve a signed link token to its Task, or None if invalid, expired,
    gone, or superseded by a transfer.

    The payload is [pk, link_version]. A bare-integer payload — the format used
    before transfers existed — is refused outright: it is indistinguishable
    from a legitimately versioned link, so honouring it would let a link issued
    before a transfer keep working after one.
    """
    try:
        payload = signing.loads(token, salt=TASK_SALT, max_age=LINK_MAX_AGE)
    except signing.BadSignature:
        logger.info("Rejected task link: bad or expired signature")
        return None
    if not isinstance(payload, list) or len(payload) != 2:
        logger.info("Rejected task link: unversioned payload")
        return None
    pk, version = payload
    task = Task.objects.filter(pk=pk).select_related("employee", "location").first()
    if task is None or task.link_version != version:
        logger.info("Rejected task link: task=%s superseded or gone", pk)
        return None
    return task
```

- [ ] **Step 5: Generate and apply the migration**

Run: `./venv/bin/python manage.py makemigrations tasks`
Expected: `apps/tasks/migrations/0004_task_link_version.py — Add field link_version to task`

Run: `./venv/bin/python manage.py migrate`
Expected: `Applying tasks.0004_task_link_version... OK`

- [ ] **Step 6: Run the tests**

Run: `./venv/bin/python manage.py test apps.tasks -v 2`
Expected: PASS — the 5 new tests plus every pre-existing tasks test. The existing token tests assert round-tripping and that `link_url` contains `task.token`; both still hold, because they read `task.token` rather than a hard-coded string.

Run: `./venv/bin/python manage.py test`
Expected: OK.

- [ ] **Step 7: Commit**

```bash
git add apps/tasks/models.py apps/tasks/migrations/0004_task_link_version.py apps/tasks/tests.py
git commit -m "feat: task links carry a version so they can be invalidated"
```

---

### Task 2: The assignment trail

**Files:**
- Modify: `apps/tasks/models.py` (add `created_by` to `Task`; append the `TaskAssignment` model at the end of the file)
- Modify: `apps/dashboard/views.py` (`task_create`, ~line 1440 — record the first trail row and the creator)
- Create: `apps/tasks/migrations/0005_task_created_by_taskassignment.py` (generated)
- Test: `apps/tasks/tests.py` (append a new `TestCase` class at the end)

**Interfaces:**
- Consumes: nothing from Task 1.
- Produces:
  - `Task.created_by` — `ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="tasks_created")`. Task 5 texts this person when a parent closes.
  - `TaskAssignment` — fields `task` (FK, `related_name="assignments"`, CASCADE), `employee` (FK to `accounts.Employee`, CASCADE), `assigned_by` (FK to User, null, blank, SET_NULL), `assigned_at` (auto_now_add), `reason` (TextField, blank). `Meta.ordering = ["assigned_at", "id"]`. Task 3 appends a row per transfer and renders the trail.

- [ ] **Step 1: Write the failing test**

Append to `apps/tasks/tests.py`:

```python
class AssignmentTrailTests(TestCase):
    """Who held this task, and who moved it — kept as rows, never overwritten."""

    def setUp(self):
        from django.contrib.auth.models import User

        from apps.tasks.models import TaskAssignment

        self.TaskAssignment = TaskAssignment
        self.boss = User.objects.create_user(username="priya", password="pw")
        self.ada = Employee.objects.create(
            name="Ada", phone="+15550001111",
            employee_type=Employee.Type.PROVIDER,
        )
        self.task = Task.objects.create(
            title="Restock room 3", employee=self.ada,
            due_date=timezone.localdate(),
        )

    def test_a_task_starts_with_no_creator_recorded(self):
        self.assertIsNone(self.task.created_by)

    def test_a_trail_row_records_who_moved_it_and_why(self):
        row = self.TaskAssignment.objects.create(
            task=self.task, employee=self.ada,
            assigned_by=self.boss, reason="initial assignment",
        )
        self.assertEqual(self.task.assignments.count(), 1)
        self.assertEqual(row.employee, self.ada)
        self.assertEqual(row.assigned_by, self.boss)
        self.assertIsNotNone(row.assigned_at)

    def test_removing_the_actor_keeps_the_row(self):
        """A manager leaving must not erase the task's history."""
        self.TaskAssignment.objects.create(
            task=self.task, employee=self.ada, assigned_by=self.boss,
        )
        self.boss.delete()
        row = self.task.assignments.get()
        self.assertIsNone(row.assigned_by)
        self.assertEqual(row.employee, self.ada)

    def test_the_trail_reads_oldest_first(self):
        bob = Employee.objects.create(
            name="Bob", phone="+15550002222",
            employee_type=Employee.Type.PROVIDER,
        )
        self.TaskAssignment.objects.create(task=self.task, employee=self.ada)
        self.TaskAssignment.objects.create(task=self.task, employee=bob)
        self.assertEqual(
            [r.employee for r in self.task.assignments.all()], [self.ada, bob],
        )


class TaskCreationRecordsTheTrailTests(TestCase):
    """Assigning through the dashboard opens the trail and names the creator."""

    def setUp(self):
        from django.contrib.auth.models import User
        from django.test import Client

        self.client = Client()
        self.boss = User.objects.create_user(username="priya", password="pw")
        self.client.force_login(self.boss)
        self.ada = Employee.objects.create(
            name="Ada", phone="+15550001111",
            employee_type=Employee.Type.PROVIDER,
        )

    def test_assigning_records_the_creator_and_the_first_trail_row(self):
        self.client.post("/dashboard/tasks/new/", {
            "title": "Restock room 3",
            "description": "",
            "employees": [self.ada.pk],
            "due_date": (timezone.localdate() + timedelta(days=1)).isoformat(),
            "due_time": "",
            "notify_time": "09:00",
            "recurrence": "",
        })
        task = Task.objects.get(title="Restock room 3")
        self.assertEqual(task.created_by, self.boss)
        row = task.assignments.get()
        self.assertEqual(row.employee, self.ada)
        self.assertEqual(row.assigned_by, self.boss)
```

`timedelta` is needed by the second class — confirm `from datetime import timedelta` is at the top of `apps/tasks/tests.py` and add it if not.

- [ ] **Step 2: Run test to verify it fails**

Run: `./venv/bin/python manage.py test apps.tasks.tests.AssignmentTrailTests apps.tasks.tests.TaskCreationRecordsTheTrailTests -v 2`
Expected: FAIL — `ImportError: cannot import name 'TaskAssignment'`.

- [ ] **Step 3: Add the field and the model**

In `apps/tasks/models.py`, add the import at the top beside the existing Django imports:

```python
from django.conf import settings
```

(`settings` may already be imported for `SITE_BASE_URL` — check before adding a duplicate line.)

Add to `Task`, directly after `link_version`:

```python
    # Who asked for the work. They are told when it lands, which matters most
    # for a task that gets split and finished by other people.
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tasks_created",
    )
```

Append at the end of `apps/tasks/models.py`:

```python
class TaskAssignment(models.Model):
    """Append-only record of who has held this task.

    One row when the task is created, one per transfer. `Task.employee` stays
    the answer to "who has it now" — this table is history, never the source of
    truth, so no existing query has to learn about it.
    """

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="assignments")
    employee = models.ForeignKey(
        "accounts.Employee", on_delete=models.CASCADE, related_name="task_assignments",
    )
    # SET_NULL: a manager leaving must not erase the task's history.
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="task_assignments_made",
    )
    assigned_at = models.DateTimeField(auto_now_add=True)
    reason = models.TextField(blank=True)

    class Meta:
        ordering = ["assigned_at", "id"]

    def __str__(self):
        return f"{self.task_id} → {self.employee.name} ({self.assigned_at:%Y-%m-%d})"
```

- [ ] **Step 4: Open the trail when a task is assigned**

In `apps/dashboard/views.py`, inside `task_create`, replace the creation block:

```python
        for employee in employees:
            # Location follows the person, so a batch across sites stays correct.
            task = Task.objects.create(
                employee=employee,
                location=form.location_for.get(employee.pk),
                **fields,
            )
            logger.info("Task created: id=%s employee=%s", task.pk, employee.name)
            notify_task_assigned(task)
```

with:

```python
        for employee in employees:
            # Location follows the person, so a batch across sites stays correct.
            task = Task.objects.create(
                employee=employee,
                location=form.location_for.get(employee.pk),
                created_by=request.user,
                **fields,
            )
            # Row one of the trail: every later transfer appends to this.
            TaskAssignment.objects.create(
                task=task, employee=employee, assigned_by=request.user,
                reason="initial assignment",
            )
            logger.info("Task created: id=%s employee=%s", task.pk, employee.name)
            notify_task_assigned(task)
```

and extend the existing tasks import at the top of the file:

```python
from apps.tasks.models import Task, TaskAssignment
```

- [ ] **Step 5: Generate and apply the migration**

Run: `./venv/bin/python manage.py makemigrations tasks`
Expected: `Add field created_by to task`, `Create model TaskAssignment`

Run: `./venv/bin/python manage.py migrate`
Expected: `Applying tasks.0005_... OK`

- [ ] **Step 6: Run the tests**

Run: `./venv/bin/python manage.py test apps.tasks apps.dashboard -v 2`
Expected: PASS.

Run: `./venv/bin/python manage.py test`
Expected: OK.

- [ ] **Step 7: Commit**

```bash
git add apps/tasks/models.py apps/tasks/migrations/ apps/dashboard/views.py apps/tasks/tests.py
git commit -m "feat: append-only trail of who has held each task"
```

---

### Task 3: Transfer a task

**Files:**
- Modify: `apps/dashboard/views.py` (append `task_transfer`), `apps/dashboard/urls.py` (one route), `apps/dashboard/views.py`'s `task_detail` (prefetch the trail), `apps/messaging/notifications.py` (append `notify_task_taken_away`)
- Modify: `templates/dashboard/task_detail.html` (Transfer button + trail panel)
- Create: `templates/dashboard/task_transfer.html`
- Test: `apps/dashboard/test_task_transfer.py`

**Interfaces:**
- Consumes: `Task.link_version` (Task 1), `TaskAssignment` (Task 2).
- Produces: URL name `dashboard:task_transfer` (`/dashboard/tasks/<pk>/transfer/`). `notify_task_taken_away(task, employee)` — texts a named employee that a task moved off them; returns the queued notification.

- [ ] **Step 1: Write the failing test**

Create `apps/dashboard/test_task_transfer.py`:

```python
"""Handing a task to someone else: the trail grows, the old link dies, and
both people are told."""
from datetime import timedelta

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.utils import timezone

from apps.accounts.models import Employee
from apps.messaging.models import NotificationQueue
from apps.tasks.models import Task, TaskAssignment, task_from_token


class TaskTransferTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.boss = User.objects.create_user(username="priya", password="pw")
        self.client.force_login(self.boss)
        self.ada = Employee.objects.create(
            name="Ada", phone="+15550001111",
            employee_type=Employee.Type.PROVIDER,
        )
        self.bob = Employee.objects.create(
            name="Bob", phone="+15550002222",
            employee_type=Employee.Type.PROVIDER,
        )
        self.task = Task.objects.create(
            title="Restock room 3", employee=self.ada,
            due_date=timezone.localdate() + timedelta(days=1),
        )

    def _transfer(self, to, reason="covering her shift"):
        return self.client.post(f"/dashboard/tasks/{self.task.pk}/transfer/", {
            "employee": to.pk, "reason": reason,
        })

    def test_transfer_moves_the_task(self):
        response = self._transfer(self.bob)
        self.assertRedirects(response, f"/dashboard/tasks/{self.task.pk}/")
        self.task.refresh_from_db()
        self.assertEqual(self.task.employee, self.bob)

    def test_the_old_link_stops_working_and_the_new_one_works(self):
        old_token = self.task.token
        self._transfer(self.bob)
        self.task.refresh_from_db()
        self.assertIsNone(task_from_token(old_token))
        self.assertEqual(task_from_token(self.task.token), self.task)
        self.assertEqual(self.client.get(f"/task/{old_token}/").status_code, 404)

    def test_a_trail_row_is_appended_with_the_actor_and_reason(self):
        self._transfer(self.bob, reason="covering her shift")
        row = TaskAssignment.objects.filter(task=self.task).order_by("-id").first()
        self.assertEqual(row.employee, self.bob)
        self.assertEqual(row.assigned_by, self.boss)
        self.assertEqual(row.reason, "covering her shift")

    def test_both_people_are_texted(self):
        self._transfer(self.bob)
        to_bob = NotificationQueue.objects.filter(employee=self.bob)
        to_ada = NotificationQueue.objects.filter(employee=self.ada)
        self.assertTrue(to_bob.exists())
        self.assertTrue(to_ada.exists())
        self.assertIn("no longer", to_ada.first().message_body.lower())

    def test_transferring_to_the_current_assignee_is_refused(self):
        response = self._transfer(self.ada)
        self.assertEqual(response.status_code, 200)   # form redisplayed
        self.task.refresh_from_db()
        self.assertEqual(self.task.employee, self.ada)
        self.assertEqual(self.task.link_version, 1)

    def test_a_finished_task_cannot_be_transferred(self):
        self.task.status = Task.Status.DONE
        self.task.save(update_fields=["status"])
        response = self._transfer(self.bob)
        self.assertRedirects(response, f"/dashboard/tasks/{self.task.pk}/")
        self.task.refresh_from_db()
        self.assertEqual(self.task.employee, self.ada)

    def test_the_detail_page_renders_the_trail_in_order(self):
        TaskAssignment.objects.create(task=self.task, employee=self.ada)
        self._transfer(self.bob)
        body = self.client.get(f"/dashboard/tasks/{self.task.pk}/").content.decode()
        self.assertLess(body.index("Ada"), body.index("Bob"))

    def test_transfer_requires_login(self):
        self.client.logout()
        response = self.client.get(f"/dashboard/tasks/{self.task.pk}/transfer/")
        self.assertIn("/dashboard/login/", response.url)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `./venv/bin/python manage.py test apps.dashboard.test_task_transfer -v 2`
Expected: FAIL — 404 on `/dashboard/tasks/<pk>/transfer/`.

- [ ] **Step 3: Write the "no longer yours" notification**

Append to `apps/messaging/notifications.py`:

```python
def notify_task_taken_away(task, employee):
    """Tell the previous holder their task moved. Their link is already dead —
    without this text the next thing that happens is a confused phone call."""
    message = (
        f"Update: \"{task.title}\" (due {_task_deadline_label(task)}) is no "
        f"longer yours — it has been reassigned. Your old link will not work."
    )

    return queue_notification(
        employee=employee,
        notification_type=NotificationQueue.NotificationType.TASK_ASSIGNED,
        message_body=message,
        related_object_id=task.id,
        send_immediately=True,
    )
```

- [ ] **Step 4: Write the view**

Append to `apps/dashboard/views.py`:

```python
@login_required
def task_transfer(request, pk):
    """Hand a task to someone else. Bumping link_version is what makes this
    safe: every link already texted stops verifying the moment it moves."""
    task = get_object_or_404(Task.objects.select_related("employee"), pk=pk)
    roster = Employee.objects.filter(is_active=True).order_by("name")

    if task.status != Task.Status.OPEN:
        messages.error(request, "Only an open task can be transferred.")
        return redirect("dashboard:task_detail", pk=task.pk)

    error = None
    if request.method == "POST":
        target = roster.filter(pk=request.POST.get("employee") or 0).first()
        reason = (request.POST.get("reason") or "").strip()
        if target is None:
            error = "Pick who takes this on."
        elif target.pk == task.employee_id:
            error = f"{target.name} already has this task."
        else:
            previous = task.employee
            task.employee = target
            task.link_version += 1          # kills every link already sent
            task.save(update_fields=["employee", "link_version"])
            TaskAssignment.objects.create(
                task=task, employee=target, assigned_by=request.user, reason=reason,
            )
            notify_task_assigned(task)              # new holder, fresh link
            notify_task_taken_away(task, previous)  # old holder, dead link
            logger.info(
                "Task transferred: id=%s from=%s to=%s by=%s",
                task.pk, previous.name, target.name, request.user,
            )
            messages.success(
                request, f"Task moved to {target.name}. Both have been texted.",
            )
            return redirect("dashboard:task_detail", pk=task.pk)

    return render(request, "dashboard/task_transfer.html", {
        "task": task, "roster": roster, "error": error,
    })
```

Extend the notifications import at the top of `apps/dashboard/views.py`:

```python
from apps.messaging.notifications import notify_task_assigned, notify_task_taken_away
```

- [ ] **Step 5: Prefetch the trail on the detail page**

In `apps/dashboard/views.py`, in `task_detail`, replace the `get_object_or_404` call and the context:

```python
    task = get_object_or_404(
        Task.objects.select_related("employee", "location"), pk=pk
    )
    return render(request, "dashboard/task_detail.html", {
        "task": task,
        "repeats": task.occurrences.select_related("employee").order_by("due_date")[:20],
    })
```

with:

```python
    task = get_object_or_404(
        Task.objects.select_related("employee", "location"), pk=pk
    )
    return render(request, "dashboard/task_detail.html", {
        "task": task,
        "repeats": task.occurrences.select_related("employee").order_by("due_date")[:20],
        "trail": task.assignments.select_related("employee", "assigned_by"),
    })
```

- [ ] **Step 6: Add the route**

In `apps/dashboard/urls.py`, add beside the other `tasks/<int:pk>/` routes:

```python
    path("tasks/<int:pk>/transfer/", views.task_transfer, name="task_transfer"),
```

- [ ] **Step 7: Write the transfer template**

Create `templates/dashboard/task_transfer.html`:

```html
{% extends "base.html" %}
{% block title %}Transfer — {{ task.title }} — Relay{% endblock %}

{% block content %}
<div class="d-flex align-items-center mb-4" style="gap:12px;">
  <a href="{% url 'dashboard:task_detail' task.pk %}" class="relay-btn"
     style="font-family:'IBM Plex Mono',monospace;font-size:14px;padding:7px 14px;">← Back</a>
  <div>
    <h2 class="page-title" style="margin-bottom:2px;">Transfer task</h2>
    <span class="section-label">{{ task.title }} · currently {{ task.employee.name }}</span>
  </div>
</div>

{% if error %}
<div style="background:#F6E3DE;border:1px solid #E0BFB6;color:#8A3A2E;padding:10px 14px;margin-bottom:14px;font-family:'IBM Plex Sans',sans-serif;font-size:14px;">{{ error }}</div>
{% endif %}

<form method="post" style="max-width:520px;background:#F1EADD;border:1px solid #E4DACB;padding:20px 24px;">
  {% csrf_token %}
  <p>
    <label for="id_employee">Hand it to</label>
    <select name="employee" id="id_employee" class="form-control" required>
      <option value="">— pick a person —</option>
      {% for emp in roster %}
      {% if emp.pk != task.employee_id %}
      <option value="{{ emp.pk }}">{{ emp.name }} · {{ emp.get_employee_type_display }}</option>
      {% endif %}
      {% endfor %}
    </select>
  </p>
  <p>
    <label for="id_reason">Reason (optional)</label>
    <input type="text" name="reason" id="id_reason" class="form-control"
           placeholder="e.g. covering her shift">
  </p>
  <span style="font-family:'IBM Plex Sans',sans-serif;font-size:12px;color:#9A8D7E;">
    {{ task.employee.name }}'s existing link stops working immediately. Both people are texted.
  </span>
  <div style="margin-top:16px;"><button type="submit" class="relay-btn">Transfer</button></div>
</form>
{% endblock %}
```

- [ ] **Step 8: Add the button and the trail to the detail page**

In `templates/dashboard/task_detail.html`, find the row of action buttons (the Edit / Resend SMS / Delete group) and add, as the first entry in that group:

```html
  {% if task.status == "OPEN" %}
  <a href="{% url 'dashboard:task_transfer' task.pk %}" class="relay-btn">Transfer</a>
  {% endif %}
```

Then append, immediately before the template's final `{% endblock %}`:

```html
<div style="margin-top:22px;">
  <div class="section-label" style="margin-bottom:8px;">Assignment history</div>
  <div style="background:#F1EADD;border:1px solid #E4DACB;">
    {% for row in trail %}
    <div style="padding:10px 14px;{% if not forloop.last %}border-bottom:1px solid #E4DACB;{% endif %}font-family:'IBM Plex Sans',sans-serif;font-size:14px;">
      <strong>{{ row.employee.name }}</strong>
      <span style="color:#9A8D7E;">
        · {{ row.assigned_at|date:"M d, Y g:i A" }}
        {% if row.assigned_by %} · by {{ row.assigned_by.username }}{% endif %}
      </span>
      {% if row.reason %}<div style="color:#6B5F54;">{{ row.reason }}</div>{% endif %}
    </div>
    {% empty %}
    <div style="padding:12px 14px;color:#9A8D7E;">No history recorded.</div>
    {% endfor %}
  </div>
</div>
```

- [ ] **Step 9: Run the tests**

Run: `./venv/bin/python manage.py test apps.dashboard.test_task_transfer -v 2`
Expected: PASS — 8 tests.

Run: `./venv/bin/python manage.py test`
Expected: OK.

- [ ] **Step 10: Commit**

```bash
git add apps/dashboard/views.py apps/dashboard/urls.py apps/dashboard/test_task_transfer.py apps/messaging/notifications.py templates/dashboard/task_transfer.html templates/dashboard/task_detail.html
git commit -m "feat: transfer a task, invalidating the previous holder's link"
```

---

### Task 4: Tasks span locations

**Files:**
- Modify: `apps/tasks/models.py` (`Task.location` → `Task.locations`; `task_from_token`'s `select_related`), `apps/dashboard/forms.py:72-83` (`resolve_task_location` → `resolve_task_locations`, plus both `clean` methods), `apps/dashboard/views.py` (`task_create`, `task_detail`, `task_transfer`, and the `location_delete` blocker query), `apps/tasks/management/commands/run_tasks.py:68-80` (occurrence cloning), `apps/tasks/alerts.py:48` (alert body)
- Modify: `templates/dashboard/task_detail.html:49`, `templates/tasks/task_page.html:35`
- Create: `apps/tasks/migrations/0006_task_locations.py` (generated) and `apps/tasks/migrations/0007_copy_task_location.py` (**hand-written data migration — body given below**), then a third generated migration removing the old FK
- Test: `apps/tasks/test_task_locations.py`

**Interfaces:**
- Consumes: `TaskAssignment` (Task 2) only incidentally.
- Produces: `Task.locations` — `ManyToManyField("locations.Location", blank=True, related_name="tasks")`. `Task.location` **no longer exists**; Task 5 and Task 6 must read `task.locations.all()`. `resolve_task_locations(emp, raw_choice)` returns `(list_of_locations, error_or_None)` — the empty list where the old function returned `None`. `TaskCreateForm.location_for` now maps `employee_pk -> list[Location]`.

- [ ] **Step 1: Write the failing test**

Create `apps/tasks/test_task_locations.py`:

```python
"""A task happens at one or more sites, because a split can span them."""
from datetime import timedelta

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.utils import timezone

from apps.accounts.models import Employee
from apps.locations.models import EmployeeLocation, Location
from apps.tasks.models import Task


class TaskLocationsTests(TestCase):
    def setUp(self):
        self.north = Location.objects.create(
            name="North Clinic", address="1 North St", city="Testville", state="TX",
        )
        self.south = Location.objects.create(
            name="South Clinic", address="2 South St", city="Testville", state="TX",
        )
        self.ada = Employee.objects.create(
            name="Ada", phone="+15550001111",
            employee_type=Employee.Type.PROVIDER, location=self.north,
        )
        self.task = Task.objects.create(
            title="Restock", employee=self.ada, due_date=timezone.localdate(),
        )

    def test_a_task_can_hold_two_locations(self):
        self.task.locations.set([self.north, self.south])
        self.assertEqual(self.task.locations.count(), 2)
        self.assertIn(self.task, self.north.tasks.all())

    def test_a_task_may_have_no_location(self):
        self.assertEqual(self.task.locations.count(), 0)

    def test_assigning_resolves_the_persons_single_site(self):
        client = Client()
        client.force_login(User.objects.create_user(username="priya", password="pw"))
        client.post("/dashboard/tasks/new/", {
            "title": "Count the fridge",
            "description": "",
            "employees": [self.ada.pk],
            "due_date": (timezone.localdate() + timedelta(days=1)).isoformat(),
            "due_time": "",
            "notify_time": "09:00",
            "recurrence": "",
        })
        task = Task.objects.get(title="Count the fridge")
        self.assertEqual(list(task.locations.all()), [self.north])

    def test_transfer_re_resolves_the_locations_to_the_new_person(self):
        """The spec: on transfer, "task locations re-resolve to the new
        person's sites". A task must not stay pinned to a site its new holder
        does not work at."""
        self.task.locations.set([self.north])
        bob = Employee.objects.create(
            name="Bob", phone="+15550002222",
            employee_type=Employee.Type.PROVIDER, location=self.south,
        )
        client = Client()
        client.force_login(User.objects.create_user(username="priya", password="pw"))
        client.post(f"/dashboard/tasks/{self.task.pk}/transfer/", {
            "employee": bob.pk, "reason": "",
        })
        self.task.refresh_from_db()
        self.assertEqual(list(self.task.locations.all()), [self.south])

    def test_a_two_site_person_must_be_told_which_one(self):
        EmployeeLocation.objects.create(employee=self.ada, location=self.south)
        from apps.dashboard.forms import resolve_task_locations

        locations, error = resolve_task_locations(self.ada, None)
        self.assertEqual(locations, [])
        self.assertIn("more than one location", error)

        locations, error = resolve_task_locations(self.ada, self.south.pk)
        self.assertIsNone(error)
        self.assertEqual(locations, [self.south])


class OccurrenceLocationTests(TestCase):
    """A generated repeat lands at the same sites as its head."""

    def setUp(self):
        self.north = Location.objects.create(
            name="North Clinic", address="1 North St", city="Testville", state="TX",
        )
        self.ada = Employee.objects.create(
            name="Ada", phone="+15550001111",
            employee_type=Employee.Type.PROVIDER, location=self.north,
        )
        self.head = Task.objects.create(
            title="Daily count", employee=self.ada,
            due_date=timezone.localdate() - timedelta(days=1),
            recurrence=Task.Recurrence.DAILY,
        )
        self.head.locations.set([self.north])

    def test_the_occurrence_copies_the_heads_locations(self):
        from django.core.management import call_command

        call_command(
            "run_tasks",
            now=f"{timezone.localdate().isoformat()}T10:00:00",
        )
        occurrence = Task.objects.get(series=self.head, due_date=timezone.localdate())
        self.assertEqual(list(occurrence.locations.all()), [self.north])
```

- [ ] **Step 2: Run test to verify it fails**

Run: `./venv/bin/python manage.py test apps.tasks.test_task_locations -v 2`
Expected: FAIL — `AttributeError: 'Task' object has no attribute 'locations'`.

- [ ] **Step 3: Add the M2M beside the FK**

In `apps/tasks/models.py`, add to `Task` directly after the existing `location` FK (do not delete the FK yet — the data migration needs both):

```python
    # A task can span sites once it is split across a team, so this is a set,
    # not a single answer. Replaces the old `location` FK: two fields would
    # mean two answers to "where is this?" and a lifetime of keeping them
    # agreed.
    locations = models.ManyToManyField(
        "locations.Location", blank=True, related_name="tasks",
    )
```

Run: `./venv/bin/python manage.py makemigrations tasks`
Expected: `apps/tasks/migrations/0006_task_locations.py — Add field locations to task`

- [ ] **Step 4: Write the data migration**

Create `apps/tasks/migrations/0007_copy_task_location.py` exactly:

```python
"""Carry every existing task's single location into the new M2M, then the next
migration drops the FK. Reversible: the M2M's first row goes back into the FK.
"""
from django.db import migrations


def copy_forward(apps, schema_editor):
    Task = apps.get_model("tasks", "Task")
    for task in Task.objects.exclude(location__isnull=True).iterator():
        task.locations.add(task.location_id)


def copy_back(apps, schema_editor):
    Task = apps.get_model("tasks", "Task")
    for task in Task.objects.iterator():
        first = task.locations.first()
        if first is not None:
            task.location_id = first.pk
            task.save(update_fields=["location"])


class Migration(migrations.Migration):

    dependencies = [
        ("tasks", "0006_task_locations"),
    ]

    operations = [
        migrations.RunPython(copy_forward, copy_back),
    ]
```

- [ ] **Step 5: Drop the FK**

Remove the `location` FK field block from `Task` in `apps/tasks/models.py` (the `models.ForeignKey("locations.Location", ...)` with `related_name="tasks"`... note it uses `related_name` — check the exact block before deleting, and delete only the `location = models.ForeignKey(...)` definition).

In `apps/tasks/models.py`, `task_from_token`'s query still names the dead field — change:

```python
    task = Task.objects.filter(pk=pk).select_related("employee", "location").first()
```

to:

```python
    task = (
        Task.objects.filter(pk=pk)
        .select_related("employee")
        .prefetch_related("locations")
        .first()
    )
```

Run: `./venv/bin/python manage.py makemigrations tasks`
Expected: `apps/tasks/migrations/0008_remove_task_location.py — Remove field location from task`

Run: `./venv/bin/python manage.py migrate`
Expected: all three applied OK.

- [ ] **Step 6: Update the form resolver**

In `apps/dashboard/forms.py`, replace `resolve_task_location` entirely:

```python
def resolve_task_locations(emp, raw_choice):
    """Where this person's task happens, as a list. One site → use it, no
    asking. Several → the form must have sent location_for_<pk>. Returns
    (locations, error_or_None); no sites resolves to [].
    """
    sites = emp.all_locations
    if not sites:
        return [], None
    if len(sites) == 1:
        return [sites[0]], None
    match = next((s for s in sites if str(s.pk) == str(raw_choice or "")), None)
    if match is None:
        return [], f"{emp.name} works at more than one location — pick one."
    return [match], None
```

In the same file, in `TaskForm.clean`, replace:

```python
            location, error = resolve_task_location(
                emp, self.data.get(f"location_for_{emp.pk}")
            )
            if error:
                raise forms.ValidationError(error)
            self.instance.location = location
```

with:

```python
            locations, error = resolve_task_locations(
                emp, self.data.get(f"location_for_{emp.pk}")
            )
            if error:
                raise forms.ValidationError(error)
            # M2M cannot be set on an unsaved instance — the view applies this
            # after save(), the same way it applies the multi-assign list.
            self.resolved_locations = locations
```

and add to `TaskForm.__init__` (so the attribute always exists):

```python
        self.resolved_locations = []
```

In `TaskCreateForm.clean`, replace:

```python
            location, error = resolve_task_location(
                emp, self.data.get(f"location_for_{emp.pk}")
            )
            if error:
                errors.append(error)
            else:
                self.location_for[emp.pk] = location
```

with:

```python
            locations, error = resolve_task_locations(
                emp, self.data.get(f"location_for_{emp.pk}")
            )
            if error:
                errors.append(error)
            else:
                self.location_for[emp.pk] = locations
```

- [ ] **Step 7: Update every caller**

In `apps/dashboard/views.py`, `task_create` — replace the `Task.objects.create(...)` block's `location=` argument and set the M2M after creation:

```python
            task = Task.objects.create(
                employee=employee,
                created_by=request.user,
                **fields,
            )
            task.locations.set(form.location_for.get(employee.pk) or [])
```

In `apps/dashboard/views.py`, `task_edit` — after `form.save()`, add:

```python
        task.locations.set(form.resolved_locations)
```

In `apps/dashboard/views.py`, `task_detail` and `task_transfer` — replace `select_related("employee", "location")` with `select_related("employee").prefetch_related("locations")`.

In `apps/dashboard/views.py`, `task_transfer` — the spec requires the task's sites to follow its new holder. Directly after the `task.save(update_fields=["employee", "link_version"])` line, add:

```python
            # The work moves to where the new holder actually works.
            new_locations, _ = resolve_task_locations(
                target, request.POST.get(f"location_for_{target.pk}")
            )
            task.locations.set(new_locations)
```

and extend the forms import at the top of `apps/dashboard/views.py`:

```python
from apps.dashboard.forms import (
    ShiftForm, AdminContactForm, TaskForm, TaskCreateForm, resolve_task_locations,
)
```

A two-site target with no `location_for_<pk>` in the POST resolves to `[]` and an error string this view ignores — the transfer still succeeds with no site rather than blocking on a picker the transfer form does not render. That is deliberate: `task_edit` can set the site afterwards.

In `apps/dashboard/views.py`, `location_delete` — replace:

```python
    tasks = Task.objects.filter(location=loc).count()
```

with:

```python
    tasks = Task.objects.filter(locations=loc).count()
```

In `apps/tasks/management/commands/run_tasks.py`, `generate_occurrences` — remove `"location": head.location,` from the `defaults` dict, and after the `if was_created:` line, copy the locations before notifying:

```python
            if was_created:
                occurrence.locations.set(head.locations.all())
                notify_task_assigned(occurrence)
                created += 1
```

Also extend the heads queryset so the copy does not issue a query per head:

```python
        heads = (
            Task.objects.filter(series__isnull=True, employee__is_active=True)
            .exclude(recurrence=Task.Recurrence.ONCE)
            .select_related("employee")
            .prefetch_related("locations")
        )
```

In `apps/tasks/alerts.py`, replace the `Location:` line of the email body:

```python
        f"Location: {task.location.name if task.location else '—'}",
```

with:

```python
        f"Location: {', '.join(loc.name for loc in task.locations.all()) or '—'}",
```

In `templates/dashboard/task_detail.html:49`, replace:

```html
    <div class="td-value">{{ task.location.name|default:"—" }}</div>
```

with:

```html
    <div class="td-value">
      {% for loc in task.locations.all %}{{ loc.name }}{% if not forloop.last %}, {% endif %}{% empty %}—{% endfor %}
    </div>
```

In `templates/tasks/task_page.html:35`, replace:

```html
      {% if task.location %} · {{ task.location.name }}{% endif %}
```

with:

```html
      {% for loc in task.locations.all %} · {{ loc.name }}{% endfor %}
```

- [ ] **Step 8: Catch the stragglers**

Run: `grep -rn "task.location\b\|\.location =\|location=loc\|resolve_task_location\b" apps templates --include="*.py" --include="*.html" | grep -v "employee.location\|emp.location\|shift\|leave"`
Expected: no hits referring to a task's location. Fix anything this surfaces — including in existing tests, which may build tasks with `location=`.

- [ ] **Step 9: Run the tests**

Run: `./venv/bin/python manage.py test apps.tasks.test_task_locations -v 2`
Expected: PASS — 5 tests.

Run: `./venv/bin/python manage.py test`
Expected: OK. Existing tests that passed `location=` to `Task.objects.create` will fail here — update them to `task.locations.set([...])` after creation.

- [ ] **Step 10: Commit**

```bash
git add apps/tasks apps/dashboard templates/dashboard/task_detail.html templates/tasks/task_page.html
git commit -m "feat: a task can span locations, replacing the single-site FK"
```

---

### Task 5: Watchers

**Files:**
- Modify: `apps/tasks/models.py` (append `TaskWatcher`), `apps/tasks/alerts.py` (add a watcher recipient source), `apps/tasks/views.py` (notify watchers on done and on blocked), `apps/dashboard/views.py` (append `task_watch_toggle`; add watcher state to `task_detail`), `apps/dashboard/urls.py` (one route), `templates/dashboard/task_detail.html` (the toggle)
- Create: `apps/tasks/migrations/0009_taskwatcher.py` (generated)
- Test: `apps/tasks/test_watchers.py`

**Interfaces:**
- Consumes: `Task.created_by` (Task 2), `Task.locations` (Task 4).
- Produces:
  - `TaskWatcher` — `task` (FK, CASCADE, `related_name="watchers"`), `user` (FK to User, CASCADE, `related_name="watched_tasks"`), `created_at`; `Meta.constraints` holds `UniqueConstraint(fields=["task", "user"], name="uniq_watcher_per_task")`.
  - `notify_watchers(task, event)` in `apps/tasks/alerts.py` — `event` is `"done"` or `"blocked"`; emails each watcher's `User.email` and texts them when that user has a linked `Employee` with a phone; returns `(emails_sent, texts_sent)`. Task 6 calls it when a parent closes.
  - URL name `dashboard:task_watch_toggle` (`/dashboard/tasks/<pk>/watch/`, POST only).

- [ ] **Step 1: Write the failing test**

Create `apps/tasks/test_watchers.py`:

```python
"""Anyone can subscribe to a task's outcome; they hear about it once."""
from datetime import timedelta

from django.contrib.auth.models import User
from django.core import mail
from django.test import Client, TestCase
from django.utils import timezone

from apps.accounts.models import Employee
from apps.tasks.alerts import notify_watchers
from apps.tasks.models import Task, TaskWatcher


class WatcherToggleTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.priya = User.objects.create_user(
            username="priya", password="pw", email="priya@example.com",
        )
        self.client.force_login(self.priya)
        self.ada = Employee.objects.create(
            name="Ada", phone="+15550001111",
            employee_type=Employee.Type.PROVIDER,
        )
        self.task = Task.objects.create(
            title="Restock", employee=self.ada,
            due_date=timezone.localdate() + timedelta(days=1),
        )

    def test_toggling_on_subscribes_me(self):
        response = self.client.post(f"/dashboard/tasks/{self.task.pk}/watch/")
        self.assertRedirects(response, f"/dashboard/tasks/{self.task.pk}/")
        self.assertTrue(
            TaskWatcher.objects.filter(task=self.task, user=self.priya).exists()
        )

    def test_toggling_twice_unsubscribes_me_and_leaves_no_duplicate(self):
        self.client.post(f"/dashboard/tasks/{self.task.pk}/watch/")
        self.client.post(f"/dashboard/tasks/{self.task.pk}/watch/")
        self.assertEqual(TaskWatcher.objects.filter(task=self.task).count(), 0)

    def test_the_toggle_rejects_get(self):
        response = self.client.get(f"/dashboard/tasks/{self.task.pk}/watch/")
        self.assertEqual(response.status_code, 405)


class WatcherNotificationTests(TestCase):
    def setUp(self):
        self.priya = User.objects.create_user(
            username="priya", password="pw", email="priya@example.com",
        )
        self.ada = Employee.objects.create(
            name="Ada", phone="+15550001111",
            employee_type=Employee.Type.PROVIDER,
        )
        self.task = Task.objects.create(
            title="Restock", employee=self.ada,
            due_date=timezone.localdate() + timedelta(days=1),
        )
        TaskWatcher.objects.create(task=self.task, user=self.priya)

    def test_a_watcher_is_emailed_when_the_task_completes(self):
        mail.outbox = []
        emails, _ = notify_watchers(self.task, "done")
        self.assertEqual(emails, 1)
        self.assertIn("Restock", mail.outbox[0].subject + mail.outbox[0].body)

    def test_a_watcher_with_no_email_is_skipped(self):
        self.priya.email = ""
        self.priya.save(update_fields=["email"])
        mail.outbox = []
        emails, _ = notify_watchers(self.task, "done")
        self.assertEqual(emails, 0)

    def test_an_unsubscribed_user_hears_nothing(self):
        TaskWatcher.objects.all().delete()
        mail.outbox = []
        emails, texts = notify_watchers(self.task, "done")
        self.assertEqual((emails, texts), (0, 0))

    def test_marking_a_task_done_notifies_its_watchers(self):
        mail.outbox = []
        Client().post(f"/task/{self.task.token}/", {"action": "done", "notes": ""})
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, Task.Status.DONE)
        self.assertEqual(len(mail.outbox), 1)

    def test_blocking_a_task_notifies_its_watchers_once(self):
        mail.outbox = []
        Client().post(
            f"/task/{self.task.token}/",
            {"action": "blocked", "blocked_reason": "no stock"},
        )
        watcher_mails = [m for m in mail.outbox if self.priya.email in m.to]
        self.assertEqual(len(watcher_mails), 1)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `./venv/bin/python manage.py test apps.tasks.test_watchers -v 2`
Expected: FAIL — `ImportError: cannot import name 'TaskWatcher'`.

- [ ] **Step 3: Add the model**

Append to `apps/tasks/models.py`:

```python
class TaskWatcher(models.Model):
    """A per-task subscription. Anyone can ask to hear how a task ends —
    a boolean on Task would only ever answer for one person.
    """

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="watchers")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="watched_tasks",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["task", "user"], name="uniq_watcher_per_task"),
        ]

    def __str__(self):
        return f"{self.user.username} watches {self.task_id}"
```

Run: `./venv/bin/python manage.py makemigrations tasks && ./venv/bin/python manage.py migrate`
Expected: `Create model TaskWatcher`, applied OK.

- [ ] **Step 4: Notify watchers**

Append to `apps/tasks/alerts.py`:

```python
WATCHER_HEADLINES = {
    "done": "Task done",
    "blocked": "Task blocked",
}


def notify_watchers(task, event):
    """Tell everyone subscribed to this task how it ended. Returns
    (emails_sent, texts_sent).

    Reuses this module's delivery shape rather than introducing a second
    notification path: email to User.email, and SMS when that user has a
    linked Employee with a phone.
    """
    from apps.messaging.sms import send_sms

    watchers = task.watchers.select_related("user")
    headline = WATCHER_HEADLINES.get(event, "Task update")
    detail = task.blocked_reason if event == "blocked" else (task.notes or "")
    subject = f"[Relay] {headline} — {task.title}"
    body = "\n".join([
        f"Task:     {task.title}",
        f"Employee: {task.employee.name}",
        f"Due:      {task.due_date:%b %d, %Y}",
        f"Detail:   {detail or '—'}",
    ])
    sms_text = f"RELAY: {headline.lower()} — \"{task.title}\" ({task.employee.name})."

    emails = [w.user.email for w in watchers if w.user.email]
    if emails:
        try:
            send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, emails, fail_silently=False)
        except Exception as e:  # a mail outage must never break the employee's submit
            logger.error("Watcher email failed (task=%s): %s", task.pk, e)
            emails = []

    texts = 0
    for watcher in watchers:
        employee = getattr(watcher.user, "employee", None)
        if employee and employee.phone and send_sms(employee.phone, sms_text):
            texts += 1

    logger.info("Watcher %s alert: task=%s emails=%d texts=%d",
                event, task.pk, len(emails), texts)
    return len(emails), texts
```

In `apps/tasks/views.py`, import it and call it on both outcomes:

```python
from .alerts import notify_watchers, send_task_admin_alert
```

After the `task.save()` in the `"done"` branch, add:

```python
            notify_watchers(task, "done")
```

and after `send_task_admin_alert(task, "blocked")`, add:

```python
                notify_watchers(task, "blocked")
```

- [ ] **Step 5: Add the toggle view and route**

Append to `apps/dashboard/views.py`:

```python
@login_required
def task_watch_toggle(request, pk):
    """Subscribe or unsubscribe me from this task's outcome."""
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)
    task = get_object_or_404(Task, pk=pk)
    existing = TaskWatcher.objects.filter(task=task, user=request.user)
    if existing.exists():
        existing.delete()
        messages.success(request, "You'll no longer be notified about this task.")
    else:
        TaskWatcher.objects.create(task=task, user=request.user)
        messages.success(request, "You'll be notified when this task ends.")
    logger.info("Watch toggled: task=%s user=%s", task.pk, request.user)
    return redirect("dashboard:task_detail", pk=task.pk)
```

Extend the tasks import at the top of `apps/dashboard/views.py`:

```python
from apps.tasks.models import Task, TaskAssignment, TaskWatcher
```

In `apps/dashboard/urls.py`:

```python
    path("tasks/<int:pk>/watch/", views.task_watch_toggle, name="task_watch_toggle"),
```

In `apps/dashboard/views.py`, `task_detail` — add to the context:

```python
        "watching": task.watchers.filter(user=request.user).exists(),
```

- [ ] **Step 6: Add the toggle to the detail page**

In `templates/dashboard/task_detail.html`, in the same action-button group as the Transfer button:

```html
  <form method="post" action="{% url 'dashboard:task_watch_toggle' task.pk %}" class="d-inline">
    {% csrf_token %}
    <button type="submit" class="relay-btn">
      {% if watching %}<i class="bi bi-bell-slash"></i>Stop notifying me{% else %}<i class="bi bi-bell"></i>Notify me{% endif %}
    </button>
  </form>
```

- [ ] **Step 7: Run the tests**

Run: `./venv/bin/python manage.py test apps.tasks.test_watchers -v 2`
Expected: PASS — 8 tests.

Run: `./venv/bin/python manage.py test`
Expected: OK.

- [ ] **Step 8: Commit**

```bash
git add apps/tasks apps/dashboard templates/dashboard/task_detail.html
git commit -m "feat: watch a task and hear how it ends"
```

---

### Task 6: Subtasks, one level, confirmed close

**Files:**
- Modify: `apps/tasks/models.py` (`Task.parent` + two properties), `apps/dashboard/views.py` (`task_split`, `task_confirm_close`; subtask context in `task_detail`), `apps/dashboard/urls.py` (two routes), `apps/messaging/notifications.py` (append `notify_parent_ready`), `templates/dashboard/task_detail.html` (subtask panel + buttons)
- Create: `apps/tasks/migrations/0010_task_parent.py` (generated)
- Test: `apps/dashboard/test_task_split.py`

**Interfaces:**
- Consumes: `Task.created_by` (Task 2), `Task.locations` (Task 4), `notify_watchers` (Task 5), `TaskAssignment` (Task 2).
- Produces: `Task.parent` — self-FK, `null=True, blank=True, on_delete=models.CASCADE, related_name="subtasks"`. `Task.is_subtask` (bool property), `Task.subtasks_all_closed` (bool property — True when the task has subtasks and none are OPEN). URL names `dashboard:task_split`, `dashboard:task_confirm_close`. `notify_parent_ready(task, employee)` texts the parent's holder that every part is finished.

- [ ] **Step 1: Write the failing test**

Create `apps/dashboard/test_task_split.py`:

```python
"""Splitting a task across a team, and closing the parent on purpose."""
from datetime import timedelta

from django.contrib.auth.models import User
from django.core import mail
from django.test import Client, TestCase
from django.utils import timezone

from apps.accounts.models import Employee
from apps.messaging.models import NotificationQueue
from apps.tasks.models import Task, TaskWatcher


class TaskSplitTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.priya = User.objects.create_user(
            username="priya", password="pw", email="priya@example.com",
        )
        self.client.force_login(self.priya)
        self.lead = Employee.objects.create(
            name="Lead", phone="+15550000000",
            employee_type=Employee.Type.MANAGEMENT,
        )
        self.ada = Employee.objects.create(
            name="Ada", phone="+15550001111",
            employee_type=Employee.Type.PROVIDER,
        )
        self.bob = Employee.objects.create(
            name="Bob", phone="+15550002222",
            employee_type=Employee.Type.PROVIDER,
        )
        self.parent = Task.objects.create(
            title="Deep clean", employee=self.lead,
            due_date=timezone.localdate() + timedelta(days=2),
            created_by=self.priya,
        )

    def _split(self, people, task=None):
        task = task or self.parent
        return self.client.post(f"/dashboard/tasks/{task.pk}/split/", {
            "title": "Deep clean",
            "description": "",
            "employees": [p.pk for p in people],
            "due_date": (timezone.localdate() + timedelta(days=1)).isoformat(),
            "due_time": "",
            "notify_time": "09:00",
            "recurrence": "",
        })

    def test_splitting_creates_one_child_per_person(self):
        self._split([self.ada, self.bob])
        children = self.parent.subtasks.all()
        self.assertEqual(children.count(), 2)
        self.assertEqual(
            sorted(c.employee.name for c in children), ["Ada", "Bob"],
        )

    def test_each_child_gets_its_own_link_and_text(self):
        self._split([self.ada, self.bob])
        tokens = {c.token for c in self.parent.subtasks.all()}
        self.assertEqual(len(tokens), 2)
        self.assertEqual(
            NotificationQueue.objects.filter(
                notification_type=NotificationQueue.NotificationType.TASK_ASSIGNED,
            ).count(),
            2,
        )

    def test_a_subtask_cannot_be_split_again(self):
        self._split([self.ada])
        child = self.parent.subtasks.get()
        response = self._split([self.bob], task=child)
        self.assertRedirects(response, f"/dashboard/tasks/{child.pk}/")
        self.assertEqual(child.subtasks.count(), 0)

    def test_a_finished_task_cannot_be_split(self):
        self.parent.status = Task.Status.DONE
        self.parent.save(update_fields=["status"])
        response = self._split([self.ada])
        self.assertRedirects(response, f"/dashboard/tasks/{self.parent.pk}/")
        self.assertEqual(self.parent.subtasks.count(), 0)


class ParentCloseTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.priya = User.objects.create_user(
            username="priya", password="pw", email="priya@example.com",
        )
        self.client.force_login(self.priya)
        self.lead = Employee.objects.create(
            name="Lead", phone="+15550000000",
            employee_type=Employee.Type.MANAGEMENT,
        )
        self.ada = Employee.objects.create(
            name="Ada", phone="+15550001111",
            employee_type=Employee.Type.PROVIDER,
        )
        self.parent = Task.objects.create(
            title="Deep clean", employee=self.lead,
            due_date=timezone.localdate() + timedelta(days=2),
            created_by=self.priya,
        )
        self.child = Task.objects.create(
            title="Deep clean — Ada", employee=self.ada, parent=self.parent,
            due_date=timezone.localdate() + timedelta(days=1),
        )

    def test_the_parent_will_not_close_while_a_part_is_open(self):
        response = self.client.post(f"/dashboard/tasks/{self.parent.pk}/confirm-close/")
        self.assertRedirects(response, f"/dashboard/tasks/{self.parent.pk}/")
        self.parent.refresh_from_db()
        self.assertEqual(self.parent.status, Task.Status.OPEN)

    def test_the_last_part_closing_texts_the_parents_holder(self):
        Client().post(f"/task/{self.child.token}/", {"action": "done", "notes": ""})
        texts = NotificationQueue.objects.filter(employee=self.lead)
        self.assertTrue(texts.exists())
        self.assertIn("all parts", texts.first().message_body.lower())

    def test_the_parent_does_not_close_itself(self):
        Client().post(f"/task/{self.child.token}/", {"action": "done", "notes": ""})
        self.parent.refresh_from_db()
        self.assertEqual(self.parent.status, Task.Status.OPEN)

    def test_confirming_closes_it_and_tells_the_creator_and_watchers(self):
        watcher = User.objects.create_user(
            username="raj", password="pw", email="raj@example.com",
        )
        TaskWatcher.objects.create(task=self.parent, user=watcher)
        Client().post(f"/task/{self.child.token}/", {"action": "done", "notes": ""})
        mail.outbox = []
        self.client.post(f"/dashboard/tasks/{self.parent.pk}/confirm-close/")
        self.parent.refresh_from_db()
        self.assertEqual(self.parent.status, Task.Status.DONE)
        self.assertIsNotNone(self.parent.completed_at)
        recipients = {addr for m in mail.outbox for addr in m.to}
        self.assertIn("raj@example.com", recipients)
        self.assertIn("priya@example.com", recipients)

    def test_confirm_close_rejects_get(self):
        response = self.client.get(f"/dashboard/tasks/{self.parent.pk}/confirm-close/")
        self.assertEqual(response.status_code, 405)

    def test_deleting_a_parent_takes_its_parts(self):
        self.client.post(f"/dashboard/tasks/{self.parent.pk}/delete/")
        self.assertFalse(Task.objects.filter(pk=self.child.pk).exists())
```

- [ ] **Step 2: Run test to verify it fails**

Run: `./venv/bin/python manage.py test apps.dashboard.test_task_split -v 2`
Expected: FAIL — `TypeError`/`FieldError` on `parent`, and 404 on `/split/`.

- [ ] **Step 3: Add the field and the properties**

In `apps/tasks/models.py`, add to `Task` directly after `series`:

```python
    # "Part of a bigger task" — deliberately NOT `series`, which means
    # "generated copy of a recurring task". One field carrying both meanings
    # would make recurrence and delegation impossible to reason about together.
    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="subtasks",
        help_text="Set on the pieces a bigger task was split into.",
    )
```

Add these properties beside the existing ones:

```python
    @property
    def is_subtask(self):
        return self.parent_id is not None

    @property
    def subtasks_all_closed(self):
        """True once every part is finished. Never closes the parent by itself —
        a manager confirms, because subtask status alone is not somebody having
        looked at the result."""
        children = self.subtasks.all()
        return bool(children) and not any(c.status == Task.Status.OPEN for c in children)
```

Run: `./venv/bin/python manage.py makemigrations tasks && ./venv/bin/python manage.py migrate`
Expected: `Add field parent to task`, applied OK.

- [ ] **Step 4: Text the parent's holder when the parts are done**

Append to `apps/messaging/notifications.py`:

```python
def notify_parent_ready(task, employee):
    """Every piece of a split task is finished. The holder confirms the close —
    nothing closes on subtask status alone."""
    message = (
        f"All parts of \"{task.title}\" are complete. "
        f"Confirm it's finished in the dashboard to close it."
    )

    return queue_notification(
        employee=employee,
        notification_type=NotificationQueue.NotificationType.TASK_ASSIGNED,
        message_body=message,
        related_object_id=task.id,
        send_immediately=True,
    )
```

In `apps/tasks/views.py`, in the `"done"` branch after `notify_watchers(task, "done")`, add:

```python
            parent = task.parent
            if parent and parent.subtasks_all_closed:
                notify_parent_ready(parent, parent.employee)
```

and import it at the top of `apps/tasks/views.py`:

```python
from apps.messaging.notifications import notify_parent_ready
```

- [ ] **Step 5: Write the split and confirm-close views**

Append to `apps/dashboard/views.py`:

```python
@login_required
def task_split(request, pk):
    """Break a task into one independent piece per person. One level only —
    a piece cannot be split again, because a tree needs roll-up rules and a UI
    nobody can scan."""
    parent = get_object_or_404(Task.objects.select_related("employee"), pk=pk)
    if parent.is_subtask:
        messages.error(request, "A subtask can't be split again.")
        return redirect("dashboard:task_detail", pk=parent.pk)
    if parent.status != Task.Status.OPEN:
        messages.error(request, "Only an open task can be split.")
        return redirect("dashboard:task_detail", pk=parent.pk)

    form = TaskCreateForm(request.POST or None, initial={"title": parent.title})
    if request.method == "POST" and form.is_valid():
        fields = dict(form.cleaned_data)
        employees = fields.pop("employees")
        for employee in employees:
            child = Task.objects.create(
                employee=employee,
                parent=parent,
                created_by=request.user,
                **fields,
            )
            child.locations.set(form.location_for.get(employee.pk) or [])
            TaskAssignment.objects.create(
                task=child, employee=employee, assigned_by=request.user,
                reason=f"part of \"{parent.title}\"",
            )
            logger.info("Subtask created: id=%s parent=%s employee=%s",
                        child.pk, parent.pk, employee.name)
            notify_task_assigned(child)
        names = ", ".join(e.name for e in employees)
        messages.success(request, f"Split across {names}. Each has been texted.")
        return redirect("dashboard:task_detail", pk=parent.pk)

    return render(request, "dashboard/task_form.html", {
        "form": form, "action": "Split", "roster": _task_roster(form),
        "multi": True, "parent": parent,
    })


@login_required
def task_confirm_close(request, pk):
    """Close a split task once its holder has looked at the result."""
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)
    task = get_object_or_404(Task, pk=pk)
    if not task.subtasks_all_closed:
        messages.error(request, "Some parts of this task are still open.")
        return redirect("dashboard:task_detail", pk=task.pk)

    task.status = Task.Status.DONE
    task.completed_at = timezone.now()
    task.save(update_fields=["status", "completed_at"])
    notify_watchers(task, "done")
    if task.created_by and task.created_by.email:
        send_mail(
            f"[Relay] Task done — {task.title}",
            f"{task.title} is complete. All parts were finished and "
            f"{request.user.username} confirmed it.",
            settings.DEFAULT_FROM_EMAIL,
            [task.created_by.email],
            fail_silently=True,
        )
    logger.info("Parent task closed: id=%s by=%s", task.pk, request.user)
    messages.success(request, "Task closed. The creator and watchers were told.")
    return redirect("dashboard:task_detail", pk=task.pk)
```

Add these imports at the top of `apps/dashboard/views.py`:

```python
from django.core.mail import send_mail

from apps.tasks.alerts import notify_watchers
```

- [ ] **Step 6: Add the routes and the detail context**

In `apps/dashboard/urls.py`:

```python
    path("tasks/<int:pk>/split/", views.task_split, name="task_split"),
    path("tasks/<int:pk>/confirm-close/", views.task_confirm_close, name="task_confirm_close"),
```

In `apps/dashboard/views.py`, `task_detail` — add to the context:

```python
        "subtasks": task.subtasks.select_related("employee").order_by("due_date", "id"),
        "ready_to_close": task.subtasks_all_closed,
```

- [ ] **Step 7: Show the parts on the detail page**

In `templates/dashboard/task_detail.html`, add to the action-button group:

```html
  {% if task.status == "OPEN" and not task.parent_id %}
  <a href="{% url 'dashboard:task_split' task.pk %}" class="relay-btn">Split into subtasks</a>
  {% endif %}
  {% if ready_to_close and task.status == "OPEN" %}
  <form method="post" action="{% url 'dashboard:task_confirm_close' task.pk %}" class="d-inline">
    {% csrf_token %}
    <button type="submit" class="relay-btn" style="color:#5F7A52;">All parts done — close it</button>
  </form>
  {% endif %}
```

and append, before the final `{% endblock %}`:

```html
{% if subtasks %}
<div style="margin-top:22px;">
  <div class="section-label" style="margin-bottom:8px;">Parts of this task</div>
  <div style="background:#F1EADD;border:1px solid #E4DACB;">
    {% for child in subtasks %}
    <div style="padding:10px 14px;{% if not forloop.last %}border-bottom:1px solid #E4DACB;{% endif %}display:flex;gap:10px;align-items:center;font-family:'IBM Plex Sans',sans-serif;font-size:14px;">
      <a href="{% url 'dashboard:task_detail' child.pk %}" style="flex:1;color:#8A3A2E;text-decoration:none;">{{ child.employee.name }} · {{ child.title }}</a>
      <span style="font-family:'IBM Plex Mono',monospace;font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:{% if child.status == 'DONE' %}#5F7A52{% elif child.status == 'BLOCKED' %}#C1440E{% else %}#9A8D7E{% endif %};">{{ child.get_status_display }}</span>
    </div>
    {% endfor %}
  </div>
</div>
{% endif %}
```

In `templates/dashboard/task_form.html`, the heading already renders `{{ action }}`; no change is needed for the split form beyond what the view passes.

The delete confirmation must state how many parts go with the task (the spec's error-handling section). In `templates/dashboard/task_detail.html`, find the delete form's `data-confirm` attribute and extend its text:

```html
data-confirm="Delete this task{% if subtasks %} and its {{ subtasks|length }} part(s){% endif %}?"
```

And in `apps/dashboard/views.py`, `task_delete` — the existing message counts occurrences only; add subtasks so the manager sees what actually went:

```python
    occurrences = task.occurrences.count()
    parts = task.subtasks.count()
    task.delete()  # cascades to occurrences and subtasks
    logger.info("Task deleted: id=%s occurrences=%d parts=%d", pk, occurrences, parts)
    extra = ""
    if occurrences:
        extra += f" and {occurrences} generated repeat(s)"
    if parts:
        extra += f" and {parts} part(s)"
    messages.success(request, f"Task deleted{extra}.")
```

- [ ] **Step 8: Run the tests**

Run: `./venv/bin/python manage.py test apps.dashboard.test_task_split -v 2`
Expected: PASS — 10 tests.

Run: `./venv/bin/python manage.py test`
Expected: OK.

- [ ] **Step 9: Commit**

```bash
git add apps/tasks apps/dashboard templates/dashboard/task_detail.html
git commit -m "feat: split a task across a team and close the parent on confirmation"
```

---

### Task 7: Document the delegation model

**Files:**
- Modify: `docs/roles.md` (append a section)
- Test: none — documentation.

**Interfaces:**
- Consumes: everything above.
- Produces: nothing.

- [ ] **Step 1: Append to `docs/roles.md`**

```markdown
## Delegation

A task has exactly one current holder (`Task.employee`). `TaskAssignment` is the
append-only history of who has held it — one row at creation, one per transfer.
Nothing reads the trail to answer "who has it now".

Task links are signed `[pk, link_version]`. A transfer bumps `link_version`, so
every link already texted stops verifying. Links issued before this shipped —
the bare-integer format — are refused outright: accepting them would let a
pre-transfer link survive a transfer. Use Resend SMS if someone is holding a
dead link.

Subtasks are one level deep. `Task.parent` means "part of a bigger task";
`Task.series` means "generated copy of a recurring task" — they are separate
fields on purpose. A parent never closes itself: when its last part finishes,
its holder is texted, and her confirmation closes it and notifies
`Task.created_by` plus every `TaskWatcher`.

A task's sites live in `Task.locations` (M2M). The old single `location` FK is
gone; there is one answer to "where is this task?".
```

- [ ] **Step 2: Commit**

```bash
git add docs/roles.md
git commit -m "docs: how transfer, subtasks, and watchers work"
```

---

## What Plan B deliberately leaves out

- **Backward-compatible old links.** Refusing the bare-integer payload is the
  point, not an oversight — see the Global Constraints.
- **Subtask trees.** One level. A second level needs roll-up rules, orphan
  handling, and a UI nobody can scan.
- **Auto-closing a parent.** The manager confirms, so "done" is never reported
  on subtask status alone.
- **Watcher digests or preferences.** Every watcher gets every outcome of the
  task they subscribed to. Add filtering when someone asks.
- **Employee logins.** That is Plan C (phone + OTP portal).

## Next plans

- **Plan C — Employee portal and motion:** `EmployeeOtp`, `/portal/` login and
  home, `@employee_required`, plus the CSS motion pass.
- **Refunds and the SMS menu:** `docs/superpowers/specs/2026-08-15-sms-menu-refunds-design.md`
  has no plan yet; it assumes Plan C's portal auth exists.
