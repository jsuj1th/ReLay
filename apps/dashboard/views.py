import calendar
import json
import logging
from datetime import date, timedelta
from django.core import signing
from django.http import Http404
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.models import User
from django.contrib.auth.forms import SetPasswordForm, UserCreationForm
from django.contrib import messages
from django.http import JsonResponse
from django.utils import timezone
from django.db.models import Q
from django.conf import settings

from apps.accounts.models import Employee
from apps.locations.models import Location, EmployeeLocation
from apps.leaves.models import Leave
from apps.messaging.models import SmsLog
from apps.messaging.sms import send_sms
from apps.leaves.ratio import get_active_counts
from apps.shifts.models import Shift
from apps.messaging.notifications import notify_task_assigned
from apps.tasks.models import Task
from apps.dashboard.forms import ShiftForm, AdminContactForm, TaskForm, TaskCreateForm
from apps.dashboard.permissions import superuser_required

logger = logging.getLogger(__name__)


def login_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard:overview")
    if request.method == "POST":
        username = request.POST.get("username", "")
        password = request.POST.get("password", "")
        user = authenticate(request, username=username, password=password)
        if user:
            login(request, user)
            return redirect(request.GET.get("next", "dashboard:overview"))
        messages.error(request, "Invalid username or password.")
    return render(request, "registration/login.html", {"debug": settings.DEBUG})


def debug_login(request):
    """DEBUG MODE ONLY: Skip login as admin user for development."""
    if not settings.DEBUG:
        return redirect("dashboard:login")

    admin_user = User.objects.filter(username='admin').first()
    if admin_user:
        login(request, admin_user)
        return redirect(request.GET.get("next", "dashboard:overview"))

    messages.error(request, "Admin user not found.")
    return redirect("dashboard:login")


def logout_view(request):
    logout(request)
    return redirect("dashboard:login")


# Card accent per staffing status, so the template renders one card, not four.
STAFFING_BADGE = {
    "good": ("#5F7A52", "Good"),
    "warning": ("#C98B3A", "Warning"),
    "critical": ("#8A3A2E", "Critical"),
    "unscheduled": ("#9A8D7E", "Not scheduled"),
}


@login_required
def overview(request):
    logger.debug("overview: user=%s", request.user)
    today = timezone.localdate()
    locations = Location.objects.all()
    location_data = []
    # Who is actually on duty today, not who could be: the ratio helper counts
    # the whole roster on an unscheduled day, which reads here as staffing that
    # doesn't exist. One query for which locations have any shift today.
    scheduled_locations = set(
        Shift.objects.filter(date=today).values_list("employee__location_id", flat=True)
    )
    for loc in locations:
        p, ma = get_active_counts(loc.id, today, today, count_unscheduled=False)
        if loc.id not in scheduled_locations:
            status = "unscheduled"
        elif ma == 0 or p * 2 > ma * 3:
            status = "critical"
        elif p > ma:
            status = "warning"
        else:
            status = "good"
        pending_count = Leave.objects.filter(
            employee__location=loc,
            status=Leave.Status.PENDING,
        ).count()
        color, label = STAFFING_BADGE[status]
        location_data.append({
            "location": loc,
            "providers": p,
            "mas": ma,
            "status": status,
            "color": color,
            "label": label,
            "pending_count": pending_count,
        })

    recent_leaves = Leave.objects.select_related("employee", "employee__location").order_by("-created_at")[:10]
    return render(request, "dashboard/overview.html", {
        "location_data": location_data,
        "recent_leaves": recent_leaves,
        "today": today,
    })


@login_required
def employee_list(request):
    qs = Employee.objects.select_related("location").prefetch_related(
        "employee_locations__location"
    ).all()
    type_filter = request.GET.get("type", "")
    location_filter = request.GET.get("location", "")
    if type_filter:
        qs = qs.filter(employee_type=type_filter)
    if location_filter:
        # Match direct-location employees AND shared ones linked via EmployeeLocation.
        qs = qs.filter(
            Q(location_id=location_filter)
            | Q(employee_locations__location_id=location_filter)
        ).distinct()

    today = timezone.localtime()
    week_ago = today - timedelta(days=7)
    month_ago = today - timedelta(days=30)

    # Add leave statistics to each employee
    employees_with_stats = []
    for emp in qs:
        leaves_week = Leave.objects.filter(
            employee=emp,
            end_date__gte=week_ago,
            start_date__lte=today,
            status__in=[Leave.Status.APPROVED, Leave.Status.EXTREME],
        ).count()
        leaves_month = Leave.objects.filter(
            employee=emp,
            end_date__gte=month_ago,
            start_date__lte=today,
            status__in=[Leave.Status.APPROVED, Leave.Status.EXTREME],
        ).count()
        leaves_total = Leave.objects.filter(
            employee=emp,
            status__in=[Leave.Status.APPROVED, Leave.Status.EXTREME],
        ).count()
        employees_with_stats.append({
            "emp": emp,
            "leaves_week": leaves_week,
            "leaves_month": leaves_month,
            "leaves_total": leaves_total,
        })

    locations = Location.objects.all()
    return render(request, "dashboard/employees.html", {
        "employees": employees_with_stats,
        "locations": locations,
        "type_filter": type_filter,
        "location_filter": location_filter,
        "employee_types": Employee.Type.choices,
    })


@login_required
def employee_create(request):
    locations = Location.objects.all()
    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        phone = Employee.normalize_phone(request.POST.get("phone", "").strip())
        emp_type = request.POST.get("employee_type", "")
        location_id = request.POST.get("location_id") or None
        shared_location_ids = request.POST.getlist("shared_location_ids")

        if not name or not phone or not emp_type:
            messages.error(request, "Name, phone, and type are required.")
            return render(request, "dashboard/employee_form.html", {"locations": locations, "action": "Add"})

        if Employee.objects.filter(phone=phone).exists():
            messages.error(request, f"Phone number {phone} is already registered.")
            return render(request, "dashboard/employee_form.html", {"locations": locations, "action": "Add"})

        is_location_specific = emp_type in (Employee.Type.PROVIDER, Employee.Type.MEDICAL_ASSISTANT)
        if is_location_specific and not location_id:
            messages.error(request, "Providers and Medical Assistants must be assigned to a location.")
            return render(request, "dashboard/employee_form.html", {"locations": locations, "action": "Add"})

        emp = Employee.objects.create(
            name=name,
            phone=phone,
            employee_type=emp_type,
            location_id=location_id if is_location_specific else None,
        )
        logger.info("Employee created: id=%d name=%s", emp.id, emp.name)

        # Extra locations — any type may work at more than one site. For
        # providers/MAs the FK above stays their home location (ratio anchor).
        for i, loc_id in enumerate(shared_location_ids):
            if str(loc_id) == str(emp.location_id):
                continue
            EmployeeLocation.objects.get_or_create(
                employee=emp,
                location_id=loc_id,
                defaults={"is_primary": i == 0 and not emp.location_id},
            )

        messages.success(request, f"Employee {emp.name} added successfully.")
        return redirect("dashboard:employees")

    return render(request, "dashboard/employee_form.html", {"locations": locations, "action": "Add"})


