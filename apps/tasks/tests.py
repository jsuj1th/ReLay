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
