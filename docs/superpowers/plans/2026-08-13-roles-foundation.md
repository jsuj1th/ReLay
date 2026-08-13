# Roles Foundation Implementation Plan (Plan A)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Separate Super Admin from Manager, link a person's login to their Employee record, and give the Super Admin screens to manage managers and locations.

**Architecture:** Roles ride on Django's existing `User.is_superuser` — no Role model, no Groups. A single `superuser_required` decorator guards the Super-Admin-only views; every other view keeps `@login_required` unchanged, because managers see all data. `Employee.user` (optional one-to-one) joins the two people-tables, so one person can both receive texted work and log in. `Location.managers` (M2M to User) records responsibility without filtering any queryset.

**Tech Stack:** Django 5 (stock `django.contrib.auth`), SQLite, plain `django.test.TestCase`, server-rendered templates (no JS framework), Bootstrap Icons.

**Spec:** `docs/superpowers/specs/2026-08-13-roles-delegation-design.md`

## Global Constraints

- Managers see **all** data. Do not add location filtering to any existing queryset. `Location.managers` is for display and responsibility only.
- No `Role` model, no `Profile` model, no Django `Group`/`Permission` wiring. The role is `User.is_superuser`.
- `Employee.user` is optional in both directions: a `User` may have no `Employee`, and an `Employee` may have no `User`.
- Every existing view keeps the decorator it has today. Only the new Super-Admin views get `superuser_required`.
- Tests are plain `django.test.TestCase` with data built in `setUp`. No pytest, no factories, no fixtures.
- Run the whole suite with `python manage.py test` from `/Users/sujithjulakanti/Desktop/LMS`. It must stay green (230 tests pass today).
- Follow existing view style in `apps/dashboard/views.py`: `@login_required`, `messages.success/error`, `logger.info` on writes, `redirect("dashboard:<name>")` after POST, `JsonResponse({"error": "Method not allowed"}, status=405)` for a GET on a POST-only view.

---

### Task 1: `superuser_required` decorator

**Files:**
- Create: `apps/dashboard/permissions.py`
- Test: `apps/dashboard/test_permissions.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `superuser_required(view)` — a decorator that stacks `login_required` underneath itself. An anonymous user is redirected to the login URL; an authenticated non-superuser is redirected to `dashboard:overview` with an error message; a superuser passes through.

- [ ] **Step 1: Write the failing test**

Create `apps/dashboard/test_permissions.py`:

```python
"""The Super Admin gate. Managers are ordinary Users; Raj sir is is_superuser."""
from django.contrib.auth.models import User
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware

from apps.dashboard.permissions import superuser_required


@superuser_required
def sample_view(request):
    return HttpResponse("secret")


class SuperuserRequiredTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.boss = User.objects.create_superuser(
            username="raj", password="pw", email="raj@example.com",
        )
        self.manager = User.objects.create_user(username="priya", password="pw")

    def _request(self, user):
        """A request with the session/message machinery the decorator needs."""
        request = self.factory.get("/dashboard/users/")
        request.user = user
        SessionMiddleware(lambda r: None).process_request(request)
        MessageMiddleware(lambda r: None).process_request(request)
        return request

    def test_superuser_passes_through(self):
        response = sample_view(self._request(self.boss))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"secret")

    def test_manager_is_redirected_to_the_overview(self):
        response = sample_view(self._request(self.manager))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, "/dashboard/")

    def test_anonymous_is_sent_to_login(self):
        from django.contrib.auth.models import AnonymousUser

        response = sample_view(self._request(AnonymousUser()))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/dashboard/login/", response.url)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python manage.py test apps.dashboard.test_permissions -v 2`
Expected: FAIL — `ModuleNotFoundError: No module named 'apps.dashboard.permissions'`

- [ ] **Step 3: Write minimal implementation**

Create `apps/dashboard/permissions.py`:

```python
"""Role gate. Relay has exactly two kinds of login: the Super Admin
(User.is_superuser) and managers (every other active User). Employees do not
have User rows at all — they sign in through the OTP portal.

ponytail: Django's own is_superuser flag carries the whole distinction, so
there is no Role model to keep in sync. If a third dashboard role ever appears,
that is the moment to introduce one — not before.
"""
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect


def superuser_required(view):
    """Super Admin only. Managers land back on the overview with a message
    rather than a bare 403 — they are staff, not intruders."""

    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        if not request.user.is_superuser:
            messages.error(request, "That area is for the super admin only.")
            return redirect("dashboard:overview")
        return view(request, *args, **kwargs)

    return wrapper
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python manage.py test apps.dashboard.test_permissions -v 2`
Expected: PASS — 3 tests.

- [ ] **Step 5: Commit**

```bash
git add apps/dashboard/permissions.py apps/dashboard/test_permissions.py
git commit -m "feat: superuser_required gate for super-admin-only views"
```

---

### Task 2: Link an Employee to a login

**Files:**
- Modify: `apps/accounts/models.py:1-5` (imports), and the `Employee` field block after `is_active`
- Create: `apps/accounts/migrations/0003_employee_user.py` (generated, do not hand-write)
- Test: `apps/accounts/tests.py` (append a new `TestCase` class at the end)