@login_required
def employee_edit(request, pk):
    emp = get_object_or_404(Employee, pk=pk)
    locations = Location.objects.all()
    # Home location counts as an assigned location too — the list shows it, so
    # the checkboxes must as well. Saving skips it (the FK owns it).
    current_shared = list(emp.employee_locations.values_list("location_id", flat=True))
    if emp.location_id and emp.location_id not in current_shared:
        current_shared.append(emp.location_id)

    if request.method == "POST":
        emp.name = request.POST.get("name", emp.name).strip()
        phone = Employee.normalize_phone(request.POST.get("phone", emp.phone).strip())
        emp_type = request.POST.get("employee_type", emp.employee_type)
        location_id = request.POST.get("location_id") or None
        shared_location_ids = request.POST.getlist("shared_location_ids")
        emp.is_active = request.POST.get("is_active") == "on"

        if Employee.objects.filter(phone=phone).exclude(pk=pk).exists():
            messages.error(request, f"Phone number {phone} is already used by another employee.")
        else:
            emp.phone = phone
            emp.employee_type = emp_type
            is_location_specific = emp_type in (Employee.Type.PROVIDER, Employee.Type.MEDICAL_ASSISTANT)
            emp.location_id = location_id if is_location_specific else None
            emp.save()
            logger.info("Employee updated: id=%d name=%s", emp.id, emp.name)

            # Update extra locations (all types; home location kept on the FK)
            emp.employee_locations.all().delete()
            for i, loc_id in enumerate(shared_location_ids):
                if str(loc_id) == str(emp.location_id):
                    continue
                EmployeeLocation.objects.get_or_create(
                    employee=emp,
                    location_id=loc_id,
                    defaults={"is_primary": i == 0 and not emp.location_id},
                )

            messages.success(request, f"Employee {emp.name} updated.")
            return redirect("dashboard:employees")

    return render(request, "dashboard/employee_form.html", {
        "employee": emp,
        "locations": locations,
        "current_shared": current_shared,
        "action": "Edit",
    })


@login_required
def employee_toggle_active(request, pk):
    """Soft-delete: deactivate an active employee (or restore an inactive one).

    Deactivating drops them from ratio counts, shift assignment, and leave
    dropdowns while preserving all leave/SMS history — reversible via restore.
    """
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)

    emp = get_object_or_404(Employee, pk=pk)
    emp.is_active = not emp.is_active
    emp.save(update_fields=["is_active"])
    action = "restored" if emp.is_active else "removed"
    logger.info("Employee %s: id=%d name=%s by=%s", action, emp.id, emp.name, request.user)
    messages.success(request, f"{emp.name} {action}.")
    return redirect("dashboard:employees")


@login_required
def leave_list(request):
    qs = Leave.objects.select_related("employee", "employee__location").prefetch_related(
        "employee__employee_locations__location"
    )
    status_filter = request.GET.get("status", "")
    location_filter = request.GET.get("location", "")
    period_filter = request.GET.get("period", "")

    if status_filter:
        qs = qs.filter(status=status_filter)
    if location_filter:
        # Include shared employees linked via EmployeeLocation, not just direct FK.
        qs = qs.filter(
            Q(employee__location_id=location_filter)
            | Q(employee__employee_locations__location_id=location_filter)
        ).distinct()

    today = timezone.localdate()
    if period_filter == "week":
        cutoff = today - timedelta(days=7)
        qs = qs.filter(end_date__gte=cutoff, start_date__lte=today)
    elif period_filter == "month":
        cutoff = today - timedelta(days=30)
        qs = qs.filter(end_date__gte=cutoff, start_date__lte=today)

    locations = Location.objects.all()
    return render(request, "dashboard/leaves.html", {
        "leaves": qs.order_by("-created_at")[:200],
        "locations": locations,
        "status_filter": status_filter,
        "location_filter": location_filter,
        "period_filter": period_filter,
        "leave_statuses": Leave.Status.choices,
    })


@login_required
def leave_decision(request, pk):
    """Manager manually approves or rejects a leave."""
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)

    leave = get_object_or_404(Leave, pk=pk)
    action = request.POST.get("action")
    note = request.POST.get("note", "")

    if action not in ("approve", "reject"):
        messages.error(request, "Invalid action.")
        return redirect("dashboard:leaves")

    old_status = leave.status
    if action == "approve":
        leave.status = Leave.Status.APPROVED
        # Count before saving — Leave.save() deletes these shifts.
        clashing = Shift.objects.filter(
            employee_id=leave.employee_id,
            date__gte=leave.start_date,
            date__lte=leave.end_date,
        ).count()
    else:
        leave.status = Leave.Status.REJECTED

    if note:
        leave.internal_note = note
    leave.approved_by = request.user
    leave.save()
    logger.info("Leave action: id=%d action=%s by=%s", leave.id, action, request.user)

    # Notify employee via SMS using new notification system
    from apps.messaging.notifications import notify_leave_approved, notify_leave_rejected

    if action == "approve":
        notify_leave_approved(leave, send_immediately=True)
    else:
        notify_leave_rejected(leave, send_immediately=True)

    note_msg = ""
    if action == "approve" and clashing:
        note_msg = f" {clashing} scheduled shift(s) removed from the schedule."

    messages.success(request, f"Leave {leave.status.lower()} and employee notified via SMS.{note_msg}")
    return redirect("dashboard:leaves")


