"""
Ratio engine for Provider:MA staffing at a location.

Ratio tiers (Providers:MAs):
  Ideal   — providers <= MAs          (e.g. 3:4, 3:3)
  Warning — providers > MAs           (e.g. 3:2 extreme case, still allowed)
  Reject  — providers * 2 > MAs * 3  (worse than 3:2)

Integer arithmetic is used throughout to avoid float drift at the 3:2 boundary.
"""
import logging
from datetime import date, timedelta
from django.conf import settings

logger = logging.getLogger(__name__)
DEBUG = getattr(settings, 'SMS_DEBUG', False)


def get_active_counts(location_id: int, start_date: date, end_date: date,
                      exclude_employee_id: int = None, count_unscheduled: bool = True):
    """
    Returns (provider_count, ma_count) of active employees at the location who
    are NOT on APPROVED/EXTREME leave for any day in the given range.

    Shift-aware with a per-range fallback: if any Shift exists for the location
    within the range, only employees who have a shift there are counted (an
    unscheduled employee is off duty). But if NO shift exists for the range at
    all — i.e. that day hasn't been scheduled yet — every active employee is
    counted, matching pre-shifts behavior. This keeps un-scheduled days from
    auto-rejecting leaves rather than treating them as zero-staffed.

    count_unscheduled=False turns that fallback off, for callers that want who
    is actually on duty (the overview) rather than who could be.
    """
    from django.db.models import Q
    from apps.leaves.models import Leave
    from apps.accounts.models import Employee
    from apps.shifts.models import Shift

    # On leave during the date range. Not filtered by location: who is counted
    # here is decided by the shift below, and a person's home site may not be
    # the site they're working.
    on_leave_qs = Leave.objects.filter(
        status__in=[Leave.Status.APPROVED, Leave.Status.EXTREME],
        start_date__lte=end_date,
        end_date__gte=start_date,
    )
    if exclude_employee_id is not None:
        on_leave_qs = on_leave_qs.exclude(employee_id=exclude_employee_id)

    on_leave_ids = set(on_leave_qs.values_list("employee_id", flat=True))

    # NOTE: this treats an employee as on-duty if they have a shift on ANY
    # day within [start_date, end_date], not per-date. That's only correct
    # for callers that pass single-day ranges (e.g. evaluate_leave, which
    # iterates day-by-day). A multi-day range here would overcount.
    # Counted by where the shift IS, not where the person lives on the org
    # chart: staff who split sites (Ashley at Elgin, home site River Ridge)
    # must count at the site they're working that day. Shifts predating the
    # per-shift location fall back to the employee's home site.
    scheduled_ids = set(
        Shift.objects.filter(
            Q(location_id=location_id)
            | Q(location__isnull=True, employee__location_id=location_id),
            date__gte=start_date,
            date__lte=end_date,
        ).values_list("employee_id", flat=True)
    )
    # The employee whose leave we're evaluating counts as on duty even with no
    # shift row: approving an earlier leave for the same day already deleted it,
    # and we're deliberately ignoring that leave here.
    # ...but only on a day that is scheduled at all, so a genuinely unscheduled
    # day still falls through to the count-everyone fallback below.
    if exclude_employee_id is not None and scheduled_ids:
        scheduled_ids.add(exclude_employee_id)

    # Fallback: only narrow to scheduled employees when shifts exist for the
    # range. No shifts at all → day not scheduled yet → count everyone whose
    # home site this is.
    if scheduled_ids or not count_unscheduled:
        base_qs = Employee.objects.filter(id__in=scheduled_ids, is_active=True)
    else:
        base_qs = Employee.objects.filter(location_id=location_id, is_active=True)

    providers = base_qs.filter(
        employee_type=Employee.Type.PROVIDER
    ).exclude(id__in=on_leave_ids).count()

    mas = base_qs.filter(
        employee_type=Employee.Type.MEDICAL_ASSISTANT
    ).exclude(id__in=on_leave_ids).count()

    if DEBUG:
        logger.debug(f"Active counts: location={location_id}, {start_date} to {end_date}, providers={providers}, mas={mas}")
    logger.debug(
        "get_active_counts: location=%s start=%s end=%s providers=%d mas=%d",
        location_id, start_date, end_date, providers, mas,
    )
    return providers, mas


def _staff(providers: int, mas: int) -> str:
    """'2 providers and 1 MA' — used in coverage-issue messages."""
    p = max(providers, 0)
    m = max(mas, 0)
    return f"{p} provider{'' if p == 1 else 's'} and {m} MA{'' if m == 1 else 's'}"


