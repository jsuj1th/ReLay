# Roles, Delegation & Employee Portal — Design

**Date:** 2026-08-13
**Status:** Approved, ready for implementation plan

## Problem

Relay has exactly one kind of account. Every dashboard login is equal: 41 views
sit behind `@login_required` and nothing else, so anyone who can sign in can
delete a location, edit notification settings, or reassign anyone's work.
Employees have no account at all — they exist only as a name and a phone number,
reachable through signed SMS links.

That model breaks down as the practice grows:

- There is no Super Admin. Raj sir needs powers nobody else has — creating and
  removing managers, creating and removing locations, and putting a manager in
  charge of a site.
- A manager who is handed work has no way to split it or hand it on. Tasks are
  assigned once and stay put; the only remedy for a sick assignee is deleting
  the task and making a new one.
- When work is delegated, the person who asked for it hears nothing. There is no
  record of who assigned what to whom.
- A task belongs to one location, which is wrong for staff who cover several
  sites in one errand.
- Employees cannot see their own work anywhere except the last SMS they received.

## Requirements

1. Three profiles: **Super Admin** (Raj sir), **Manager**, **Employee**.
2. Only the Super Admin can add or remove managers, add or remove locations, and
   assign a manager to a location.
3. Managers see all data across all locations. Assignment to a location conveys
   responsibility, not visibility.
4. Employees log in with **phone + one-time code by SMS** — no passwords.
5. A manager can **transfer** a task to someone else. The previous assignee's
   link must stop working.
6. A task page shows the **full assignment trail** — every hand-off, who did it,
   when, and why.
7. A task can belong to **several locations**.
8. A task assigned to a manager can be **split into subtasks** for several
   people.
9. When all subtasks are done, the manager **confirms**, and only then is the
   original requester told the task is done.
10. Anyone can **subscribe to notifications** for a particular task.
11. Navigation and interaction carry professional motion.

## Scope

In scope: role separation on the existing `User` model, Super-Admin-only user
and location management screens, an `Employee ↔ User` link, task transfer with
link invalidation and an audit trail, multi-location tasks, one level of
subtasks with confirm-then-close, per-task watchers, an employee OTP portal
showing that employee's own tasks and shifts, and CSS motion.

Out of scope: location-scoped data filtering for managers (explicitly rejected —
managers see everything), per-permission grids or Django `Group`/`Permission`
wiring, employee passwords, subtask trees deeper than one level, task templates,
and a mobile app.

## Decisions

### Roles use `User.is_superuser`, not a Role model

Django ships the distinction the requirements ask for. `is_superuser` is the
Super Admin; any other active `User` is a Manager. A `Role` model, a `Profile`
table, or a `Group`/`Permission` matrix would encode three fixed roles as
configurable data nobody will reconfigure.

One decorator, `@superuser_required`, guards the admin-only views. The other 35
views keep `@login_required` unchanged, because managers see all data.

`Location.managers` (M2M to `User`) records who is responsible for a site. It
drives display and admin alerts. **It does not filter any queryset** — that is
requirement 3, and building filtering "just in case" would be the exact
speculative work this codebase avoids.

### One person, one `Employee` row; a login is attached to it

`Employee.user` — an optional `OneToOneField` to `User`. A manager is an
`Employee` (name, phone) whose `user` is set. Raj sir is that plus
`is_superuser`.

The link is optional in both directions. A `User` with no `Employee` row can
still log in and manage — they simply cannot be assigned a task, because there
is no phone to text. An `Employee` with no `User` is the ordinary case: staff who
receive work and log in by OTP. Nothing requires the two to be created together.

The rejected alternative was `Task.assigned_user` alongside `Task.employee`, so
tasks could point at either kind of record. That splits "who is this task for?"
into a two-branch question inside every task list, every SMS path, the overdue
chaser, and the recurrence command. Linking the two tables instead keeps
`Task.employee` the single answer, and every existing code path keeps working
untouched.

The link also unifies login: a manager signing in with a password and an
employee signing in with a code both resolve to one `Employee`, so "my tasks"
means the same thing for both.

