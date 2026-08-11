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