@login_required
def sms_log_list(request):
    phone = request.GET.get("phone")

    # Thread view: the full conversation with one number, oldest-first (chat order).
    if phone:
        thread = (
            SmsLog.objects.filter(from_phone=phone)
            .select_related("employee", "leave")
            .order_by("created_at")
        )
        employee = next((log.employee for log in thread if log.employee), None)
        return render(request, "dashboard/sms_thread.html", {
            "phone": phone,
            "employee": employee,
            "logs": thread,
        })

    # Conversation list: one row per number, most recent activity first.
    logs = SmsLog.objects.select_related("employee").order_by("-created_at")[:1000]
    conversations = {}
    for log in logs:
        convo = conversations.get(log.from_phone)
        if convo is None:
            # First (newest) row for this number sets the preview + timestamp.
            conversations[log.from_phone] = {
                "phone": log.from_phone,
                "employee": log.employee,
                "last_time": log.created_at,
                "preview": log.outbound_msg or log.inbound_msg or "",
                "count": 1,
            }
        else:
            convo["count"] += 1
            if convo["employee"] is None and log.employee:
                convo["employee"] = log.employee
    return render(request, "dashboard/sms_logs.html", {
        "conversations": list(conversations.values()),
    })


@login_required
def location_detail(request, pk):
    location = get_object_or_404(Location, pk=pk)
    today = timezone.localdate()
    p, ma = get_active_counts(location.id, today, today)

    providers = Employee.objects.filter(location=location, employee_type=Employee.Type.PROVIDER, is_active=True)
    mas = Employee.objects.filter(location=location, employee_type=Employee.Type.MEDICAL_ASSISTANT, is_active=True)
    shared_emps = EmployeeLocation.objects.filter(location=location).select_related("employee")
    recent_leaves = Leave.objects.filter(employee__location=location).select_related("employee").order_by("-created_at")[:20]

    return render(request, "dashboard/location_detail.html", {
        "location": location,
        "providers": providers,
        "mas": mas,
        "shared_emps": shared_emps,
        "recent_leaves": recent_leaves,
        "active_providers": p,
        "active_mas": ma,
        "today": today,
    })


@login_required
def shift_day(request):
    today = timezone.localdate()
    location_id = request.GET.get("location", "")
    date_str = request.GET.get("date", "")
    try:
        selected_date = date.fromisoformat(date_str) if date_str else today
    except ValueError:
        messages.error(request, "Invalid date; showing today instead.")
        selected_date = today

    locations = Location.objects.all()
    selected_location = None
    employees = Employee.objects.none()
    shifts_by_employee = {}

    if location_id:
        try:
            selected_location = get_object_or_404(Location, pk=int(location_id))
        except ValueError:
            selected_location = None
    if selected_location:
        employees = Employee.objects.filter(
            location=selected_location,
            employee_type__in=[Employee.Type.PROVIDER, Employee.Type.MEDICAL_ASSISTANT],
            is_active=True,
        ).order_by("name")
        day_shifts = Shift.objects.filter(
            employee__in=employees, date=selected_date
        ).select_related("employee")
        for shift in day_shifts:
            shifts_by_employee.setdefault(shift.employee_id, []).append(shift)

    rows = [
        {"employee": emp, "shifts": shifts_by_employee.get(emp.id, [])}
        for emp in employees
    ]

    from apps.messaging.models import NotificationSetting
    return render(request, "dashboard/shifts.html", {
        "locations": locations,
        "selected_location": selected_location,
        "selected_date": selected_date,
        "rows": rows,
        "today": today,
        "shift_sms_enabled": NotificationSetting.load().shift_sms_enabled,
    })


@login_required
def combined_schedule(request):
    """All locations at once for one week (Mon–Sat): locations as rows, days as
    columns, everyone scheduled in each cell, color-coded by confirmation."""
    today = timezone.localdate()
    try:
        week_date = date.fromisoformat(request.GET["date"]) if request.GET.get("date") else today
    except (ValueError, KeyError):
        week_date = today
    week_start = week_date - timedelta(days=week_date.weekday())  # Monday
    # Previous Saturday first, then Mon–Sat of the selected week (Sunday is skipped,
    # so filter on the exact dates rather than a range).
    days = [week_start - timedelta(days=2)] + [week_start + timedelta(days=i) for i in range(6)]

    shifts = (
        Shift.objects.filter(date__in=days, employee__is_active=True)
        .select_related("employee", "employee__location", "location")
        .prefetch_related("employee__employee_locations__location")
        .order_by("employee__employee_type", "employee__name", "start_time")
    )

    locations = list(Location.objects.all().order_by("name"))
    grid = {loc.id: {d: [] for d in days} for loc in locations}
    unassigned = {d: [] for d in days}
    for s in shifts:
        loc = s.site  # the shift's own location, falling back to the employee's
        bucket = grid[loc.id] if (loc and loc.id in grid) else unassigned
        bucket[s.date].append(s)

    # Who can be assigned at each location: its own providers/MAs plus shared staff
    # linked to it. Leave conflicts are rejected server-side by api_add_shift.
    assignable = {loc.id: [] for loc in locations}
    for emp in (
        Employee.objects.filter(is_active=True)
        .prefetch_related("employee_locations")
        .order_by("employee_type", "name")
    ):
        loc_ids = {el.location_id for el in emp.employee_locations.all()}
        if emp.location_id:
            loc_ids.add(emp.location_id)
        for loc_id in loc_ids & assignable.keys():
            assignable[loc_id].append(emp)

    rows = [{
        "location": loc,
        "cells": [{"date": d, "shifts": grid[loc.id][d]} for d in days],
        "employees": assignable[loc.id],
    } for loc in locations]
    if any(unassigned[d] for d in days):
        rows.append({
            "location": None,
            "cells": [{"date": d, "shifts": unassigned[d]} for d in days],
            "employees": [],
        })

    return render(request, "dashboard/combined_schedule.html", {
        "week_start": week_start,
        "prev_week": (week_start - timedelta(days=7)).isoformat(),
        "next_week": (week_start + timedelta(days=7)).isoformat(),
        "this_week": (today - timedelta(days=today.weekday())).isoformat(),
        "days": days,
        "rows": rows,
        "today": today,
        "public_url": request.build_absolute_uri(public_schedule_path()),
    })