**Interfaces:**
- Consumes: nothing.
- Produces: `Employee.user` — `OneToOneField(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="employee")`. Reverse accessor is `user.employee`, which raises `Employee.DoesNotExist` when unlinked, so callers must use `getattr(user, "employee", None)` or catch it. Later tasks rely on both `employee.user` and `user.employee`.

- [ ] **Step 1: Write the failing test**

Append to `apps/accounts/tests.py`:

```python
class EmployeeUserLinkTests(TestCase):
    """A person may have a phone (Employee), a login (User), or both."""

    def setUp(self):
        from django.contrib.auth.models import User

        self.user = User.objects.create_user(username="priya", password="pw")
        self.emp = Employee.objects.create(
            name="Priya", phone="+15550009999",
            employee_type=Employee.Type.MANAGEMENT,
        )

    def test_employee_starts_unlinked(self):
        self.assertIsNone(self.emp.user)

    def test_linking_works_in_both_directions(self):
        self.emp.user = self.user
        self.emp.save(update_fields=["user"])
        self.user.refresh_from_db()
        self.assertEqual(self.user.employee, self.emp)

    def test_deleting_the_login_keeps_the_employee(self):
        """Removing a manager must not erase the person or their history."""
        self.emp.user = self.user
        self.emp.save(update_fields=["user"])
        self.user.delete()
        self.emp.refresh_from_db()
        self.assertIsNone(self.emp.user)
        self.assertEqual(self.emp.name, "Priya")
```

Check the top of `apps/accounts/tests.py` — if `Employee` and `TestCase` are not already imported there, add:

```python
from django.test import TestCase

from apps.accounts.models import Employee
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python manage.py test apps.accounts.tests.EmployeeUserLinkTests -v 2`
Expected: FAIL — `AttributeError: 'Employee' object has no attribute 'user'` (or a `FieldError`).

- [ ] **Step 3: Write minimal implementation**

In `apps/accounts/models.py`, add the import at the top (the file currently imports only `logging`, `re`, and `django.db.models`):

```python
from django.conf import settings
```

Then add the field to `Employee`, directly after `is_active`:

```python
    # A person's dashboard login, when they have one. Managers do; most staff
    # do not — they sign in through the OTP portal, which resolves to this same
    # row. SET_NULL so removing a manager's login leaves the person and their
    # task history intact.
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="employee",
        help_text="Dashboard login for this person, if they have one.",
    )
```

- [ ] **Step 4: Generate and apply the migration**

Run: `python manage.py makemigrations accounts`
Expected: `Migrations for 'accounts': apps/accounts/migrations/0003_employee_user.py — Add field user to employee`

Run: `python manage.py migrate`
Expected: `Applying accounts.0003_employee_user... OK`

- [ ] **Step 5: Run test to verify it passes**

Run: `python manage.py test apps.accounts -v 2`
Expected: PASS — the three new tests plus every pre-existing accounts test.

- [ ] **Step 6: Commit**

```bash
git add apps/accounts/models.py apps/accounts/migrations/0003_employee_user.py apps/accounts/tests.py
git commit -m "feat: link an Employee to their dashboard login"
```

---

### Task 3: Managers responsible for a location

**Files:**
- Modify: `apps/locations/models.py:1` (imports) and the `Location` field block after `phone`
- Create: `apps/locations/migrations/0002_location_managers.py` (generated)
- Test: `apps/locations/tests.py` (create the file if it does not exist)

**Interfaces:**
- Consumes: nothing.
- Produces: `Location.managers` — `ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name="managed_locations")`. Task 6 renders it; Task 5 edits it. Nothing filters on it.

- [ ] **Step 1: Write the failing test**

Create (or append to) `apps/locations/tests.py`:

```python
from django.contrib.auth.models import User
from django.test import TestCase

from apps.locations.models import Location


class LocationManagerTests(TestCase):
    """Assigning a manager records responsibility. It must NOT filter data —
    managers see every location by design."""

    def setUp(self):
        self.site = Location.objects.create(
            name="North Clinic", address="1 North St", city="Testville", state="TX",
        )
        self.priya = User.objects.create_user(username="priya", password="pw")

    def test_a_location_starts_with_no_managers(self):
        self.assertEqual(self.site.managers.count(), 0)

    def test_assigning_a_manager_is_visible_from_both_sides(self):
        self.site.managers.add(self.priya)
        self.assertIn(self.priya, self.site.managers.all())
        self.assertIn(self.site, self.priya.managed_locations.all())

    def test_a_manager_can_run_more_than_one_site(self):
        south = Location.objects.create(
            name="South Clinic", address="2 South St", city="Testville", state="TX",
        )
        self.site.managers.add(self.priya)
        south.managers.add(self.priya)
        self.assertEqual(self.priya.managed_locations.count(), 2)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python manage.py test apps.locations -v 2`
Expected: FAIL — `AttributeError: 'Location' object has no attribute 'managers'`.

- [ ] **Step 3: Write minimal implementation**

In `apps/locations/models.py`, extend the first import line:

```python
from django.conf import settings
from django.db import models
```

Add to `Location`, after the `phone` field:

```python
    # Who is responsible for this site. Deliberately NOT a filter: managers see
    # every location's data (see the design doc). This drives display and
    # alert routing only.
    managers = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="managed_locations",
        help_text="Managers responsible for this site.",
    )
```