### Employees authenticate by phone + OTP, without a `User` row

Employees do not enter the `User` table. Creating fifty accounts with passwords
to reset, for people whose entire relationship with the system is SMS, adds an
administrative burden with no matching benefit.

- `EmployeeOtp`: `employee`, `code_hash`, `expires_at`, `attempts`, `created_at`.
- The code is six digits from `secrets.randbelow`, stored as a Django password
  hash, expiring in five minutes.
- Three wrong attempts burn the code. One code per phone per minute.
- On success the session holds `employee_id`; `@employee_required` reads it.
- Delivery reuses `apps.messaging.sms.send_sms`. No new SMS plumbing.

The portal shows that employee's open tasks, this week's shifts, and their leave
status. The existing signed SMS links keep working exactly as they do now — the
portal is an addition, not a replacement, and no task link changes because of it.

### Task links carry a version, so transfer invalidates them

`Task.token` is `signing.dumps(self.pk)` today: derived purely from the row's
identity, so it is the same string forever. Reassigning a task would leave the
previous assignee holding a link that still marks it done.

`Task.link_version` (a small integer, starting at 1) joins the signed payload:
`signing.dumps([pk, link_version])`. Transfer increments it, and every link
issued before that moment fails signature checks.

`task_from_token` accepts the new two-element payload only. **Links texted
before this deploys will stop working** — a bare integer payload is
indistinguishable from a legitimately versioned one at version 0, and honouring
both would leave a permanent hole through which old links survive a transfer.
Managers should expect a short window of "resend" requests after release; the
Resend SMS button already exists for exactly that.

### The trail is an append-only table, not a mutated field

`TaskAssignment`: `task`, `employee`, `assigned_by` (User, nullable),
`assigned_at`, `reason` (blank). One row when the task is created, one row per
transfer. `Task.employee` remains the current assignee — the table is history,
never the source of truth for "who has it now", so no existing query changes.

Transfer texts both people: the new assignee gets the standard assignment SMS
with a fresh link; the previous assignee gets a short "no longer yours" message,
because their link is now dead and the alternative is a confused phone call.

### Multi-location: `Task.locations`, replacing the FK

`Task.location` becomes `Task.locations`, an M2M to `Location`, with a data
migration copying every existing non-null FK into one M2M row. Keeping the FK
alongside the M2M would create two answers to "where is this task?" and a
lifetime of keeping them agreed.

`resolve_task_location` becomes `resolve_task_locations` and returns a list. The
form offers the assignee's own sites (`Employee.all_locations`), because a task
is still work done by a person at places they work. Zero sites resolves to no
locations, as today.

Touched by the change: `run_tasks` occurrence cloning, the blocked/overdue admin
alert text, the task detail page, the employee-facing task page, and the assign
form's roster panel.

### Subtasks are one level deep, and the manager confirms the close

`Task.parent` — a self-FK, deliberately separate from the existing `series`
self-FK. `series` means "generated copy of a recurring task"; `parent` means
"part of a bigger task". Overloading one field with both meanings would make
recurrence and delegation impossible to reason about together.

A subtask cannot be split again. One level covers "split this across my team";
a tree introduces roll-up rules, orphan handling, and a UI nobody can scan.

The close is not automatic. When the last subtask closes, the manager is texted
that all parts are complete; her confirmation closes the parent, and that close
notifies the creator and any watchers. Auto-closing would report "done" to Raj
sir on the strength of subtask status alone, with nobody having looked at the
result.

`Task.created_by` (User, nullable) records who asked for the work, which is who
gets told when it lands.

### Watchers subscribe per task

`TaskWatcher`: `task`, `user`, `created_at`, unique on `(task, user)`. A *Notify
me about this task* toggle on any task detail page. Watchers are notified when
the task completes or is blocked — email to `User.email`, plus SMS when that
user has a linked `Employee` with a phone.

The creator is added as a watcher automatically and may remove themselves. A
boolean `notify_creator` on `Task` was rejected: it answers only one person's
subscription, and requirement 10 is about anyone.