@login_required
def shift_toggle_status(request, pk):
    """Toggle a shift's confirmed (blue) or needs_attention (yellow) flag."""
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)
    shift = get_object_or_404(Shift, pk=pk)
    action = request.POST.get("action")
    if action == "confirm":
        shift.confirmed = not shift.confirmed
        shift.save(update_fields=["confirmed"])
    elif action == "flag":
        shift.needs_attention = not shift.needs_attention
        shift.save(update_fields=["needs_attention"])
    return redirect(request.META.get("HTTP_REFERER") or "dashboard:combined_schedule")


@login_required
def toggle_shift_notifications(request):
    """Flip the global shift-assignment SMS switch."""
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)
    from apps.messaging.models import NotificationSetting
    setting = NotificationSetting.load()
    setting.shift_sms_enabled = not setting.shift_sms_enabled
    setting.save(update_fields=["shift_sms_enabled"])
    state = "ON" if setting.shift_sms_enabled else "OFF"
    logger.info("Shift-assignment SMS toggled %s by %s", state, request.user)
    messages.success(request, f"Shift-assignment notifications turned {state}.")
    return redirect(request.META.get("HTTP_REFERER") or "dashboard:shifts")


@login_required
def shift_remind(request, pk):
    """Manually text an employee a reminder of a specific shift."""
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)
    shift = get_object_or_404(Shift, pk=pk)
    from apps.messaging.notifications import notify_shift_reminder
    if notify_shift_reminder(shift):
        messages.success(request, f"Reminder sent to {shift.employee.name}.")
    else:
        messages.error(request, f"Could not send reminder to {shift.employee.name} (check the number / SMS logs).")
    return redirect(request.META.get("HTTP_REFERER") or "dashboard:shifts")


@login_required
def weekly_planner(request):
    """New drag-drop weekly schedule planner."""
    today = timezone.localdate()
    location_id = request.GET.get("location", "")
    date_str = request.GET.get("date", "")

    # Get week start date
    try:
        week_date = date.fromisoformat(date_str) if date_str else today
    except ValueError:
        week_date = today

    # Get Monday of this week
    week_start = week_date - timedelta(days=week_date.weekday())
    # Same columns as the combined schedule: previous Saturday, then Mon–Sat.
    # Sunday is skipped, so match on the exact dates rather than a range.
    day_dates = [week_start - timedelta(days=2)] + [
        week_start + timedelta(days=i) for i in range(6)
    ]
    week_end = day_dates[-1]

    locations = Location.objects.all()
    selected_location = None
    available_employees = []

    if location_id:
        try:
            selected_location = get_object_or_404(Location, pk=int(location_id))
            # Same set the combined schedule assigns from: home location plus
            # shared staff linked to this location, all employee types.
            available_employees = Employee.objects.filter(
                Q(location=selected_location)
                | Q(employee_locations__location=selected_location),
                is_active=True,
            ).order_by("employee_type", "name").distinct()
        except (ValueError, Location.DoesNotExist):
            pass

    # Get all shifts for this week
    shifts_by_day = {}
    if selected_location:
        # Shifts worked at this location: the shift's own location when recorded,
        # else the employee's home location (shifts created before that existed).
        shifts = Shift.objects.filter(
            Q(location=selected_location)
            | Q(location__isnull=True, employee__location=selected_location)
            | Q(location__isnull=True, employee__location__isnull=True,
                employee__employee_locations__location=selected_location),
            date__in=day_dates,
        ).select_related("employee").order_by("date", "start_time").distinct()

        for shift in shifts:
            day_key = shift.date.isoformat()
            if day_key not in shifts_by_day:
                shifts_by_day[day_key] = []
            shifts_by_day[day_key].append(shift)

    # Per-day leave map: which employees are on leave on each specific date
    # (a 1-day absence only blocks that day, not the whole week)
    leave_names_by_date = {}   # iso date -> [names] for display in the day cell
    leave_ids_by_date = {}     # iso date -> [employee_ids] for JS drop-blocking
    if selected_location:
        leaves = Leave.objects.filter(
            Q(employee__location=selected_location)
            | Q(employee__employee_locations__location=selected_location),
            start_date__lte=day_dates[-1],
            end_date__gte=day_dates[0],
            status__in=[Leave.Status.APPROVED, Leave.Status.EXTREME],
        ).select_related("employee").distinct()
        shown = set(day_dates)  # skip Sunday, which has no column
        for lv in leaves:
            d = max(lv.start_date, day_dates[0])
            last = min(lv.end_date, day_dates[-1])
            while d <= last:
                if d in shown:
                    key = d.isoformat()
                    leave_names_by_date.setdefault(key, []).append(lv.employee.name)
                    leave_ids_by_date.setdefault(key, []).append(lv.employee_id)
                d += timedelta(days=1)

    # Build week days
    days = []
    for day in day_dates:
        days.append({
            "date": day,
            "day_name": day.strftime("%A"),
            "shifts": shifts_by_day.get(day.isoformat(), []),
            "on_leave": leave_names_by_date.get(day.isoformat(), []),
        })

    return render(request, "dashboard/weekly_planner.html", {
        "locations": locations,
        "selected_location": selected_location,
        "week_start": week_start,
        "week_end": week_end,
        "days": days,
        "available_employees": available_employees,
        "leave_ids_by_date": leave_ids_by_date,
        "today": today,
    })


@login_required
def api_add_shift_to_planner(request):
    """API endpoint: Add shift from weekly planner (drag-drop)."""
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)

    try:
        data = json.loads(request.body)
        employee_id = data.get("employee_id")
        date_str = data.get("date")

        employee = get_object_or_404(Employee, pk=employee_id)
        shift_date = date.fromisoformat(date_str)

        # Block scheduling on a day the employee has approved leave
        if Leave.objects.filter(
            employee=employee,
            start_date__lte=shift_date,
            end_date__gte=shift_date,
            status__in=[Leave.Status.APPROVED, Leave.Status.EXTREME],
        ).exists():
            return JsonResponse(
                {"error": f"{employee.name} is on leave that day."}, status=400
            )

        # Times come as "HH:MM" strings; lexical compare == chronological.
        start_time = data.get("start_time") or "08:00"
        end_time = data.get("end_time") or "17:00"
        if end_time <= start_time:
            return JsonResponse({"error": "End time must be after start time."}, status=400)

        # Location the shift is worked at — the planner/grid cell it was dropped
        # into. Falls back to the employee's home location.
        location_id = data.get("location_id") or employee.location_id

        shift = Shift.objects.create(
            employee=employee,
            date=shift_date,
            location_id=location_id,
            start_time=start_time,
            end_time=end_time,
            created_by=request.user,
        )

        logger.info(f"Shift created via planner: {employee.name} - {shift_date}")

        # Single manual assignment: send SMS now (bulk copy-week stays batched)
        from apps.messaging.notifications import notify_shift_assigned
        notify_shift_assigned(shift, send_immediately=True)

        # Double-booked? Shift.save() flagged both sides; tell the manager why.
        warning = None
        clashes = shift.overlapping()
        if clashes.exists():
            where = ", ".join(
                f"{c.site.name if c.site else 'unassigned'} {c.compact_time}" for c in clashes
            )
            warning = f"{employee.name} is already scheduled that day: {where}. Flagged for attention."
            logger.warning("Double-booking: %s on %s — %s", employee.name, shift_date, where)

        return JsonResponse({
            "success": True,
            "shift_id": shift.id,
            "message": f"Shift added for {employee.name}",
            "warning": warning,
        })
    except Exception as e:
        logger.error(f"Error adding shift: {e}")
        return JsonResponse({"error": str(e)}, status=400)