- [ ] **Step 4: Generate and apply the migration**

Run: `python manage.py makemigrations locations`
Expected: `Add field managers to location`

Run: `python manage.py migrate`
Expected: `Applying locations.0002_location_managers... OK`

- [ ] **Step 5: Run test to verify it passes**

Run: `python manage.py test apps.locations -v 2`
Expected: PASS — 3 tests.

- [ ] **Step 6: Commit**

```bash
git add apps/locations/models.py apps/locations/migrations/0002_location_managers.py apps/locations/tests.py
git commit -m "feat: record which managers are responsible for a location"
```

---

### Task 4: Manager accounts screen (Super Admin only)

**Files:**
- Modify: `apps/dashboard/views.py` (add views at the end of the file), `apps/dashboard/urls.py` (add four routes)
- Create: `templates/dashboard/users.html`, `templates/dashboard/user_form.html`
- Test: `apps/dashboard/test_admin_screens.py`

**Interfaces:**
- Consumes: `superuser_required` from Task 1; `Employee.user` from Task 2.
- Produces: URL names `dashboard:users`, `dashboard:user_create`, `dashboard:user_delete`, `dashboard:user_reset_password`. Task 6 links to `dashboard:users` from the nav.

- [ ] **Step 1: Write the failing test**

Create `apps/dashboard/test_admin_screens.py`:

```python
"""Super-Admin-only screens: managing manager logins and locations."""
from django.contrib.auth.models import User
from django.test import Client, TestCase

from apps.accounts.models import Employee
from apps.locations.models import Location


class ManagerAccountTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.boss = User.objects.create_superuser(
            username="raj", password="pw", email="raj@example.com",
        )
        self.manager = User.objects.create_user(username="priya", password="pw")
        self.client.force_login(self.boss)

    def test_managers_cannot_open_the_users_screen(self):
        self.client.force_login(self.manager)
        response = self.client.get("/dashboard/users/")
        self.assertRedirects(response, "/dashboard/")

    def test_super_admin_sees_every_login(self):
        response = self.client.get("/dashboard/users/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "priya")
        self.assertContains(response, "raj")

    def test_creating_a_manager(self):
        response = self.client.post("/dashboard/users/new/", {
            "username": "sam",
            "email": "sam@example.com",
            "password1": "a-good-long-passphrase",
            "password2": "a-good-long-passphrase",
        })
        self.assertRedirects(response, "/dashboard/users/")
        sam = User.objects.get(username="sam")
        self.assertFalse(sam.is_superuser)   # new logins are managers, never bosses
        self.assertTrue(sam.is_active)

    def test_creating_a_manager_can_link_an_employee(self):
        priya_emp = Employee.objects.create(
            name="Priya", phone="+15550009999",
            employee_type=Employee.Type.MANAGEMENT,
        )
        self.client.post("/dashboard/users/new/", {
            "username": "sam",
            "email": "",
            "password1": "a-good-long-passphrase",
            "password2": "a-good-long-passphrase",
            "employee": priya_emp.pk,
        })
        priya_emp.refresh_from_db()
        self.assertEqual(priya_emp.user.username, "sam")

    def test_mismatched_passwords_are_rejected(self):
        response = self.client.post("/dashboard/users/new/", {
            "username": "sam",
            "email": "",
            "password1": "a-good-long-passphrase",
            "password2": "something-else-entirely",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username="sam").exists())

    def test_removing_a_manager(self):
        response = self.client.post(f"/dashboard/users/{self.manager.pk}/delete/")
        self.assertRedirects(response, "/dashboard/users/")
        self.assertFalse(User.objects.filter(pk=self.manager.pk).exists())

    def test_removing_a_manager_keeps_their_employee_record(self):
        emp = Employee.objects.create(
            name="Priya", phone="+15550009999",
            employee_type=Employee.Type.MANAGEMENT, user=self.manager,
        )
        self.client.post(f"/dashboard/users/{self.manager.pk}/delete/")
        emp.refresh_from_db()
        self.assertIsNone(emp.user)
        self.assertEqual(emp.name, "Priya")

    def test_the_super_admin_cannot_delete_themselves(self):
        response = self.client.post(f"/dashboard/users/{self.boss.pk}/delete/")
        self.assertRedirects(response, "/dashboard/users/")
        self.assertTrue(User.objects.filter(pk=self.boss.pk).exists())

    def test_delete_rejects_get(self):
        response = self.client.get(f"/dashboard/users/{self.manager.pk}/delete/")
        self.assertEqual(response.status_code, 405)

    def test_resetting_a_password(self):
        self.client.post(f"/dashboard/users/{self.manager.pk}/reset-password/", {
            "new_password1": "a-fresh-long-passphrase",
            "new_password2": "a-fresh-long-passphrase",
        })
        self.manager.refresh_from_db()
        self.assertTrue(self.manager.check_password("a-fresh-long-passphrase"))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python manage.py test apps.dashboard.test_admin_screens.ManagerAccountTests -v 2`
Expected: FAIL — 404s, because none of the `/dashboard/users/` routes exist.

- [ ] **Step 3: Write the views**

Append to `apps/dashboard/views.py`:

```python
# --- Super Admin: manager accounts -------------------------------------------
# Only Raj sir reaches these. Managers are ordinary Users; nothing here can mint
# another superuser — that stays a shell-level act (createsuperuser).


@superuser_required
def user_list(request):
    users = User.objects.select_related("employee").order_by("-is_superuser", "username")
    return render(request, "dashboard/users.html", {
        "users": users,
        "unlinked_employees": Employee.objects.filter(user__isnull=True, is_active=True)
                                              .order_by("name"),
    })


@superuser_required
def user_create(request):
    form = UserCreationForm(request.POST or None)
    # Optional: attach this login to an existing person, so they can be
    # assigned tasks and texted as well as sign in.
    employees = Employee.objects.filter(user__isnull=True, is_active=True).order_by("name")
    if request.method == "POST" and form.is_valid():
        new_user = form.save(commit=False)
        new_user.email = request.POST.get("email", "").strip()
        new_user.save()
        emp_id = request.POST.get("employee")
        if emp_id:
            Employee.objects.filter(pk=emp_id, user__isnull=True).update(user=new_user)
        logger.info("Manager login created: %s by=%s", new_user.username, request.user)
        messages.success(request, f"Manager {new_user.username} added.")
        return redirect("dashboard:users")
    return render(request, "dashboard/user_form.html", {
        "form": form, "employees": employees, "action": "Add",
    })


@superuser_required
def user_delete(request, pk):
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)
    target = get_object_or_404(User, pk=pk)
    if target.pk == request.user.pk:
        messages.error(request, "You can't remove your own login.")
        return redirect("dashboard:users")
    username = target.username
    # Employee.user is SET_NULL, so the person and their task history survive.
    target.delete()
    logger.info("Manager login removed: %s by=%s", username, request.user)
    messages.success(request, f"Manager {username} removed.")
    return redirect("dashboard:users")


@superuser_required
def user_reset_password(request, pk):
    target = get_object_or_404(User, pk=pk)
    form = SetPasswordForm(target, request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        logger.info("Password reset for %s by=%s", target.username, request.user)
        messages.success(request, f"Password updated for {target.username}.")
        return redirect("dashboard:users")
    return render(request, "dashboard/user_form.html", {
        "form": form, "target": target, "action": "Reset password",
    })
```

Add these imports near the top of `apps/dashboard/views.py`, beside the existing
`from django.contrib.auth.models import User`:

```python
from django.contrib.auth.forms import SetPasswordForm, UserCreationForm

from apps.dashboard.permissions import superuser_required
```

- [ ] **Step 4: Add the routes**

In `apps/dashboard/urls.py`, add inside `urlpatterns`:

```python
    path("users/", views.user_list, name="users"),
    path("users/new/", views.user_create, name="user_create"),
    path("users/<int:pk>/delete/", views.user_delete, name="user_delete"),
    path("users/<int:pk>/reset-password/", views.user_reset_password, name="user_reset_password"),
```

- [ ] **Step 5: Write the templates**

Create `templates/dashboard/users.html`:

```html
{% extends "base.html" %}
{% block title %}Managers — Relay{% endblock %}

{% block content %}
<div class="d-flex align-items-center mb-4" style="gap:12px;flex-wrap:wrap;">
  <div style="flex:1;">
    <h2 class="page-title" style="margin-bottom:2px;">Managers</h2>
    <span class="section-label">Dashboard logins</span>
  </div>
  <a href="{% url 'dashboard:user_create' %}" class="relay-btn">Add manager</a>
</div>

<div style="background:#F1EADD;border:1px solid #E4DACB;">
  <table style="width:100%;border-collapse:collapse;">
    <thead>
      <tr>
        <th style="border-bottom:1px solid #E4DACB;padding:10px 14px;text-align:left;font-family:'IBM Plex Mono',monospace;font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:#6B5F54;">Login</th>
        <th style="border-bottom:1px solid #E4DACB;padding:10px 14px;text-align:left;font-family:'IBM Plex Mono',monospace;font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:#6B5F54;">Role</th>
        <th style="border-bottom:1px solid #E4DACB;padding:10px 14px;text-align:left;font-family:'IBM Plex Mono',monospace;font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:#6B5F54;">Person</th>
        <th style="border-bottom:1px solid #E4DACB;padding:10px 14px;text-align:right;font-family:'IBM Plex Mono',monospace;font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:#6B5F54;">Actions</th>
      </tr>
    </thead>
    <tbody>
      {% for u in users %}
      <tr>
        <td style="border-bottom:1px solid #E4DACB;padding:10px 14px;">{{ u.username }}{% if u.email %} <span style="color:#9A8D7E;">· {{ u.email }}</span>{% endif %}</td>
        <td style="border-bottom:1px solid #E4DACB;padding:10px 14px;">{% if u.is_superuser %}Super admin{% else %}Manager{% endif %}</td>
        <td style="border-bottom:1px solid #E4DACB;padding:10px 14px;">
          {% if u.employee %}<a href="{% url 'dashboard:employee_detail' u.employee.pk %}" style="color:#8A3A2E;">{{ u.employee.name }}</a>{% else %}<span style="color:#9A8D7E;">—</span>{% endif %}
        </td>
        <td style="border-bottom:1px solid #E4DACB;padding:10px 14px;text-align:right;">
          <a href="{% url 'dashboard:user_reset_password' u.pk %}" class="relay-btn" style="font-size:13px;padding:5px 10px;">Reset password</a>
          {% if u.pk != request.user.pk %}
          <form method="post" action="{% url 'dashboard:user_delete' u.pk %}" class="d-inline"
                data-confirm="Remove the login for {{ u.username }}? Their task history is kept.">
            {% csrf_token %}
            <button type="submit" class="relay-btn" style="color:#C1440E;font-size:13px;padding:5px 10px;">Remove</button>
          </form>
          {% endif %}
        </td>
      </tr>
      {% empty %}
      <tr><td colspan="4" style="padding:16px;color:#9A8D7E;">No logins yet.</td></tr>
      {% endfor %}
    </tbody>
  </table>
</div>
{% endblock %}
```