Watcher delivery reuses `apps.tasks.alerts.send_task_admin_alert`, which already
sends email and SMS to a recipient list. It gains a recipient source, not a new
notification system.

### Motion is CSS, no library

Navigation transitions, button press states, card and row hover lifts, and a
fade-slide on task detail panels — all in `base.html`, all inside a
`prefers-reduced-motion: no-preference` guard. A JavaScript animation dependency
for hover states and page transitions is not warranted.

## Data model summary

New:

- `EmployeeOtp` — employee, code_hash, expires_at, attempts, created_at
- `TaskAssignment` — task, employee, assigned_by, assigned_at, reason
- `TaskWatcher` — task, user, created_at

Changed:

- `Employee` — `+ user` (OneToOne → User, null, blank)
- `Location` — `+ managers` (M2M → User, blank)
- `Task` — `+ link_version`, `+ created_by`, `+ parent`; `location` FK →
  `locations` M2M (data migration)

## Flows

**Transfer.** Manager opens a task → *Transfer* → picks a person, optionally a
reason → `link_version` increments, `Task.employee` changes, task locations
re-resolve to the new person's sites, a `TaskAssignment` row is appended, the new
assignee is texted a fresh link, the previous assignee is texted that it moved.

**Split.** Raj sir assigns a task to Priya (manager). Priya opens it → *Split
into subtasks* → the existing multi-assign form with `parent` preset → each
person gets an independent task with its own link and deadline. The parent shows
subtask progress. As each subtask closes, the parent page updates. When the last
one closes, Priya is texted; she confirms; the parent closes; Raj sir and any
watchers are notified.

**Employee login.** Employee enters phone at `/portal/login/` → a six-digit code
is texted → entering it sets `employee_id` in the session → portal home lists
their open tasks, this week's shifts, and leave status.

**Super Admin management.** `/dashboard/users/` — list managers, add one, remove
one, reset a password. `/dashboard/locations/` — list, add, remove, and assign
managers to a site. Both behind `@superuser_required`; the nav entries are
hidden for everyone else.

## Error handling

- Transfer to the current assignee is rejected by the form, not silently ignored.
- Transferring or splitting a task that is already Done or Blocked is refused.
- Splitting a subtask is refused (one level).
- Parent confirmation is refused while any subtask is still open.
- Deleting a parent cascades to its subtasks, matching the existing recurrence
  cascade, and the confirmation dialog states the count.
- Removing a manager (`User`) leaves their `Employee` row intact and unlinked, so
  their task history survives; `TaskAssignment.assigned_by` is `SET_NULL`.
- Removing a location that has tasks or employees is refused with a message
  naming the count, rather than cascading.
- OTP: expired or wrong codes give one generic message, so the form does not
  reveal whether a phone is registered. Inactive employees cannot log in.

## Testing

Django `TestCase`, matching the existing suite — no pytest, no factories, data
built in `setUp`.

- Permissions: a manager hitting each Super-Admin URL gets redirected; a
  superuser gets 200. Nav hiding asserted on rendered HTML.
- OTP: happy path, expired code, wrong code three times, rate limit, inactive
  employee, and that the session actually gates the portal.
- Transfer: the old token 404s afterwards, the new token works, both SMS are
  sent, a `TaskAssignment` row is appended with the actor and reason, and the
  trail renders in order.
- Multi-location: data migration carries an existing FK across, a task saved with
  two locations keeps both, and `run_tasks` copies them onto occurrences.
- Delegation: split creates N children with `parent` set, the parent cannot close
  while a child is open, confirmation closes it, and the creator plus watchers
  are notified exactly once.
- Watchers: toggle on and off, no duplicate rows, notification on done and on
  blocked, and no notification to a watcher who unsubscribed.

## Build order

1. Roles and Super Admin screens (`is_superuser`, `@superuser_required`,
   `Employee.user`, `Location.managers`, users and locations CRUD, nav hiding)
2. Transfer, trail, and link invalidation
3. Multi-location tasks
4. Delegation: subtasks, confirm-then-close, watchers
5. Employee OTP portal
6. Motion polish

Each step ships with its own migrations and tests, and leaves the suite green.