@login_required
def api_delete_shift_from_planner(request, shift_id):
    """API endpoint: Delete shift from planner."""
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)

    try:
        shift = get_object_or_404(Shift, pk=shift_id)
        emp_name = shift.employee.name
        from apps.messaging.notifications import notify_shift_cancelled
        notify_shift_cancelled(shift)  # before delete: needs shift data
        shift.delete()
        logger.info(f"Shift deleted via planner: {emp_name}")
        return JsonResponse({"success": True, "message": f"Shift removed for {emp_name}"})
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=400)


@login_required
def api_copy_week(request):
    """API endpoint: Copy shifts from one week to next week."""
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)

    try:
        data = json.loads(request.body)
        location_id = data.get("location_id")
        from_date_str = data.get("from_date")
        to_date_str = data.get("to_date")

        location = get_object_or_404(Location, pk=location_id)
        from_date = date.fromisoformat(from_date_str)
        to_date = date.fromisoformat(to_date_str)

        # Get Monday of from_date week
        from_week = from_date - timedelta(days=from_date.weekday())
        from_week_end = from_week + timedelta(days=6)

        # Get shifts from source week
        shifts_to_copy = Shift.objects.filter(
            Q(location=location) | Q(location__isnull=True, employee__location=location),
            date__gte=from_week,
            date__lte=from_week_end,
        )

        # Calculate day offset
        to_week = to_date - timedelta(days=to_date.weekday())
        day_offset = (to_week - from_week).days

        # Create new shifts
        from apps.messaging.notifications import notify_shift_assigned
        created_count = 0
        for shift in shifts_to_copy:
            new_date = shift.date + timedelta(days=day_offset)

            # Check if shift already exists
            if not Shift.objects.filter(
                employee=shift.employee,
                date=new_date,
                start_time=shift.start_time,
                end_time=shift.end_time,
            ).exists():
                new_shift = Shift.objects.create(
                    employee=shift.employee,
                    date=new_date,
                    location=shift.location,
                    start_time=shift.start_time,
                    end_time=shift.end_time,
                    created_by=request.user,
                )
                # Queue batched SMS (won't spam — batching combines them)
                notify_shift_assigned(new_shift, send_immediately=False)
                created_count += 1

        logger.info(f"Week copied: {created_count} shifts created")
        return JsonResponse({
            "success": True,
            "created": created_count,
            "message": f"{created_count} shifts copied to next week",
        })
    except Exception as e:
        logger.error(f"Error copying week: {e}")
        return JsonResponse({"error": str(e)}, status=400)


@login_required
def shift_create(request):
    locations = Location.objects.all()
    preselect_location_id = request.GET.get("location", "")
    preselect_date = request.GET.get("date", "")
    employees = Employee.objects.filter(
        employee_type__in=[Employee.Type.PROVIDER, Employee.Type.MEDICAL_ASSISTANT],
        is_active=True,
    ).select_related("location").order_by("name")

    if request.method == "POST":
        form = ShiftForm(request.POST)
        logger.debug(f"shift_create POST: form valid={form.is_valid()}, errors={form.errors if not form.is_valid() else 'none'}")
        if form.is_valid():
            shift = form.save(commit=False)
            shift.created_by = request.user

            repeat_weeks = int(request.POST.get("repeat_weeks", 0) or 0)
            repeat_weeks = min(max(repeat_weeks, 0), 52)

            shift.save()

            # Create repeated shifts
            for week in range(1, repeat_weeks + 1):
                Shift.objects.create(
                    employee=shift.employee, date=shift.date + timedelta(weeks=week),
                    location=shift.location,
                    start_time=shift.start_time, end_time=shift.end_time,
                    created_by=request.user,
                )

            logger.info("Shift created: employee=%s date=%s repeat_weeks=%d", shift.employee.name, shift.date, repeat_weeks)

            # Single shift: SMS now. Repeated shifts: batch into one digest.
            from apps.messaging.notifications import notify_shift_assigned
            notify_shift_assigned(shift, send_immediately=not repeat_weeks)

            if repeat_weeks:
                for week in range(1, repeat_weeks + 1):
                    repeated_shift = Shift.objects.get(
                        employee=shift.employee,
                        date=shift.date + timedelta(weeks=week),
                    )
                    notify_shift_assigned(repeated_shift, send_immediately=False)

            sms_note = " SMS sent." if not repeat_weeks else " SMS notifications queued."
            messages.success(request, f"Shift added for {shift.employee.name}" + (f" (repeated {repeat_weeks} weeks)" if repeat_weeks else "") + "." + sms_note)
            return redirect(f"/dashboard/shifts/?location={shift.employee.location_id}&date={shift.date}")
    else:
        form = ShiftForm()

    return render(request, "dashboard/shift_form.html", {
        "form": form,
        "locations": locations, "employees": employees, "action": "Add",
        "preselect_location_id": preselect_location_id,
        "preselect_date": preselect_date,
    })