Create `templates/dashboard/user_form.html`:

```html
{% extends "base.html" %}
{% block title %}{{ action }} — Managers — Relay{% endblock %}

{% block content %}
<div class="d-flex align-items-center mb-4" style="gap:12px;">
  <a href="{% url 'dashboard:users' %}" class="relay-btn"
     style="font-family:'IBM Plex Mono',monospace;font-size:14px;padding:7px 14px;">← Back</a>
  <h2 class="page-title" style="margin-bottom:0;">{{ action }}{% if target %} · {{ target.username }}{% endif %}</h2>
</div>

<form method="post" style="max-width:520px;background:#F1EADD;border:1px solid #E4DACB;padding:20px 24px;">
  {% csrf_token %}
  {{ form.as_p }}

  {% if not target %}
  <p>
    <label for="id_email">Email</label>
    <input type="email" name="email" id="id_email" class="form-control">
  </p>
  <p>
    <label for="id_employee">Link to a person (optional)</label>
    <select name="employee" id="id_employee" class="form-control">
      <option value="">— not linked —</option>
      {% for emp in employees %}
      <option value="{{ emp.pk }}">{{ emp.name }} · {{ emp.get_employee_type_display }}</option>
      {% endfor %}
    </select>
    <span style="font-family:'IBM Plex Sans',sans-serif;font-size:12px;color:#9A8D7E;">
      Linking lets this manager be assigned tasks and texted, as well as sign in.
    </span>
  </p>
  {% endif %}

  <button type="submit" class="relay-btn">{{ action }}</button>
</form>
{% endblock %}
```

- [ ] **Step 6: Run test to verify it passes**

Run: `python manage.py test apps.dashboard.test_admin_screens.ManagerAccountTests -v 2`
Expected: PASS — 10 tests.

- [ ] **Step 7: Commit**

```bash
git add apps/dashboard/views.py apps/dashboard/urls.py apps/dashboard/test_admin_screens.py templates/dashboard/users.html templates/dashboard/user_form.html
git commit -m "feat: super admin can add, remove, and reset manager logins"
```

---

### Task 5: Location management screen (Super Admin only)

**Files:**
- Modify: `apps/dashboard/views.py` (append), `apps/dashboard/urls.py` (add three routes)
- Create: `templates/dashboard/locations.html`, `templates/dashboard/location_form.html`
- Test: `apps/dashboard/test_admin_screens.py` (append a second `TestCase` class)

**Interfaces:**
- Consumes: `superuser_required` (Task 1), `Location.managers` (Task 3).
- Produces: URL names `dashboard:locations`, `dashboard:location_create`, `dashboard:location_edit`, `dashboard:location_delete`. `location_edit` is where managers are assigned to a site.

- [ ] **Step 1: Write the failing test**

Append to `apps/dashboard/test_admin_screens.py`:

```python
class LocationAdminTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.boss = User.objects.create_superuser(
            username="raj", password="pw", email="raj@example.com",
        )
        self.manager = User.objects.create_user(username="priya", password="pw")
        self.site = Location.objects.create(
            name="North Clinic", address="1 North St", city="Testville", state="TX",
        )
        self.client.force_login(self.boss)

    def test_managers_cannot_open_the_locations_screen(self):
        self.client.force_login(self.manager)
        response = self.client.get("/dashboard/locations/")
        self.assertRedirects(response, "/dashboard/")

    def test_super_admin_sees_the_locations(self):
        response = self.client.get("/dashboard/locations/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "North Clinic")

    def test_creating_a_location(self):
        response = self.client.post("/dashboard/locations/new/", {
            "name": "South Clinic", "address": "2 South St",
            "city": "Testville", "state": "TX", "phone": "",
        })
        self.assertRedirects(response, "/dashboard/locations/")
        self.assertTrue(Location.objects.filter(name="South Clinic").exists())

    def test_assigning_a_manager_to_a_location(self):
        self.client.post(f"/dashboard/locations/{self.site.pk}/edit/", {
            "name": "North Clinic", "address": "1 North St",
            "city": "Testville", "state": "TX", "phone": "",
            "managers": [self.manager.pk],
        })
        self.assertIn(self.manager, self.site.managers.all())

    def test_removing_an_empty_location(self):
        response = self.client.post(f"/dashboard/locations/{self.site.pk}/delete/")
        self.assertRedirects(response, "/dashboard/locations/")
        self.assertFalse(Location.objects.filter(pk=self.site.pk).exists())

    def test_a_location_with_employees_is_not_removed(self):
        Employee.objects.create(
            name="Ada", phone="+15550001111",
            employee_type=Employee.Type.PROVIDER, location=self.site,
        )
        response = self.client.post(f"/dashboard/locations/{self.site.pk}/delete/")
        self.assertRedirects(response, "/dashboard/locations/")
        self.assertTrue(Location.objects.filter(pk=self.site.pk).exists())

    def test_location_delete_rejects_get(self):
        response = self.client.get(f"/dashboard/locations/{self.site.pk}/delete/")
        self.assertEqual(response.status_code, 405)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python manage.py test apps.dashboard.test_admin_screens.LocationAdminTests -v 2`