def _ratio_outcome(p_after: int, ma_after: int, p_before: int, ma_before: int):
    """Determine status and employee-facing message for a given staffing count."""
    from apps.leaves.models import Leave

    if p_after <= 0 or ma_after <= 0:
        if DEBUG:
            logger.debug(f"Ratio decision: NO_COVERAGE - providers={p_after}, mas={ma_after}")
        return (
            Leave.Status.REJECTED,
            f"Sorry, your leave cannot be approved — it would lead to coverage issues, "
            f"leaving the practice with {_staff(p_after, ma_after)}. Please contact your manager.",
            {"providers": p_before, "mas": ma_before},
            {"providers": p_after, "mas": ma_after},
        )

    # p/ma > 3/2  ⟺  p*2 > ma*3
    if p_after * 2 > ma_after * 3:
        if DEBUG:
            logger.debug(f"Ratio decision: REJECTED - ratio {p_after}:{ma_after} exceeds 3:2 threshold")
        return (
            Leave.Status.REJECTED,
            f"Sorry, your leave cannot be approved — it would lead to coverage issues, "
            f"leaving the practice with {_staff(p_after, ma_after)}. Please contact your manager.",
            {"providers": p_before, "mas": ma_before},
            {"providers": p_after, "mas": ma_after},
        )

    if p_after > ma_after:
        # Between 1:1 and 3:2 — extreme, allowed but flagged
        if DEBUG:
            logger.debug(f"Ratio decision: EXTREME - ratio {p_after}:{ma_after} is between 1:1 and 3:2")
        return (
            Leave.Status.EXTREME,
            "Your leave has been noted. Please coordinate with your team to ensure coverage.",
            {"providers": p_before, "mas": ma_before},
            {"providers": p_after, "mas": ma_after},
        )

    # p_after <= ma_after — normal or ideal
    if DEBUG:
        logger.debug(f"Ratio decision: APPROVED - ratio {p_after}:{ma_after} is ideal")
    return (
        Leave.Status.APPROVED,
        "Your leave request has been approved. Have a great time off!",
        {"providers": p_before, "mas": ma_before},
        {"providers": p_after, "mas": ma_after},
    )


def evaluate_leave(employee, start_date: date, end_date: date):
    """
    Evaluate whether a leave request can be granted.
    Uses worst-day-wins: evaluates every calendar day in the range and returns
    the most severe outcome across all days.

    Returns: (status, employee_message, ratio_before, ratio_after)
    """
    from apps.accounts.models import Employee
    from apps.leaves.models import Leave

    logger.debug(
        "evaluate_leave: employee=%s start=%s end=%s",
        employee.name, start_date, end_date,
    )

    # FRONT_DESK and MANAGEMENT skip ratio checks entirely
    if employee.employee_type in (Employee.Type.FRONT_DESK, Employee.Type.MANAGEMENT):
        return (
            Leave.Status.APPROVED,
            "Your leave request has been approved. Have a great time off!",
            None,
            None,
        )

    loc_id = employee.location_id
    is_provider = employee.employee_type == Employee.Type.PROVIDER

    # Evaluate every day in the range (worst-day-wins)
    worst_status = None
    worst_result = None
    status_order = {
        Leave.Status.REJECTED: 3,
        Leave.Status.EXTREME: 2,
        Leave.Status.APPROVED: 1,
    }

    current_day = start_date
    while current_day <= end_date:
        if DEBUG:
            logger.debug(f"Checking day: {current_day} for employee={employee.name}")
        p_before, ma_before = get_active_counts(loc_id, current_day, current_day, exclude_employee_id=employee.id)
        p_after = p_before - (1 if is_provider else 0)
        ma_after = ma_before - (0 if is_provider else 1)
        if DEBUG:
            logger.debug(f"Day {current_day}: before={p_before}P:{ma_before}MA, after={p_after}P:{ma_after}MA")

        result = _ratio_outcome(p_after, ma_after, p_before, ma_before)
        day_status = result[0]

        if worst_status is None or status_order.get(day_status, 0) > status_order.get(worst_status, 0):
            worst_status = day_status
            worst_result = result

        if worst_status == Leave.Status.REJECTED:
            break  # Can't get worse, stop early

        current_day += timedelta(days=1)

    if DEBUG:
        logger.debug(f"Final decision: status={worst_result[0]}, before={worst_result[2]}, after={worst_result[3]}")
    logger.info(
        "Leave decision: employee=%s status=%s ratio_before=%s ratio_after=%s",
        employee.name, worst_result[0], worst_result[2], worst_result[3],
    )
    return worst_result