@login_required
def shift_edit(request, pk):
    shift = get_object_or_404(Shift, pk=pk)

    if request.method == "POST":
        before = (shift.date, shift.start_time, shift.end_time)
        try:
            shift.date = date.fromisoformat(request.POST.get("date", str(shift.date)))
        except ValueError:
            messages.error(request, "Invalid date.")
            return render(request, "dashboard/shift_form.html", {
                "shift": shift, "action": "Edit", "form": ShiftForm(request.POST),
                "locations": Location.objects.all(),
            })
        shift.start_time = request.POST.get("start_time", shift.start_time)
        shift.end_time = request.POST.get("end_time", shift.end_time)
        shift.save()
        shift.refresh_from_db()  # POST gives strings; reload so times compare as time objects
        logger.info("Shift updated: id=%d employee=%s", shift.id, shift.employee.name)

        # Notify only if date/time actually changed (skip no-op saves)
        if before != (shift.date, shift.start_time, shift.end_time):
            from apps.messaging.notifications import notify_shift_updated
            notify_shift_updated(shift)

        messages.success(request, "Shift updated.")
        return redirect(f"/dashboard/shifts/?location={shift.employee.location_id}&date={shift.date}")

    # Prefill time dropdowns with the shift's current times (ChoiceField wants "HH:MM").
    form = ShiftForm(initial={
        "start_time": shift.start_time.strftime("%H:%M"),
        "end_time": shift.end_time.strftime("%H:%M"),
    })
    return render(request, "dashboard/shift_form.html", {
        "shift": shift, "action": "Edit", "form": form,
        "locations": Location.objects.all(),
    })


@login_required
def shift_delete(request, pk):
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)

    shift = get_object_or_404(Shift, pk=pk)
    location_id = shift.employee.location_id
    shift_date = shift.date
    employee_name = shift.employee.name
    from apps.messaging.notifications import notify_shift_cancelled
    notify_shift_cancelled(shift)  # before delete: needs shift data
    shift.delete()
    logger.info("Shift deleted: employee=%s date=%s", employee_name, shift_date)
    messages.success(request, f"Shift removed for {employee_name}.")
    return redirect(f"/dashboard/shifts/?location={location_id}&date={shift_date}")


@login_required
def absence_create(request):
    """Admin manually records an employee absence (no-show, emergency, etc)."""
    locations = Location.objects.all()
    employees = Employee.objects.filter(is_active=True).select_related("location").order_by("name")

    if request.method == "POST":
        employee_id = request.POST.get("employee_id")
        absence_date_str = request.POST.get("absence_date", "")
        reason = request.POST.get("reason", "").strip()
        is_urgent = request.POST.get("is_urgent") == "on"

        if not (employee_id and absence_date_str and reason):
            messages.error(request, "Employee, date, and reason are required.")
            return render(request, "dashboard/absence_form.html", {
                "locations": locations,
                "employees": employees,
            })

        try:
            absence_date = date.fromisoformat(absence_date_str)
        except ValueError:
            messages.error(request, "Invalid date.")
            return render(request, "dashboard/absence_form.html", {
                "locations": locations,
                "employees": employees,
            })

        if absence_date > timezone.localdate():
            messages.error(request, "Cannot record absence for future dates.")
            return render(request, "dashboard/absence_form.html", {
                "locations": locations,
                "employees": employees,
            })

        employee = get_object_or_404(Employee, pk=employee_id)

        # Create a leave record marked as "unplanned absence"
        # Use internal_note to track that admin recorded this
        leave = Leave.objects.create(
            employee=employee,
            start_date=absence_date,
            end_date=absence_date,
            reason=reason,
            status=Leave.Status.APPROVED,  # Auto-approved since admin recorded it
            internal_note=f"[ADMIN RECORDED] {'URGENT: ' if is_urgent else ''}Absence recorded by {request.user.username}",
            approved_by=request.user,
        )

        logger.info("Absence recorded: employee=%s date=%s urgent=%s by=%s", employee.name, absence_date, is_urgent, request.user)
        messages.success(request, f"Absence recorded for {employee.name} on {absence_date}.")
        return redirect("dashboard:leaves")

    return render(request, "dashboard/absence_form.html", {
        "locations": locations,
        "employees": employees,
    })


@login_required
def employee_detail(request, pk):
    """Employee profile with leave insights and history."""
    employee = get_object_or_404(Employee, pk=pk)
    today = timezone.localdate()
    week_ago = today - timedelta(days=7)
    month_ago = today - timedelta(days=30)

    # Leave statistics. Leaves taken on days the employee wasn't scheduled don't
    # count against them — they gave up no shift.
    counted = Leave.objects.filter(employee=employee, unscheduled_day=False)
    leaves_approved = counted.filter(
        status__in=[Leave.Status.APPROVED, Leave.Status.EXTREME],
    )

    leaves_week = leaves_approved.filter(
        end_date__gte=week_ago,
        start_date__lte=today,
    ).count()

    leaves_month = leaves_approved.filter(
        end_date__gte=month_ago,
        start_date__lte=today,
    ).count()

    leaves_total = leaves_approved.count()

    # Recent leaves (last 30 days)
    recent_leaves = Leave.objects.filter(employee=employee).order_by("-created_at")[:30]

    # Leave breakdown by status
    leave_stats = {
        "approved": counted.filter(status=Leave.Status.APPROVED).count(),
        "extreme": counted.filter(status=Leave.Status.EXTREME).count(),
        "rejected": counted.filter(status=Leave.Status.REJECTED).count(),
        "pending": counted.filter(status=Leave.Status.PENDING).count(),
        "cancelled": counted.filter(status=Leave.Status.CANCELLED).count(),
    }

    return render(request, "dashboard/employee_detail.html", {
        "employee": employee,
        "leaves_week": leaves_week,
        "leaves_month": leaves_month,
        "leaves_total": leaves_total,
        "recent_leaves": recent_leaves,
        "leave_stats": leave_stats,
        "today": today,
        "public_url": request.build_absolute_uri(public_schedule_path(employee)),
        "tasks": Task.objects.filter(employee=employee).select_related("location")[:20],
    })


# Admin leave management views


@login_required
def leave_approve(request, pk):
    """Admin approves a leave request."""
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)

    leave = get_object_or_404(Leave, pk=pk)
    old_status = leave.status
    leave.status = Leave.Status.APPROVED
    leave.approved_by = request.user
    leave.save(update_fields=["status", "approved_by", "updated_at"])

    logger.info("Leave approved: id=%d by=%s", leave.id, request.user)

    # Notify employee via SMS
    from apps.messaging.notifications import notify_leave_approved

    notify_leave_approved(leave, send_immediately=True)

    messages.success(request, f"Leave approved and employee notified via SMS.")
    return redirect("dashboard:leaves")