Expected: FAIL — 404 on `/dashboard/locations/`.

- [ ] **Step 3: Write the views**

Append to `apps/dashboard/views.py`:

```python
# --- Super Admin: locations ---------------------------------------------------


@superuser_required
def location_list(request):
    return render(request, "dashboard/locations.html", {
        "locations": Location.objects.prefetch_related("managers").order_by("name"),
    })


@superuser_required
def location_create(request):
    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        if not name:
            messages.error(request, "A location needs a name.")
        else:
            loc = Location.objects.create(
                name=name,
                address=request.POST.get("address", "").strip(),
                city=request.POST.get("city", "").strip(),
                state=request.POST.get("state", "").strip()[:2],
                phone=request.POST.get("phone", "").strip(),
            )
            logger.info("Location created: id=%d name=%s by=%s", loc.id, loc.name, request.user)
            messages.success(request, f"{loc.name} added.")
            return redirect("dashboard:locations")
    return render(request, "dashboard/location_form.html", {
        "action": "Add", "managers": User.objects.order_by("username"),
    })


@superuser_required
def location_edit(request, pk):
    loc = get_object_or_404(Location, pk=pk)
    if request.method == "POST":
        loc.name = request.POST.get("name", loc.name).strip()
        loc.address = request.POST.get("address", "").strip()
        loc.city = request.POST.get("city", "").strip()
        loc.state = request.POST.get("state", "").strip()[:2]
        loc.phone = request.POST.get("phone", "").strip()
        loc.save()
        # Responsibility only — this does not restrict what anyone can see.
        loc.managers.set(User.objects.filter(pk__in=request.POST.getlist("managers")))
        logger.info("Location updated: id=%d name=%s by=%s", loc.id, loc.name, request.user)
        messages.success(request, f"{loc.name} updated.")
        return redirect("dashboard:locations")
    return render(request, "dashboard/location_form.html", {
        "action": "Edit", "location": loc,
        "managers": User.objects.order_by("username"),
        "assigned_ids": list(loc.managers.values_list("id", flat=True)),
    })


@superuser_required
def location_delete(request, pk):
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)
    loc = get_object_or_404(Location, pk=pk)
    # Refuse rather than cascade: deleting a site should never silently take
    # employees, shifts, and task history with it.
    blockers = []
    employees = Employee.objects.filter(location=loc).count()
    if employees:
        blockers.append(f"{employees} employee(s)")
    tasks = Task.objects.filter(location=loc).count()
    if tasks:
        blockers.append(f"{tasks} task(s)")
    if blockers:
        messages.error(
            request,
            f"{loc.name} still has {' and '.join(blockers)}. Move them first.",
        )
        return redirect("dashboard:locations")
    name = loc.name
    loc.delete()
    logger.info("Location removed: %s by=%s", name, request.user)
    messages.success(request, f"{name} removed.")
    return redirect("dashboard:locations")
```

> **Note for the implementer:** `Task.objects.filter(location=loc)` matches the
> schema as it stands today. Plan B replaces `Task.location` with
> `Task.locations`; when that lands, this line becomes
> `Task.objects.filter(locations=loc)`. Plan B's task list includes that edit —
> do not pre-emptively write it here.

- [ ] **Step 4: Add the routes**

In `apps/dashboard/urls.py`, add beside the existing `locations/<int:pk>/` route:

```python
    path("locations/", views.location_list, name="locations"),
    path("locations/new/", views.location_create, name="location_create"),
    path("locations/<int:pk>/edit/", views.location_edit, name="location_edit"),
    path("locations/<int:pk>/delete/", views.location_delete, name="location_delete"),
```

- [ ] **Step 5: Write the templates**

Create `templates/dashboard/locations.html`:

```html
{% extends "base.html" %}
{% block title %}Locations — Relay{% endblock %}

{% block content %}
<div class="d-flex align-items-center mb-4" style="gap:12px;flex-wrap:wrap;">
  <div style="flex:1;">
    <h2 class="page-title" style="margin-bottom:2px;">Locations</h2>
    <span class="section-label">Sites and who runs them</span>
  </div>
  <a href="{% url 'dashboard:location_create' %}" class="relay-btn">Add location</a>
</div>

<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:14px;">
  {% for loc in locations %}
  <div style="background:#F1EADD;border:1px solid #E4DACB;padding:16px;">
    <a href="{% url 'dashboard:location_detail' loc.pk %}" style="font-family:'Spectral',serif;font-size:17px;font-weight:600;color:#2B2521;text-decoration:none;">{{ loc.name }}</a>
    <div style="font-family:'IBM Plex Sans',sans-serif;font-size:13px;color:#8A8073;margin-bottom:10px;">{{ loc.city }}, {{ loc.state }}</div>
    <div style="font-family:'IBM Plex Mono',monospace;font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:#9A8D7E;">Managed by</div>
    <div style="font-family:'IBM Plex Sans',sans-serif;font-size:14px;color:#2B2521;">
      {% for m in loc.managers.all %}{{ m.username }}{% if not forloop.last %}, {% endif %}{% empty %}<span style="color:#9A8D7E;">nobody yet</span>{% endfor %}
    </div>
    <div style="margin-top:12px;padding-top:10px;border-top:1px solid #E4DACB;display:flex;gap:8px;">
      <a href="{% url 'dashboard:location_edit' loc.pk %}" class="relay-btn" style="font-size:13px;padding:5px 10px;">Edit</a>
      <form method="post" action="{% url 'dashboard:location_delete' loc.pk %}" class="d-inline"
            data-confirm="Remove {{ loc.name }}?">
        {% csrf_token %}
        <button type="submit" class="relay-btn" style="color:#C1440E;font-size:13px;padding:5px 10px;">Remove</button>
      </form>
    </div>
  </div>
  {% empty %}
  <p style="color:#9A8D7E;">No locations yet.</p>
  {% endfor %}
</div>
{% endblock %}
```

Create `templates/dashboard/location_form.html`:

```html
{% extends "base.html" %}
{% block title %}{{ action }} location — Relay{% endblock %}

{% block content %}
<div class="d-flex align-items-center mb-4" style="gap:12px;">
  <a href="{% url 'dashboard:locations' %}" class="relay-btn"
     style="font-family:'IBM Plex Mono',monospace;font-size:14px;padding:7px 14px;">← Back</a>
  <h2 class="page-title" style="margin-bottom:0;">{{ action }} location</h2>
</div>

<form method="post" style="max-width:520px;background:#F1EADD;border:1px solid #E4DACB;padding:20px 24px;">
  {% csrf_token %}
  <p><label for="id_name">Name</label>
     <input type="text" name="name" id="id_name" class="form-control" required value="{{ location.name|default:'' }}"></p>
  <p><label for="id_address">Address</label>
     <input type="text" name="address" id="id_address" class="form-control" value="{{ location.address|default:'' }}"></p>
  <p><label for="id_city">City</label>
     <input type="text" name="city" id="id_city" class="form-control" value="{{ location.city|default:'' }}"></p>
  <p><label for="id_state">State</label>
     <input type="text" name="state" id="id_state" class="form-control" maxlength="2" value="{{ location.state|default:'' }}"></p>
  <p><label for="id_phone">Phone</label>
     <input type="text" name="phone" id="id_phone" class="form-control" value="{{ location.phone|default:'' }}"></p>

  {% if location %}
  <p><label>Managers responsible</label></p>
  {% for m in managers %}
  <label style="display:block;font-family:'IBM Plex Sans',sans-serif;font-size:14px;">
    <input type="checkbox" name="managers" value="{{ m.pk }}"
           {% if m.pk in assigned_ids %}checked{% endif %}> {{ m.username }}{% if m.is_superuser %} (super admin){% endif %}
  </label>
  {% endfor %}
  <span style="font-family:'IBM Plex Sans',sans-serif;font-size:12px;color:#9A8D7E;">
    Managers see every location's data. This records who is responsible for this one.
  </span>
  {% endif %}

  <div style="margin-top:16px;"><button type="submit" class="relay-btn">{{ action }}</button></div>
</form>
{% endblock %}
```

- [ ] **Step 6: Run test to verify it passes**

Run: `python manage.py test apps.dashboard.test_admin_screens -v 2`
Expected: PASS — 17 tests across both classes.

- [ ] **Step 7: Commit**

```bash
git add apps/dashboard/views.py apps/dashboard/urls.py apps/dashboard/test_admin_screens.py templates/dashboard/locations.html templates/dashboard/location_form.html
git commit -m "feat: super admin can add, edit, and remove locations and assign managers"
```

---

### Task 6: Role-aware navigation

**Files:**
- Modify: `templates/base.html:857-887` (the `.sidebar-nav` block) and `templates/base.html:888-894` (the `.sidebar-footer`)
- Test: `apps/dashboard/test_admin_screens.py` (append a third `TestCase` class)

**Interfaces:**
- Consumes: URL names from Tasks 4 and 5.
- Produces: nothing consumed by later tasks.

- [ ] **Step 1: Write the failing test**

Append to `apps/dashboard/test_admin_screens.py`:

```python
class RoleNavigationTests(TestCase):
    """Managers must not see admin-only nav entries — a link they cannot use
    is a support call waiting to happen."""

    def setUp(self):
        self.client = Client()
        self.boss = User.objects.create_superuser(
            username="raj", password="pw", email="raj@example.com",
        )
        self.manager = User.objects.create_user(username="priya", password="pw")

    def test_super_admin_sees_the_admin_links(self):
        self.client.force_login(self.boss)
        response = self.client.get("/dashboard/")
        self.assertContains(response, 'href="/dashboard/users/"')
        self.assertContains(response, 'href="/dashboard/locations/"')

    def test_manager_does_not_see_the_admin_links(self):
        self.client.force_login(self.manager)
        response = self.client.get("/dashboard/")
        self.assertNotContains(response, 'href="/dashboard/users/"')
        self.assertNotContains(response, 'href="/dashboard/locations/"')

    def test_the_footer_names_the_role(self):
        self.client.force_login(self.manager)
        response = self.client.get("/dashboard/")
        self.assertContains(response, "Manager")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python manage.py test apps.dashboard.test_admin_screens.RoleNavigationTests -v 2`
