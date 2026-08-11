import logging

from django.http import Http404
from django.shortcuts import render
from django.utils import timezone

from .alerts import send_task_admin_alert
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
                send_task_admin_alert(task, "blocked")

    return render(request, "tasks/task_page.html", {"task": task, "error": error})