@login_required
def leave_reject(request, pk):
    """Admin rejects a leave request with optional reason."""
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)

    leave = get_object_or_404(Leave, pk=pk)
    reason = request.POST.get("reason", "").strip()

    old_status = leave.status
    leave.status = Leave.Status.REJECTED
    if reason:
        leave.internal_note = reason
    leave.approved_by = request.user
    leave.save(update_fields=["status", "internal_note", "approved_by", "updated_at"])

    logger.info("Leave rejected: id=%d by=%s", leave.id, request.user)

    # Notify employee via SMS
    from apps.messaging.notifications import notify_leave_rejected

    notify_leave_rejected(leave, send_immediately=True)

    messages.success(request, f"Leave rejected and employee notified via SMS.")
    return redirect("dashboard:leaves")


@login_required
def leave_cancel(request, pk):
    """Admin cancels an approved or pending leave."""
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)

    leave = get_object_or_404(Leave, pk=pk)
    old_status = leave.status
    leave.status = Leave.Status.CANCELLED
    leave.approved_by = request.user
    leave.save(update_fields=["status", "approved_by", "updated_at"])

    logger.info("Leave cancelled: id=%d by=%s", leave.id, request.user)

    # Notify employee via SMS
    from apps.messaging.notifications import notify_leave_cancelled

    notify_leave_cancelled(leave, send_immediately=True)

    messages.success(request, f"Leave cancelled and employee notified via SMS.")
    return redirect("dashboard:leaves")


@login_required
def leave_edit(request, pk):
    """Admin edits a leave record."""
    from .forms import LeaveForm

    leave = get_object_or_404(Leave, pk=pk)
    old_status = leave.status

    if request.method == "POST":
        form = LeaveForm(request.POST, instance=leave)
        if form.is_valid():
            leave = form.save(commit=False)
            leave.approved_by = request.user
            leave.save()

            logger.info("Leave edited: id=%d by=%s", leave.id, request.user)

            # Send notification only if status changed
            if old_status != leave.status:
                from apps.messaging.notifications import (
                    notify_leave_approved,
                    notify_leave_rejected,
                )

                if leave.status == Leave.Status.APPROVED:
                    notify_leave_approved(leave, send_immediately=True)
                elif leave.status == Leave.Status.REJECTED:
                    notify_leave_rejected(leave, send_immediately=True)
                messages.success(
                    request,
                    f"Leave updated and employee notified via SMS.",
                )
            else:
                messages.success(request, "Leave updated successfully.")

            return redirect("dashboard:leaves")
    else:
        form = LeaveForm(instance=leave)

    return render(request, "dashboard/leave_form.html", {
        "form": form,
        "leave": leave,
        "action": "Edit",
    })


# ─── Public (no-login) monthly schedule ───

PUBLIC_SALT = "relay-public-schedule"


def public_schedule_path(employee=None):
    """Shareable path for the public monthly planner. No employee = all staff.
    Token is a signed value — no DB column, revoke by rotating SECRET_KEY.
    ponytail: signing over a stored token; add a per-employee token row if you
    ever need to revoke one link without rotating the key."""
    from django.urls import reverse
    token = signing.dumps("all" if employee is None else employee.pk, salt=PUBLIC_SALT)
    return reverse("public_schedule", args=[token])


def public_schedule(request, token):
    """Read-only month grid of shifts, viewable without login."""
    try:
        target = signing.loads(token, salt=PUBLIC_SALT)
    except signing.BadSignature:
        raise Http404("Invalid or expired schedule link")

    today = timezone.localdate()
    try:
        y, m = (int(x) for x in request.GET["month"].split("-"))
        month_start = date(y, m, 1)
    except (KeyError, ValueError):
        month_start = today.replace(day=1)

    weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(month_start.year, month_start.month)
    first, last = weeks[0][0], weeks[-1][-1]

    shifts = (
        Shift.objects.filter(date__gte=first, date__lte=last, employee__is_active=True)
        .select_related("employee", "employee__location")
        .order_by("date", "start_time", "employee__name")
    )
    employee = None
    if target != "all":
        employee = get_object_or_404(Employee, pk=target)
        shifts = shifts.filter(employee=employee)

    by_date = {}
    for s in shifts:
        by_date.setdefault(s.date, []).append(s)

    grid = [[{
        "date": d,
        "in_month": d.month == month_start.month,
        "is_today": d == today,
        "shifts": by_date.get(d, []),
    } for d in week] for week in weeks]

    prev_month = (month_start - timedelta(days=1)).replace(day=1)
    next_month = (weeks[-1][-1] + timedelta(days=7)).replace(day=1)

    return render(request, "dashboard/public_schedule.html", {
        "employee": employee,
        "month_start": month_start,
        "grid": grid,
        "prev_month": prev_month.strftime("%Y-%m"),
        "next_month": next_month.strftime("%Y-%m"),
        "this_month": today.strftime("%Y-%m"),
    })


# ─── Notification settings & admin contacts ───

@login_required
def notification_settings(request):
    """Global switches + the admin contacts alerted about leave activity."""
    from apps.messaging.models import AdminContact, NotificationSetting

    setting = NotificationSetting.load()
    form = AdminContactForm()

    if request.method == "POST":
        action = request.POST.get("action", "save")

        if action == "add":
            form = AdminContactForm(request.POST)
            if form.is_valid():
                contact = form.save()
                logger.info("Admin contact added by %s: %s (%s)", request.user, contact.name, contact.channel)
                messages.success(request, f"{contact.name} will now be notified by {contact.get_channel_display().lower()}.")
                return redirect("dashboard:notification_settings")
            messages.error(request, "Could not add the contact — see the highlighted fields.")

        elif action == "test":
            from apps.messaging.leave_alerts import send_leave_alert
            leave = Leave.objects.select_related("employee").first()
            if not leave:
                messages.error(request, "No leave records yet — nothing to send a sample of.")
            else:
                emails, texts = send_leave_alert(leave, leave.status)
                if emails or texts:
                    messages.success(request, f"Test alert sent: {emails} email(s), {texts} text(s).")
                else:
                    messages.error(request, "Test alert reached nobody — check the contacts, the toggle, and the logs.")
            return redirect("dashboard:notification_settings")

        elif action == "save":
            setting.leave_alerts_enabled = bool(request.POST.get("leave_alerts_enabled"))
            setting.shift_sms_enabled = bool(request.POST.get("shift_sms_enabled"))
            setting.save()
            logger.info("Notification switches updated by %s: leave_alerts=%s shift_sms=%s",
                        request.user, setting.leave_alerts_enabled, setting.shift_sms_enabled)
            messages.success(request, "Notification settings saved.")
            return redirect("dashboard:notification_settings")

    return render(request, "dashboard/notification_settings.html", {
        "setting": setting,
        "contacts": AdminContact.objects.all(),
        "form": form,
    })


