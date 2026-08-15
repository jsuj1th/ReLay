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

    def test_detail_shows_what_the_employee_submitted(self):
        """The manager must be able to read the can't-do reason and the
        notes. The reason used to live only in a title= tooltip — invisible in
        practice — and the notes were rendered nowhere at all. Both now sit
        on the task detail page, which the list links to.
        """
        blocked = Task.objects.create(
            title="Blocked one", employee=self.emp, due_date=timezone.localdate(),
            status=Task.Status.BLOCKED, blocked_reason="Supply closet is locked",
        )
        done = Task.objects.create(
            title="Done one", employee=self.emp, due_date=timezone.localdate(),
            status=Task.Status.DONE, notes="Restocked both shelves",
        )
        # Readable in full on each task's own page…
        self.assertContains(self.client.get(f"/dashboard/tasks/{blocked.pk}/"),
                            "Supply closet is locked")
        self.assertContains(self.client.get(f"/dashboard/tasks/{done.pk}/"),
                            "Restocked both shelves")
        # …and reachable: the list links every task to its detail page.
        r = self.client.get("/dashboard/tasks/")
        self.assertContains(r, f"/dashboard/tasks/{blocked.pk}/")
        self.assertContains(r, f"/dashboard/tasks/{done.pk}/")

    def test_employee_detail_shows_the_cant_do_reason(self):
        Task.objects.create(
            title="Blocked one", employee=self.emp, due_date=timezone.localdate(),
            status=Task.Status.BLOCKED, blocked_reason="Supply closet is locked",
        )
        r = self.client.get(f"/dashboard/employees/{self.emp.pk}/")
        self.assertContains(r, "Supply closet is locked")

    def test_create_saves_the_task_and_texts_the_employee(self):
        with patch("apps.dashboard.views.notify_task_assigned") as notify:
            r = self.client.post("/dashboard/tasks/new/", self.form_data())
        self.assertEqual(r.status_code, 302)
        task = Task.objects.get(title="Restock room 3")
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

    def test_blank_due_date_and_notify_time_default_to_tomorrow_9am(self):
        with patch("apps.dashboard.views.notify_task_assigned"):
            self.client.post("/dashboard/tasks/new/",
                             self.form_data(due_date="", notify_time=""))
        task = Task.objects.get(title="Restock room 3")
        self.assertEqual(task.due_date, timezone.localdate() + timedelta(days=1))
        self.assertEqual(task.notify_time, time(9, 0))

    def test_resend_texts_the_task_again(self):
        task = Task.objects.create(title="Restock room 3", employee=self.emp,
                                   due_date=timezone.localdate())
        with patch("apps.dashboard.views.notify_task_assigned") as notify:
            r = self.client.post(f"/dashboard/tasks/{task.pk}/resend/")
        notify.assert_called_once_with(task)
        self.assertEqual(r.status_code, 302)

    def test_notify_time_must_be_on_a_half_hour(self):
        """step=1800 is only a browser hint — the server rejects odd minutes."""
        with patch("apps.dashboard.views.notify_task_assigned"):
            r = self.client.post("/dashboard/tasks/new/",
                                 self.form_data(notify_time="08:17"))
        self.assertEqual(r.status_code, 200)          # re-rendered with the error
        self.assertContains(r, "minutes must be 00 or 30")
        self.assertFalse(Task.objects.filter(title="Restock room 3").exists())

    def test_notify_time_accepts_half_hours(self):
        for value, expected in (("08:00", time(8, 0)), ("08:30", time(8, 30))):
            Task.objects.all().delete()
            with patch("apps.dashboard.views.notify_task_assigned"):
                self.client.post("/dashboard/tasks/new/",
                                 self.form_data(notify_time=value))
            task = Task.objects.get(title="Restock room 3")
            self.assertEqual(task.notify_time, expected)

    def test_location_follows_the_employee(self):
        """No location field on the form — each task lands where its person works,
        so a batch spanning sites records the right one per copy."""
        from apps.locations.models import Location
        rrp = Location.objects.create(name="RRP", address="a", city="c", state="TX")
        pcrr = Location.objects.create(name="PCRR", address="b", city="c", state="TX")
        self.emp.location = rrp
        self.emp.save()
        other = Employee.objects.create(
            name="Shelby", phone="+15550009999",
            employee_type=Employee.Type.PROVIDER, location=pcrr,
        )
        with patch("apps.dashboard.views.notify_task_assigned"):
            self.client.post("/dashboard/tasks/new/",
                             self.form_data(employees=[self.emp.id, other.id]))
        by_name = {t.employee.name: t.location for t in Task.objects.all()}
        self.assertEqual(by_name["Ada"], rrp)
        self.assertEqual(by_name["Shelby"], pcrr)

    def test_multi_site_employee_must_be_given_a_location(self):
        from apps.locations.models import EmployeeLocation, Location
        rrp = Location.objects.create(name="RRP", address="a", city="c", state="TX")
        pcrr = Location.objects.create(name="PCRR", address="b", city="c", state="TX")
        roamer = Employee.objects.create(
            name="Woody", phone="+15550008888", employee_type=Employee.Type.FRONT_DESK,
        )
        EmployeeLocation.objects.create(employee=roamer, location=rrp, is_primary=True)
        EmployeeLocation.objects.create(employee=roamer, location=pcrr)

        with patch("apps.dashboard.views.notify_task_assigned"):
            r = self.client.post("/dashboard/tasks/new/",
                                 self.form_data(employees=[roamer.id]))
        self.assertEqual(Task.objects.count(), 0)
        self.assertContains(r, "works at more than one location")

        with patch("apps.dashboard.views.notify_task_assigned"):
            self.client.post("/dashboard/tasks/new/", self.form_data(
                employees=[roamer.id], **{f"location_for_{roamer.id}": pcrr.id}))
        self.assertEqual(Task.objects.get().location, pcrr)

    def test_assignment_texts_immediately_even_when_due_later(self):
        """A task text carries the link the employee acts on, so it must not sit
        in the batch window — future-dated assignments send now too."""
        from apps.messaging.models import NotificationQueue
        with patch("apps.messaging.notifications.send_sms", return_value=True) as send:
            self.client.post("/dashboard/tasks/new/",
                             self.form_data(due_date=(timezone.localdate()
                                                      + timedelta(days=9)).isoformat()))
        send.assert_called_once()
        notif = NotificationQueue.objects.get(
            notification_type=NotificationQueue.NotificationType.TASK_ASSIGNED)
        self.assertTrue(notif.is_sent)