Expected: FAIL — `test_super_admin_sees_the_admin_links` cannot find the links.

- [ ] **Step 3: Add the nav block**

In `templates/base.html`, immediately before the `{% if debug %}` block inside `.sidebar-nav`, insert:

```html
      {% if user.is_superuser %}
      <hr class="sidebar-divider">
      <a class="nav-link {% if request.resolver_match.url_name == 'users' %}active{% endif %}" href="{% url 'dashboard:users' %}">
        <i class="bi bi-person-badge"></i>Managers
      </a>
      <a class="nav-link {% if 'location' in request.resolver_match.url_name %}active{% endif %}" href="{% url 'dashboard:locations' %}">
        <i class="bi bi-building"></i>Locations
      </a>
      {% endif %}
```

- [ ] **Step 4: Name the role in the footer**

In `templates/base.html`, replace the `.sidebar-footer` user line:

```html
      <span class="user-name">{{ user.get_full_name|default:user.username }}</span>
```

with:

```html
      <span class="user-name">{{ user.get_full_name|default:user.username }}</span>
      <span class="user-role" style="display:block;font-family:'IBM Plex Mono',monospace;font-size:10px;text-transform:uppercase;letter-spacing:.06em;color:#9A8D7E;">
        {% if user.is_superuser %}Super admin{% else %}Manager{% endif %}
      </span>
```

- [ ] **Step 5: Run test to verify it passes**

Run: `python manage.py test apps.dashboard.test_admin_screens.RoleNavigationTests -v 2`
Expected: PASS — 3 tests.

- [ ] **Step 6: Run the whole suite**

Run: `python manage.py test`
Expected: OK, with no failures. The count should be 230 (today's baseline) plus the tests added by Tasks 1–6.

- [ ] **Step 7: Commit**

```bash
git add templates/base.html apps/dashboard/test_admin_screens.py
git commit -m "feat: hide super-admin nav from managers and label the role"
```

---

### Task 7: Promote the existing account and document the roles

**Files:**
- Modify: `CLAUDE.md` if it exists at the repo root, otherwise create `docs/roles.md`
- Test: none — this task is documentation plus a one-off data step.

**Interfaces:**
- Consumes: everything above.
- Produces: nothing.

- [ ] **Step 1: Make the existing admin account the Super Admin**

The dashboard currently has one login (`admin`, referenced by the DEBUG-only
`debug_login` view at `apps/dashboard/views.py:45`). It must be flagged as the
Super Admin, or nobody can reach the new screens.

Run:

```bash
python manage.py shell -c "
from django.contrib.auth.models import User
u = User.objects.get(username='admin')
u.is_superuser = True
u.is_staff = True
u.save()
print(u.username, u.is_superuser)
"
```

Expected: `admin True`

- [ ] **Step 2: Write the role note**

Create `docs/roles.md`:

```markdown
# Roles

| Role | How it is stored | Can do |
|---|---|---|
| Super Admin (Raj sir) | `User.is_superuser = True` | Everything, plus add/remove manager logins, add/remove locations, assign managers to locations |
| Manager | any other active `User` | Everything else — all locations' data, no admin screens |
| Employee | `Employee` row, no `User` | Their own texted task links; the OTP portal (Plan C) |

A person who both manages and receives work has an `Employee` row (name, phone)
whose `user` field points at their login. The link is optional in both
directions.

There is deliberately no Role model, no Group, and no Permission matrix: the
system has exactly two dashboard roles and Django already stores that
distinction. Adding a third dashboard role is the moment to revisit this — not
before.

Managers are **not** restricted by location. `Location.managers` records
responsibility for display and alert routing; it does not filter any queryset.
```

- [ ] **Step 3: Commit**

```bash
git add docs/roles.md
git commit -m "docs: how roles are stored and what each one can do"
```

---

## What Plan A deliberately leaves out

- **Location-scoped filtering.** Requirement 3 says managers see everything.
  `Location.managers` exists for display and future alert routing only.
- **A password-reset email flow.** The Super Admin sets a new password directly.
  Email delivery is configured for admin alerts only.
- **Making another superuser from the UI.** Promotion stays a shell act
  (`createsuperuser`), so a compromised manager session cannot mint a boss.
- **Employee logins.** That is Plan C (phone + OTP portal).
- **Task transfer, subtasks, watchers, multi-location tasks.** That is Plan B.

## Next plans

- **Plan B — Task delegation:** `link_version` token invalidation, `TaskAssignment`
  trail, transfer view, `Task.locations` M2M with data migration, `Task.parent`
  subtasks with confirm-then-close, `TaskWatcher` subscriptions.
- **Plan C — Employee portal and motion:** `EmployeeOtp`, `/portal/` login and
  home, `@employee_required`, plus the CSS motion pass.