@login_required
def admin_contact_edit(request, pk):
    """Edit one admin contact (name, details, preferred channel)."""
    from apps.messaging.models import AdminContact

    contact = get_object_or_404(AdminContact, pk=pk)
    form = AdminContactForm(request.POST or None, instance=contact)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"{contact.name} updated.")
        return redirect("dashboard:notification_settings")

    return render(request, "dashboard/admin_contact_form.html", {"form": form, "contact": contact})


@login_required
def admin_contact_delete(request, pk):
    """Remove an admin contact."""
    from apps.messaging.models import AdminContact

    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)
    contact = get_object_or_404(AdminContact, pk=pk)
    name = contact.name
    contact.delete()
    logger.info("Admin contact removed by %s: %s", request.user, name)
    messages.success(request, f"{name} removed from leave alerts.")
    return redirect("dashboard:notification_settings")


@login_required
def admin_contact_toggle(request, pk):
    """Pause/resume alerts for one contact without deleting them."""
    from apps.messaging.models import AdminContact

    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)
    contact = get_object_or_404(AdminContact, pk=pk)
    contact.is_active = not contact.is_active
    contact.save(update_fields=["is_active"])
    messages.success(request, f"{contact.name} alerts {'resumed' if contact.is_active else 'paused'}.")
    return redirect("dashboard:notification_settings")


# Employee tasks


@login_required
def task_list(request):
    """All assigned tasks, filterable by status, employee and location."""
    tasks = Task.objects.select_related("employee", "location")

    status = request.GET.get("status", "")
    employee_id = request.GET.get("employee", "")
    location_id = request.GET.get("location", "")
    if status:
        tasks = tasks.filter(status=status)
    if employee_id:
        tasks = tasks.filter(employee_id=employee_id)
    if location_id:
        tasks = tasks.filter(location_id=location_id)

    return render(request, "dashboard/tasks.html", {
        "tasks": tasks,
        "statuses": Task.Status.choices,
        "employees": Employee.objects.filter(is_active=True).order_by("name"),
        "locations": Location.objects.all(),
        "selected_status": status,
        "selected_employee": employee_id,
        "selected_location": location_id,
    })


def _task_roster(form, current_employee_id=None):
    """Rows for the assign-to panel. Multi-site staff carry their location
    options so the manager is only asked when there's a genuine choice."""
    from apps.dashboard.forms import _active_roster, _search_text

    picked = set()
    if form.is_bound:
        data = form.data
        picked = set(data.getlist("employees")) if hasattr(data, "getlist") else set()
        if data.get("employee"):
            picked.add(data["employee"])
    elif current_employee_id:
        picked.add(str(current_employee_id))

    rows = []
    for emp in _active_roster():
        sites = emp.all_locations
        rows.append({
            "emp": emp,
            "sites": sites if len(sites) > 1 else [],   # only ask when ambiguous
            "checked": str(emp.pk) in picked,
            "chosen_site": form.data.get(f"location_for_{emp.pk}", "") if form.is_bound else "",
            "search": _search_text(emp),
        })
    return rows


@login_required
def task_detail(request, pk):
    """Everything about one task — keeps the list itself scannable."""
    task = get_object_or_404(
        Task.objects.select_related("employee", "location"), pk=pk
    )
    return render(request, "dashboard/task_detail.html", {
        "task": task,
        "repeats": task.occurrences.select_related("employee").order_by("due_date")[:20],
    })


@login_required
def task_create(request):
    """Assign a task to one or more employees. Each gets an independent copy."""
    form = TaskCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        fields = dict(form.cleaned_data)
        employees = fields.pop("employees")
        for employee in employees:
            # Location follows the person, so a batch across sites stays correct.
            task = Task.objects.create(
                employee=employee,
                location=form.location_for.get(employee.pk),
                **fields,
            )
            logger.info("Task created: id=%s employee=%s", task.pk, employee.name)
            notify_task_assigned(task)
        names = ", ".join(e.name for e in employees)
        messages.success(request, f"Task assigned to {names}. SMS queued.")
        return redirect("dashboard:tasks")
    return render(request, "dashboard/task_form.html", {
        "form": form, "action": "Assign", "roster": _task_roster(form), "multi": True,
    })


@login_required
def task_edit(request, pk):
    task = get_object_or_404(Task, pk=pk)
    form = TaskForm(request.POST or None, instance=task)
    if request.method == "POST" and form.is_valid():
        form.save()
        logger.info("Task updated: id=%s", task.pk)
        messages.success(request, "Task updated. No SMS sent — assigning is what notifies.")
        return redirect("dashboard:tasks")
    return render(request, "dashboard/task_form.html", {
        "form": form, "task": task, "action": "Edit",
        "roster": _task_roster(form, task.employee_id), "multi": False,
    })


@login_required
def task_resend(request, pk):
    """Text the assignment again — for when the employee says they never got it."""
    task = get_object_or_404(Task.objects.select_related("employee"), pk=pk)
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)
    notify_task_assigned(task)
    logger.info("Task notification resent: id=%s", task.pk)
    messages.success(request, f"Task re-texted to {task.employee.name}.")
    return redirect("dashboard:task_detail", pk=task.pk)


@login_required
def task_delete(request, pk):
    task = get_object_or_404(Task, pk=pk)
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)
    occurrences = task.occurrences.count()
    task.delete()  # cascades to occurrences — deleting a series ends the series
    logger.info("Task deleted: id=%s occurrences=%d", pk, occurrences)
    extra = f" and {occurrences} generated repeat(s)" if occurrences else ""
    messages.success(request, f"Task deleted{extra}.")
    return redirect("dashboard:tasks")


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
