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
