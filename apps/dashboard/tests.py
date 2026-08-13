"""
Tests for the dashboard app, particularly leave filtering by period.
"""
from datetime import date, timedelta, time
from django.test import TestCase, Client
from django.contrib.auth.models import User
from django.utils import timezone

from apps.accounts.models import Employee
from apps.locations.models import Location
from apps.leaves.models import Leave
from apps.shifts.models import Shift
from apps.dashboard.forms import ShiftForm


class LeaveListViewTests(TestCase):
    def setUp(self):
        """Set up test data with leaves at various dates."""
        self.client = Client()

        # Create a test user (manager)
        self.user = User.objects.create_user(username='admin', password='admin123')

        # Create test location and employees
        self.location = Location.objects.create(
            name="Test Hospital",
            address="123 Main St",
            city="Testville",
            state="TX"
        )

        self.provider = Employee.objects.create(
            name="Test Provider",
            phone="+1555000001",
            employee_type=Employee.Type.PROVIDER,
            location=self.location,
        )

        self.ma = Employee.objects.create(
            name="Test MA",
            phone="+1555000002",
            employee_type=Employee.Type.MEDICAL_ASSISTANT,
            location=self.location,
        )

        # Set up reference dates
        self.today = timezone.localdate()
        self.week_ago = self.today - timedelta(days=7)
        self.two_weeks_ago = self.today - timedelta(days=14)
        self.month_ago = self.today - timedelta(days=30)
        self.two_months_ago = self.today - timedelta(days=60)

        # Create leaves at different time periods
        # 1. Leave taken last week (overlaps with both week and month filters)
        self.leave_week = Leave.objects.create(
            employee=self.provider,
            start_date=self.week_ago,
            end_date=self.week_ago,
            status=Leave.Status.APPROVED,
        )

        # 2. Leave taken 2 weeks ago (overlaps with month filter, not week)
        self.leave_month = Leave.objects.create(
            employee=self.ma,
            start_date=self.two_weeks_ago,
            end_date=self.two_weeks_ago,
            status=Leave.Status.PENDING,
        )

        # 3. Leave taken 2 months ago (does not overlap with week or month filters)
        self.leave_old = Leave.objects.create(
            employee=self.provider,
            start_date=self.two_months_ago,
            end_date=self.two_months_ago,
            status=Leave.Status.REJECTED,
        )

        # 4. Leave taken today (overlaps with both filters)
        self.leave_today = Leave.objects.create(
            employee=self.ma,
            start_date=self.today,
            end_date=self.today,
            status=Leave.Status.APPROVED,
        )

        # 5. Multi-day leave that spans into the week range
        self.leave_multiday = Leave.objects.create(
            employee=self.provider,
            start_date=self.two_weeks_ago,
            end_date=self.week_ago + timedelta(days=2),
            status=Leave.Status.APPROVED,
        )

    def test_leave_list_no_filter_shows_all(self):
        """Without a period filter, all leaves are shown."""
        self.client.login(username='admin', password='admin123')
        response = self.client.get('/dashboard/leaves/')

        self.assertEqual(response.status_code, 200)
        self.assertIn('leaves', response.context)
        leaves = response.context['leaves']

        # Should see all 5 leaves
        self.assertEqual(len(leaves), 5)

    def test_leave_list_period_week_filter(self):
        """Period filter 'week' shows only leaves taken in last 7 days."""
        self.client.login(username='admin', password='admin123')
        response = self.client.get('/dashboard/leaves/?period=week')

        self.assertEqual(response.status_code, 200)
        leaves = list(response.context['leaves'])

        # Should show: leave_week (exactly 7 days ago), leave_today, leave_multiday
        # (multiday overlaps: end_date = week_ago + 2 days, start_date = 2 weeks ago)
        self.assertIn(self.leave_week, leaves, "leave_week should be in week filter")
        self.assertIn(self.leave_today, leaves, "leave_today should be in week filter")
        self.assertIn(self.leave_multiday, leaves, "leave_multiday should be in week filter (overlaps)")

        # Should NOT show: leave_month (2 weeks ago), leave_old (2 months ago)
        self.assertNotIn(self.leave_month, leaves, "leave_month should not be in week filter")
        self.assertNotIn(self.leave_old, leaves, "leave_old should not be in week filter")

    def test_leave_list_period_month_filter(self):
        """Period filter 'month' shows only leaves taken in last 30 days."""
        self.client.login(username='admin', password='admin123')
        response = self.client.get('/dashboard/leaves/?period=month')

        self.assertEqual(response.status_code, 200)
        leaves = list(response.context['leaves'])

        # Should show: leave_week, leave_month, leave_today, leave_multiday
        self.assertIn(self.leave_week, leaves, "leave_week should be in month filter")
        self.assertIn(self.leave_month, leaves, "leave_month should be in month filter")
        self.assertIn(self.leave_today, leaves, "leave_today should be in month filter")
        self.assertIn(self.leave_multiday, leaves, "leave_multiday should be in month filter")

        # Should NOT show: leave_old (2 months ago)
        self.assertNotIn(self.leave_old, leaves, "leave_old should not be in month filter")

    def test_leave_list_period_invalid_ignored(self):
        """Invalid period parameter is ignored (shows all leaves)."""
        self.client.login(username='admin', password='admin123')
        response = self.client.get('/dashboard/leaves/?period=invalid')

        self.assertEqual(response.status_code, 200)
        leaves = response.context['leaves']

        # Should show all leaves (invalid period is treated as no filter)
        self.assertEqual(len(leaves), 5)

    def test_leave_list_period_combined_with_status_filter(self):
        """Period filter can be combined with status filter."""
        self.client.login(username='admin', password='admin123')
        response = self.client.get('/dashboard/leaves/?period=week&status=APPROVED')

        self.assertEqual(response.status_code, 200)
        leaves = list(response.context['leaves'])

        # Should show only APPROVED leaves from last week
        self.assertIn(self.leave_week, leaves, "APPROVED leave_week should be shown")
        self.assertIn(self.leave_today, leaves, "APPROVED leave_today should be shown")
        self.assertIn(self.leave_multiday, leaves, "APPROVED leave_multiday should be shown")

        # Should NOT show PENDING or REJECTED leaves
        self.assertNotIn(self.leave_month, leaves, "PENDING leave_month should not be shown")
        self.assertNotIn(self.leave_old, leaves, "REJECTED leave_old should not be shown")

    def test_leave_list_period_combined_with_location_filter(self):
        """Period filter can be combined with location filter."""
        # Create another location with a leave
        location2 = Location.objects.create(
            name="Other Hospital",
            address="456 Oak St",
            city="Otherville",
            state="CA"
        )
        other_provider = Employee.objects.create(
            name="Other Provider",
            phone="+1555000099",
            employee_type=Employee.Type.PROVIDER,
            location=location2,
        )
        other_leave = Leave.objects.create(
            employee=other_provider,
            start_date=self.week_ago,
            end_date=self.week_ago,
            status=Leave.Status.APPROVED,
        )

        self.client.login(username='admin', password='admin123')
        response = self.client.get(f'/dashboard/leaves/?period=week&location={self.location.id}')

        self.assertEqual(response.status_code, 200)
        leaves = list(response.context['leaves'])

        # Should show only leaves from test_location
        self.assertIn(self.leave_week, leaves)
        self.assertNotIn(other_leave, leaves, "Leave from different location should not be shown")

    def test_leave_list_multiday_leave_overlap_logic(self):
        """Multi-day leaves that span across period boundaries are correctly included."""
        # Create a leave that starts outside the window but ends inside
        early_start = self.today - timedelta(days=8)
        mid_end = self.today - timedelta(days=5)
        leave_overlaps = Leave.objects.create(
            employee=self.provider,
            start_date=early_start,
            end_date=mid_end,
            status=Leave.Status.APPROVED,
        )

        self.client.login(username='admin', password='admin123')
        response = self.client.get('/dashboard/leaves/?period=week')

        leaves = list(response.context['leaves'])

        # Should be included because it overlaps with the week range
        # (end_date >= 7 days ago AND start_date <= today)
        self.assertIn(leave_overlaps, leaves, "Multiday leave spanning boundaries should be included")

    def test_leave_list_template_context_period_filter(self):
        """Context includes period_filter for template rendering."""
        self.client.login(username='admin', password='admin123')
        response = self.client.get('/dashboard/leaves/?period=week')

        self.assertEqual(response.context['period_filter'], 'week')

    def test_leave_list_template_context_period_filter_empty(self):
        """Context includes period_filter even when no period is specified."""
        self.client.login(username='admin', password='admin123')
        response = self.client.get('/dashboard/leaves/')

        self.assertEqual(response.context['period_filter'], '')


class LeaveListAuthenticationTests(TestCase):
    def test_leave_list_requires_login(self):
        """Leave list view requires authentication."""
        response = self.client.get('/dashboard/leaves/')

        # Should redirect to login
        self.assertEqual(response.status_code, 302)
        self.assertIn('/dashboard/login/', response.url)


class EmployeeDetailTests(TestCase):
    def setUp(self):
        """Set up test data for employee detail view."""
        self.client = Client()
        self.user = User.objects.create_user(username='admin', password='admin123')

        self.location = Location.objects.create(
            name="Test Hospital",
            address="123 Main St",
            city="Testville",
            state="TX"
        )

        self.employee = Employee.objects.create(
            name="Test Employee",
            phone="+1555000001",
            employee_type=Employee.Type.PROVIDER,
            location=self.location,
        )

        self.today = timezone.localdate()
        self.week_ago = self.today - timedelta(days=7)
        # Leave stats only count days the employee was actually scheduled.
        for offset in range(-8, 2):
            Shift.objects.create(
                employee=self.employee, date=self.today + timedelta(days=offset),
                start_time=time(9, 0), end_time=time(17, 0),
            )

    def test_employee_detail_page_loads(self):
        """Employee detail page loads successfully."""
        self.client.login(username='admin', password='admin123')
        response = self.client.get(f'/dashboard/employees/{self.employee.pk}/')

        self.assertEqual(response.status_code, 200)
        self.assertIn('employee', response.context)
        self.assertEqual(response.context['employee'], self.employee)

    def test_employee_detail_shows_leave_stats(self):
        """Employee detail page shows correct leave statistics."""
        # Create some leaves
        Leave.objects.create(
            employee=self.employee,
            start_date=self.week_ago,
            end_date=self.week_ago,
            status=Leave.Status.APPROVED,
        )
        Leave.objects.create(
            employee=self.employee,
            start_date=self.today,
            end_date=self.today,
            status=Leave.Status.REJECTED,
        )

        self.client.login(username='admin', password='admin123')
        response = self.client.get(f'/dashboard/employees/{self.employee.pk}/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['leaves_week'], 1)
        self.assertEqual(response.context['leaves_total'], 1)  # Only approved

    def test_employee_detail_shows_leave_breakdown(self):
        """Employee detail shows breakdown by status."""
        Leave.objects.create(
            employee=self.employee,
            start_date=self.today,
            end_date=self.today,
            status=Leave.Status.APPROVED,
        )
        Leave.objects.create(
            employee=self.employee,
            start_date=self.today - timedelta(days=1),
            end_date=self.today - timedelta(days=1),
            status=Leave.Status.APPROVED,
        )
        Leave.objects.create(
            employee=self.employee,
            start_date=self.today - timedelta(days=2),
            end_date=self.today - timedelta(days=2),
            status=Leave.Status.REJECTED,
        )
        Leave.objects.create(
            employee=self.employee,
            start_date=self.today - timedelta(days=3),
            end_date=self.today - timedelta(days=3),
            status=Leave.Status.EXTREME,
        )

        self.client.login(username='admin', password='admin123')
        response = self.client.get(f'/dashboard/employees/{self.employee.pk}/')

        leave_stats = response.context['leave_stats']
        self.assertEqual(leave_stats['approved'], 2)
        self.assertEqual(leave_stats['rejected'], 1)
        self.assertEqual(leave_stats['extreme'], 1)
        self.assertEqual(leave_stats['pending'], 0)
        self.assertEqual(leave_stats['cancelled'], 0)

    def test_employee_detail_shows_recent_leaves(self):
        """Employee detail shows recent leaves list."""
        leaves = []
        for i in range(5):
            leave = Leave.objects.create(
                employee=self.employee,
                start_date=self.today - timedelta(days=i),
                end_date=self.today - timedelta(days=i),
                status=Leave.Status.APPROVED,
            )
            leaves.append(leave)

        self.client.login(username='admin', password='admin123')
        response = self.client.get(f'/dashboard/employees/{self.employee.pk}/')

        recent_leaves = response.context['recent_leaves']
        self.assertEqual(len(recent_leaves), 5)
        # Should be ordered by created_at descending
        self.assertEqual(recent_leaves[0].id, leaves[-1].id)

    def test_employee_detail_requires_login(self):
        """Employee detail requires authentication."""
        response = self.client.get(f'/dashboard/employees/{self.employee.pk}/')

        # Should redirect to login
        self.assertEqual(response.status_code, 302)
        self.assertIn('/dashboard/login/', response.url)

    def test_employee_detail_404_for_nonexistent(self):
        """Nonexistent employee returns 404."""
        self.client.login(username='admin', password='admin123')
        response = self.client.get('/dashboard/employees/99999/')

        self.assertEqual(response.status_code, 404)


class AbsenceRecordingTests(TestCase):
    def setUp(self):
        """Set up test data for absence recording."""
        self.client = Client()
        self.user = User.objects.create_user(username='admin', password='admin123')

        self.location = Location.objects.create(
            name="Test Hospital",
            address="123 Main St",
            city="Testville",
            state="TX"
        )

        self.employee = Employee.objects.create(
            name="Test Employee",
            phone="+1555000001",
            employee_type=Employee.Type.PROVIDER,
            location=self.location,
            is_active=True,
        )

        self.today = timezone.localdate()

    def test_absence_form_loads(self):
        """Absence recording form loads successfully."""
        self.client.login(username='admin', password='admin123')
        response = self.client.get('/dashboard/leaves/new/')

        self.assertEqual(response.status_code, 200)
        self.assertIn('employees', response.context)

    def test_admin_can_record_absence(self):
        """Admin can record an absence for an employee."""
        self.client.login(username='admin', password='admin123')
        response = self.client.post('/dashboard/leaves/new/', {
            'employee_id': self.employee.id,
            'absence_date': str(self.today),
            'reason': 'No-show - emergency situation',
            'is_urgent': 'on',
        })

        # Should redirect to leaves page
        self.assertEqual(response.status_code, 302)
        self.assertIn('/dashboard/leaves/', response.url)

        # Leave should be created
        leave = Leave.objects.filter(
            employee=self.employee,
            start_date=self.today,
            end_date=self.today,
        ).first()

        self.assertIsNotNone(leave)
        self.assertEqual(leave.status, Leave.Status.APPROVED)
        self.assertEqual(leave.reason, 'No-show - emergency situation')
        self.assertIn('ADMIN RECORDED', leave.internal_note)
        self.assertIn('URGENT', leave.internal_note)

    def test_admin_can_record_absence_without_urgent(self):
        """Admin can record non-urgent absence."""
        self.client.login(username='admin', password='admin123')
        response = self.client.post('/dashboard/leaves/new/', {
            'employee_id': self.employee.id,
            'absence_date': str(self.today),
            'reason': 'Forgot to file leave',
            'is_urgent': '',  # Not urgent
        })

        self.assertEqual(response.status_code, 302)

        leave = Leave.objects.filter(
            employee=self.employee,
            start_date=self.today,
        ).first()

        self.assertIsNotNone(leave)
        self.assertNotIn('URGENT', leave.internal_note)

    def test_absence_cannot_be_future_date(self):
        """Cannot record absence for future dates."""
        self.client.login(username='admin', password='admin123')
        future_date = self.today + timedelta(days=1)

        response = self.client.post('/dashboard/leaves/new/', {
            'employee_id': self.employee.id,
            'absence_date': str(future_date),
            'reason': 'Future absence',
            'is_urgent': '',
        })

        # Should return form with error
        self.assertEqual(response.status_code, 200)
        self.assertIn('Cannot record absence for future dates', str(response.content))

        # No leave should be created
        self.assertFalse(Leave.objects.filter(
            employee=self.employee,
            start_date=future_date,
        ).exists())

    def test_absence_missing_fields_shows_error(self):
        """Missing required fields shows error."""
        self.client.login(username='admin', password='admin123')
        response = self.client.post('/dashboard/leaves/new/', {
            'employee_id': self.employee.id,
            'absence_date': str(self.today),
            # Missing reason
        })

        self.assertEqual(response.status_code, 200)
        self.assertIn('required', str(response.content).lower())

    def test_absence_creates_leave_visible_in_queue(self):
        """Recorded absence appears in leave queue."""
        self.client.login(username='admin', password='admin123')

        # Record absence
        self.client.post('/dashboard/leaves/new/', {
            'employee_id': self.employee.id,
            'absence_date': str(self.today),
            'reason': 'No-show',
            'is_urgent': 'on',
        })

        # Verify leave exists in database
        recorded_leave = Leave.objects.filter(
            employee=self.employee,
            start_date=self.today,
        ).first()

        self.assertIsNotNone(recorded_leave)
        self.assertIn('ADMIN RECORDED', recorded_leave.internal_note)
        self.assertEqual(recorded_leave.status, Leave.Status.APPROVED)

    def test_absence_affects_staffing_ratios(self):
        """Recorded absence affects active staffing counts."""
        from apps.shifts.models import Shift
        from apps.leaves.ratio import get_active_counts

        # Schedule provider for today
        Shift.objects.create(
            employee=self.employee,
            date=self.today,
            start_time='09:00',
            end_time='17:00',
        )

        # Create another provider for comparison
        provider2 = Employee.objects.create(
            name="Another Provider",
            phone="+1555000002",
            employee_type=Employee.Type.PROVIDER,
            location=self.location,
            is_active=True,
        )
        Shift.objects.create(
            employee=provider2,
            date=self.today,
            start_time='09:00',
            end_time='17:00',
        )

        # Before absence: 2 providers active
        p_before, _ = get_active_counts(self.location.id, self.today, self.today)
        self.assertEqual(p_before, 2)

        # Record absence
        self.client.login(username='admin', password='admin123')
        self.client.post('/dashboard/leaves/new/', {
            'employee_id': self.employee.id,
            'absence_date': str(self.today),
            'reason': 'No-show',
        })

        # After absence: 1 provider active
        p_after, _ = get_active_counts(self.location.id, self.today, self.today)
        self.assertEqual(p_after, 1)

    def test_absence_requires_login(self):
        """Absence form requires authentication."""
        response = self.client.get('/dashboard/leaves/new/')

        self.assertEqual(response.status_code, 302)
        self.assertIn('/dashboard/login/', response.url)


class EmployeeLeaveInsightsTests(TestCase):
    def setUp(self):
        """Set up test data for employee insights."""
        self.client = Client()
        self.user = User.objects.create_user(username='admin', password='admin123')

        self.location = Location.objects.create(
            name="Test Hospital",
            address="123 Main St",
            city="Testville",
            state="TX"
        )

        self.employee = Employee.objects.create(
            name="Test Employee",
            phone="+1555000001",
            employee_type=Employee.Type.PROVIDER,
            location=self.location,
        )

        self.today = timezone.localdate()
        self.week_ago = self.today - timedelta(days=7)
        self.month_ago = self.today - timedelta(days=30)

    def test_employee_list_includes_leave_stats(self):
        """Employee list view includes leave statistics for each employee."""
        # Create some approved leaves
        Leave.objects.create(
            employee=self.employee,
            start_date=self.week_ago,
            end_date=self.week_ago,
            status=Leave.Status.APPROVED,
        )
        Leave.objects.create(
            employee=self.employee,
            start_date=self.month_ago,
            end_date=self.month_ago,
            status=Leave.Status.APPROVED,
        )

        self.client.login(username='admin', password='admin123')
        response = self.client.get('/dashboard/employees/')

        self.assertEqual(response.status_code, 200)
        employees = response.context['employees']

        self.assertEqual(len(employees), 1)
        emp_item = employees[0]

        # Check that leave stats are present
        self.assertEqual(emp_item['leaves_week'], 1)
        self.assertEqual(emp_item['leaves_month'], 2)
        self.assertEqual(emp_item['leaves_total'], 2)

    def test_employee_leave_stats_exclude_rejected(self):
        """Employee leave stats only count APPROVED and EXTREME, not REJECTED/PENDING."""
        Leave.objects.create(
            employee=self.employee,
            start_date=self.week_ago,
            end_date=self.week_ago,
            status=Leave.Status.APPROVED,
        )
        Leave.objects.create(
            employee=self.employee,
            start_date=self.today,
            end_date=self.today,
            status=Leave.Status.REJECTED,
        )
        Leave.objects.create(
            employee=self.employee,
            start_date=self.today - timedelta(days=1),
            end_date=self.today - timedelta(days=1),
            status=Leave.Status.PENDING,
        )

        self.client.login(username='admin', password='admin123')
        response = self.client.get('/dashboard/employees/')

        employees = response.context['employees']
        emp_item = employees[0]

        # Should only count the APPROVED leave
        self.assertEqual(emp_item['leaves_week'], 1)
        self.assertEqual(emp_item['leaves_total'], 1)

    def test_employee_leave_stats_include_extreme(self):
        """Employee leave stats include EXTREME status leaves."""
        Leave.objects.create(
            employee=self.employee,
            start_date=self.week_ago,
            end_date=self.week_ago,
            status=Leave.Status.EXTREME,
        )

        self.client.login(username='admin', password='admin123')
        response = self.client.get('/dashboard/employees/')

        employees = response.context['employees']
        emp_item = employees[0]

        self.assertEqual(emp_item['leaves_week'], 1)
        self.assertEqual(emp_item['leaves_total'], 1)

    def test_employee_leave_stats_week_vs_month_boundaries(self):
        """Leave stats correctly respect week/month boundaries."""
        # Leave exactly 7 days ago (should count in week)
        Leave.objects.create(
            employee=self.employee,
            start_date=self.week_ago,
            end_date=self.week_ago,
            status=Leave.Status.APPROVED,
        )
        # Leave exactly 30 days ago (should count in month but not week)
        Leave.objects.create(
            employee=self.employee,
            start_date=self.month_ago,
            end_date=self.month_ago,
            status=Leave.Status.APPROVED,
        )

        self.client.login(username='admin', password='admin123')
        response = self.client.get('/dashboard/employees/')

        employees = response.context['employees']
        emp_item = employees[0]

        self.assertEqual(emp_item['leaves_week'], 1)
        self.assertEqual(emp_item['leaves_month'], 2)

    def test_employee_list_with_filters_shows_stats(self):
        """Employee stats are shown even when filters are applied."""
        Leave.objects.create(
            employee=self.employee,
            start_date=self.week_ago,
            end_date=self.week_ago,
            status=Leave.Status.APPROVED,
        )

        self.client.login(username='admin', password='admin123')
        response = self.client.get(f'/dashboard/employees/?type=PROVIDER&location={self.location.id}')

        self.assertEqual(response.status_code, 200)
        employees = response.context['employees']
        emp_item = employees[0]

        self.assertEqual(emp_item['leaves_week'], 1)

    def test_multiple_employees_have_independent_stats(self):
        """Multiple employees have independent leave statistics."""
        employee2 = Employee.objects.create(
            name="Another Employee",
            phone="+1555000002",
            employee_type=Employee.Type.MEDICAL_ASSISTANT,
            location=self.location,
        )

        # First employee: 1 leave this week
        Leave.objects.create(
            employee=self.employee,
            start_date=self.week_ago,
            end_date=self.week_ago,
            status=Leave.Status.APPROVED,
        )

        # Second employee: 2 leaves this week
        Leave.objects.create(
            employee=employee2,
            start_date=self.week_ago,
            end_date=self.week_ago,
            status=Leave.Status.APPROVED,
        )
        Leave.objects.create(
            employee=employee2,
            start_date=self.today,
            end_date=self.today,
            status=Leave.Status.APPROVED,
        )

        self.client.login(username='admin', password='admin123')
        response = self.client.get('/dashboard/employees/')

        employees = response.context['employees']
        self.assertEqual(len(employees), 2)

        # Find each employee in the response
        emp1_item = next(e for e in employees if e['emp'].id == self.employee.id)
        emp2_item = next(e for e in employees if e['emp'].id == employee2.id)

        self.assertEqual(emp1_item['leaves_week'], 1)
        self.assertEqual(emp2_item['leaves_week'], 2)


class ShiftTimeBlockValidationTests(TestCase):
    def setUp(self):
        """Set up test data for shift time validation."""
        self.location = Location.objects.create(
            name="Test Hospital",
            address="123 Main St",
            city="Testville",
            state="TX"
        )

        self.employee = Employee.objects.create(
            name="Test Employee",
            phone="+1555000001",
            employee_type=Employee.Type.PROVIDER,
            location=self.location,
            is_active=True,
        )

        self.test_date = date(2026, 7, 25)

    def test_shift_time_rejects_invalid_start_time_33_minutes(self):
        """Invalid start time (10:33) is rejected."""
        form = ShiftForm(data={
            'employee': self.employee.id,
            'date': str(self.test_date),
            'start_time': '10:33',
            'end_time': '14:00',
        })
        self.assertFalse(form.is_valid())
        self.assertIn('start_time', form.errors)

    def test_shift_time_rejects_invalid_start_time_15_minutes(self):
        """Invalid start time (11:15) is rejected."""
        form = ShiftForm(data={
            'employee': self.employee.id,
            'date': str(self.test_date),
            'start_time': '11:15',
            'end_time': '14:00',
        })
        self.assertFalse(form.is_valid())
        self.assertIn('start_time', form.errors)

    def test_shift_time_rejects_invalid_end_time_45_minutes(self):
        """Invalid end time (14:45) is rejected."""
        form = ShiftForm(data={
            'employee': self.employee.id,
            'date': str(self.test_date),
            'start_time': '10:00',
            'end_time': '14:45',
        })
        self.assertFalse(form.is_valid())
        self.assertIn('end_time', form.errors)

    def test_shift_time_rejects_invalid_end_time_20_minutes(self):
        """Invalid end time (14:20) is rejected."""
        form = ShiftForm(data={
            'employee': self.employee.id,
            'date': str(self.test_date),
            'start_time': '10:00',
            'end_time': '14:20',
        })
        self.assertFalse(form.is_valid())
        self.assertIn('end_time', form.errors)

    def test_shift_time_accepts_valid_start_time_00_minutes(self):
        """Valid start time (10:00) is accepted."""
        form = ShiftForm(data={
            'employee': self.employee.id,
            'date': str(self.test_date),
            'start_time': '10:00',
            'end_time': '14:00',
        })
        self.assertTrue(form.is_valid(), f"Form errors: {form.errors}")

    def test_shift_time_accepts_valid_start_time_30_minutes(self):
        """Valid start time (10:30) is accepted."""
        form = ShiftForm(data={
            'employee': self.employee.id,
            'date': str(self.test_date),
            'start_time': '10:30',
            'end_time': '14:00',
        })
        self.assertTrue(form.is_valid(), f"Form errors: {form.errors}")

    def test_shift_time_accepts_valid_end_time_00_minutes(self):
        """Valid end time (14:00) is accepted."""
        form = ShiftForm(data={
            'employee': self.employee.id,
            'date': str(self.test_date),
            'start_time': '10:00',
            'end_time': '14:00',
        })
        self.assertTrue(form.is_valid(), f"Form errors: {form.errors}")

    def test_shift_time_accepts_valid_end_time_30_minutes(self):
        """Valid end time (14:30) is accepted."""
        form = ShiftForm(data={
            'employee': self.employee.id,
            'date': str(self.test_date),
            'start_time': '10:00',
            'end_time': '14:30',
        })
        self.assertTrue(form.is_valid(), f"Form errors: {form.errors}")

    def test_shift_time_accepts_both_30_min_blocks(self):
        """Both times on 30-minute blocks are accepted."""
        form = ShiftForm(data={
            'employee': self.employee.id,
            'date': str(self.test_date),
            'start_time': '10:30',
            'end_time': '11:00',
        })
        self.assertTrue(form.is_valid(), f"Form errors: {form.errors}")

    def test_shift_time_rejects_before_business_hours(self):
        """Times before 7am (e.g. 00:00) are outside business hours and rejected."""
        form = ShiftForm(data={
            'employee': self.employee.id,
            'date': str(self.test_date),
            'start_time': '00:00',
            'end_time': '08:00',
        })
        self.assertFalse(form.is_valid())
        self.assertIn('start_time', form.errors)

    def test_shift_time_rejects_after_business_hours(self):
        """Times after 6:30pm (e.g. 23:00) are outside business hours and rejected."""
        form = ShiftForm(data={
            'employee': self.employee.id,
            'date': str(self.test_date),
            'start_time': '23:00',
            'end_time': '23:30',
        })
        self.assertFalse(form.is_valid())
        self.assertIn('start_time', form.errors)

    def test_shift_time_rejects_both_invalid_times(self):
        """Both invalid times are rejected (shows one error)."""
        form = ShiftForm(data={
            'employee': self.employee.id,
            'date': str(self.test_date),
            'start_time': '10:33',
            'end_time': '14:45',
        })
        self.assertFalse(form.is_valid())
        # Out-of-block times aren't valid dropdown choices, so both fields error.
        self.assertIn('start_time', form.errors)
        self.assertIn('end_time', form.errors)

    def test_shift_form_creates_valid_shift(self):
        """Valid form data creates a shift in the database."""
        form = ShiftForm(data={
            'employee': self.employee.id,
            'date': str(self.test_date),
            'start_time': '10:00',
            'end_time': '14:30',
        })
        self.assertTrue(form.is_valid(), f"Form errors: {form.errors}")

        shift = form.save()
        self.assertEqual(shift.employee, self.employee)
        self.assertEqual(shift.date, self.test_date)
        self.assertEqual(shift.start_time, time(10, 0))
        self.assertEqual(shift.end_time, time(14, 30))


class ShiftEditNotificationTests(TestCase):
    """Editing a shift's date/time should SMS-notify the employee; no-op saves should not."""

    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username='admin', password='admin123')
        self.location = Location.objects.create(
            name="Test Hospital", address="123 Main St", city="Testville", state="TX",
        )
        self.employee = Employee.objects.create(
            name="Edit Test", phone="+15550000099",
            employee_type=Employee.Type.PROVIDER, location=self.location,
        )
        # Future date so the notification just queues (no immediate send / Telnyx call).
        self.shift = Shift.objects.create(
            employee=self.employee,
            date=timezone.localdate() + timedelta(days=10),
            start_time=time(9, 0), end_time=time(17, 0),
        )
        self.client.login(username='admin', password='admin123')

    def _updated_count(self):
        from apps.messaging.models import NotificationQueue
        return NotificationQueue.objects.filter(
            related_object_id=self.shift.id,
            notification_type=NotificationQueue.NotificationType.SHIFT_UPDATED,
        ).count()

    def test_time_change_queues_update_notification(self):
        self.client.post(f"/dashboard/shifts/{self.shift.id}/edit/", {
            "date": str(self.shift.date), "start_time": "10:00", "end_time": "17:00",
        })
        self.assertEqual(self._updated_count(), 1)

    def test_no_op_edit_does_not_notify(self):
        self.client.post(f"/dashboard/shifts/{self.shift.id}/edit/", {
            "date": str(self.shift.date), "start_time": "09:00", "end_time": "17:00",
        })
        self.assertEqual(self._updated_count(), 0)

    def test_edit_page_renders_time_options_and_preserves_location(self):
        """GET edit page: time dropdowns populated + selected, Back link keeps location."""
        resp = self.client.get(f"/dashboard/shifts/{self.shift.id}/edit/")
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        # Dropdown has the shift's current start time selected (was empty before the fix)
        self.assertIn('value="09:00" selected', html)
        # Back/Cancel preserve the location context
        self.assertIn(f"location={self.location.id}", html)


class EmployeeLocationFilterTests(TestCase):
    """Shared (FRONT_DESK/MANAGEMENT) employees are linked via EmployeeLocation,
    not the direct location FK — they must still appear in the location filter."""

    def setUp(self):
        from apps.locations.models import EmployeeLocation
        self.client = Client()
        User.objects.create_user(username='admin', password='admin123')
        self.client.login(username='admin', password='admin123')
        self.loc = Location.objects.create(
            name="Clinic A", address="1 St", city="Town", state="TX",
        )
        self.shared_emp = Employee.objects.create(
            name="Lizbeth Gomez", phone="+15550000123",
            employee_type=Employee.Type.FRONT_DESK, location=None,
        )
        EmployeeLocation.objects.create(
            employee=self.shared_emp, location=self.loc, is_primary=True,
        )

    def test_shared_employee_shows_in_location_filter(self):
        resp = self.client.get(f"/dashboard/employees/?location={self.loc.id}")
        self.assertEqual(resp.status_code, 200)
        names = [row["emp"].name for row in resp.context["employees"]]
        self.assertIn("Lizbeth Gomez", names)


class LeaveLocationFilterTests(TestCase):
    """Leaves for shared employees (linked via EmployeeLocation) must appear
    when filtering the leave list by that location."""

    def setUp(self):
        from apps.locations.models import EmployeeLocation
        self.client = Client()
        User.objects.create_user(username='admin', password='admin123')
        self.client.login(username='admin', password='admin123')
        self.loc = Location.objects.create(
            name="Clinic B", address="2 St", city="Town", state="TX",
        )
        self.shared_emp = Employee.objects.create(
            name="Lizbeth Gomez", phone="+15550000124",
            employee_type=Employee.Type.FRONT_DESK, location=None,
        )
        EmployeeLocation.objects.create(
            employee=self.shared_emp, location=self.loc, is_primary=True,
        )
        today = timezone.localdate()
        self.leave = Leave.objects.create(
            employee=self.shared_emp, start_date=today, end_date=today,
            status=Leave.Status.APPROVED,
        )

    def test_shared_employee_leave_shows_in_location_filter(self):
        resp = self.client.get(f"/dashboard/leaves/?location={self.loc.id}")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(self.leave, list(resp.context["leaves"]))


class LocationDisplayTests(TestCase):
    """location_display shows the real location(s), not the literal 'Shared'."""

    def setUp(self):
        from apps.locations.models import EmployeeLocation
        self.EmployeeLocation = EmployeeLocation
        self.loc = Location.objects.create(name="Clinic C", address="3 St", city="Town", state="TX")

    def test_direct_location_employee(self):
        emp = Employee.objects.create(
            name="Provider P", phone="+15550000201",
            employee_type=Employee.Type.PROVIDER, location=self.loc,
        )
        self.assertEqual(emp.location_display, "Clinic C")

    def test_shared_with_one_location_shows_that_location(self):
        emp = Employee.objects.create(
            name="Lizbeth Gomez", phone="+15550000202",
            employee_type=Employee.Type.FRONT_DESK, location=None,
        )
        self.EmployeeLocation.objects.create(employee=emp, location=self.loc, is_primary=True)
        self.assertEqual(emp.location_display, "Clinic C")

    def test_shared_with_no_location_falls_back_to_shared(self):
        emp = Employee.objects.create(
            name="No Loc", phone="+15550000203",
            employee_type=Employee.Type.MANAGEMENT, location=None,
        )
        self.assertEqual(emp.location_display, "Shared")


class SmsLogConversationTests(TestCase):
    """SMS logs group into per-number conversations; thread view shows one number."""

    def setUp(self):
        from apps.messaging.models import SmsLog
        self.SmsLog = SmsLog
        self.client = Client()
        User.objects.create_user(username='admin', password='admin123')
        self.client.login(username='admin', password='admin123')
        loc = Location.objects.create(name="L", address="a", city="c", state="TX")
        self.emp = Employee.objects.create(
            name="Alice", phone="+15550001111",
            employee_type=Employee.Type.PROVIDER, location=loc,
        )
        SmsLog.objects.create(from_phone="+15550001111", employee=self.emp, inbound_msg="HI", outbound_msg="menu")
        SmsLog.objects.create(from_phone="+15550001111", employee=self.emp, inbound_msg="0725", outbound_msg="date?")
        SmsLog.objects.create(from_phone="+15559998888", employee=None, inbound_msg="who?", outbound_msg="not registered")

    def test_list_groups_by_phone(self):
        resp = self.client.get("/dashboard/sms/")
        self.assertEqual(resp.status_code, 200)
        phones = {c["phone"] for c in resp.context["conversations"]}
        self.assertEqual(phones, {"+15550001111", "+15559998888"})
        alice = next(c for c in resp.context["conversations"] if c["phone"] == "+15550001111")
        self.assertEqual(alice["count"], 2)

    def test_thread_shows_only_that_number(self):
        resp = self.client.get("/dashboard/sms/", {"phone": "+15550001111"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context["logs"]), 2)
        self.assertEqual(resp.context["employee"], self.emp)


class CombinedScheduleTests(TestCase):
    """Combined weekly view groups shifts by location; toggle flips confirmed/attention."""

    def setUp(self):
        from datetime import time
        self.client = Client()
        User.objects.create_user(username='admin', password='admin123')
        self.client.login(username='admin', password='admin123')
        self.loc = Location.objects.create(name="RRP", address="a", city="c", state="TX")
        self.provider = Employee.objects.create(
            name="Dr. Valmiki", phone="+15550003001",
            employee_type=Employee.Type.PROVIDER, location=self.loc,
        )
        # Monday of the current week
        today = date.today()
        self.monday = today - timedelta(days=today.weekday())
        self.shift = Shift.objects.create(
            employee=self.provider, date=self.monday,
            start_time=time(9, 0), end_time=time(16, 0),
        )

    def test_view_renders_location_and_person(self):
        resp = self.client.get("/dashboard/combined/", {"date": self.monday.isoformat()})
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn("RRP", html)
        self.assertIn("Dr. Valmiki", html)
        self.assertIn("9-4", html)  # compact_time

    def test_remind_button_present_and_sends(self):
        """Remind moved here from the Shifts tab: button renders and texts the employee."""
        from unittest.mock import patch
        resp = self.client.get("/dashboard/combined/", {"date": self.monday.isoformat()})
        self.assertIn(f"/dashboard/shifts/{self.shift.id}/remind/", resp.content.decode())
        with patch("apps.messaging.notifications.send_sms", return_value=True) as mock_send:
            self.client.post(f"/dashboard/shifts/{self.shift.id}/remind/")
        mock_send.assert_called_once()

    def test_toggle_confirm_and_flag(self):
        url = f"/dashboard/shifts/{self.shift.id}/toggle-status/"
        self.client.post(url, {"action": "confirm"})
        self.shift.refresh_from_db()
        self.assertTrue(self.shift.confirmed)
        self.client.post(url, {"action": "flag"})
        self.shift.refresh_from_db()
        self.assertTrue(self.shift.needs_attention)
        self.client.post(url, {"action": "confirm"})  # toggles back off
        self.shift.refresh_from_db()
        self.assertFalse(self.shift.confirmed)


class TemplateCommentTests(TestCase):
    """Django's {# #} comment is single-line only. A comment spanning lines is
    not treated as a comment — it renders as literal text on the page (twice
    now: the sidebar gap, then the task form). Catch it in every template.
    """

    def test_no_multiline_hash_comments(self):
        from pathlib import Path
        from django.conf import settings

        offenders = []
        for root in [Path(settings.BASE_DIR) / "templates"] + [
            Path(d) for d in settings.TEMPLATES[0].get("DIRS", [])
        ]:
            for path in Path(root).rglob("*.html"):
                for lineno, line in enumerate(path.read_text().splitlines(), 1):
                    if "{#" in line and "#}" not in line:
                        offenders.append(f"{path.name}:{lineno}: {line.strip()[:60]}")
        self.assertEqual(
            offenders, [],
            "multi-line {# #} comments leak into the rendered page — put them "
            "on one line or use {% comment %}:\n" + "\n".join(offenders),
        )
class WeeklyPlannerDaysTests(TestCase):
    """Planner columns match the combined schedule: prev Saturday + Mon–Sat, no Sunday."""

    def setUp(self):
        self.client = Client()
        User.objects.create_user(username='admin', password='admin123')
        self.client.login(username='admin', password='admin123')
        self.loc = Location.objects.create(name="RRP", address="a", city="c", state="TX")

    def test_days_start_prev_saturday_and_exclude_sunday(self):
        monday = date(2026, 7, 20)  # a Monday
        resp = self.client.get("/dashboard/planner/", {"location": self.loc.id, "date": monday.isoformat()})
        self.assertEqual(resp.status_code, 200)
        dates = [d["date"] for d in resp.context["days"]]
        self.assertEqual(dates[0], date(2026, 7, 18))   # previous Saturday
        self.assertEqual(dates[-1], date(2026, 7, 25))  # Saturday of this week
        self.assertEqual(len(dates), 7)
        self.assertNotIn(date(2026, 7, 19), dates)      # Sunday omitted
        self.assertNotIn(date(2026, 7, 26), dates)      # next Sunday omitted


class SidebarNavTests(TestCase):
    """Sidebar renders only real links — no leaked template-comment text.

    Django's {# #} comments are single-line only; a multi-line one leaks into the
    page as literal text (invisible on the dark sidebar, showing as a big gap).
    """

    def setUp(self):
        self.client = Client()
        User.objects.create_user(username='admin', password='admin123')
        self.client.login(username='admin', password='admin123')

    def test_nav_has_no_stray_text_and_no_shifts_link(self):
        import re
        html = self.client.get("/dashboard/").content.decode()
        nav = html[html.find("<nav"):html.find("</nav>")]
        self.assertIn("Weekly Planner", nav)
        self.assertIn("Combined Schedule", nav)
        # Shifts was dropped from the nav
        self.assertNotIn(">Shifts<", nav)
        # Any text in the nav must sit inside a link, not float between them
        between_links = re.sub(r"<a\b.*?</a>", "", nav, flags=re.S)
        leftover = [s.strip() for s in re.split(r"<[^>]+>", between_links) if s.strip()]
        self.assertEqual(leftover, [], f"stray text in sidebar: {leftover}")


class OverviewStaffingTests(TestCase):
    """The overview shows who is on duty today — an unscheduled day is blank,
    not the whole roster (which is what the ratio helper reports by default)."""

    def setUp(self):
        self.client = Client()
        User.objects.create_user(username='admin', password='admin123')
        self.client.login(username='admin', password='admin123')
        self.location = Location.objects.create(
            name="Test Hospital", address="1 Main St", city="Testville", state="TX",
        )
        self.provider = Employee.objects.create(
            name="Pat Provider", phone="+15550000101",
            employee_type=Employee.Type.PROVIDER, location=self.location,
        )
        self.ma = Employee.objects.create(
            name="Morgan MA", phone="+15550000201",
            employee_type=Employee.Type.MEDICAL_ASSISTANT, location=self.location,
        )

    def test_nobody_scheduled_today_shows_not_scheduled(self):
        r = self.client.get("/dashboard/")
        item = r.context["location_data"][0]
        self.assertEqual(item["status"], "unscheduled")
        self.assertEqual((item["providers"], item["mas"]), (0, 0))
        self.assertContains(r, "No shifts scheduled today")

    def test_scheduled_staff_are_counted(self):
        today = timezone.localdate()
        for emp in (self.provider, self.ma):
            Shift.objects.create(employee=emp, date=today,
                                 start_time="09:00", end_time="17:00")
        r = self.client.get("/dashboard/")
        item = r.context["location_data"][0]
        self.assertEqual((item["providers"], item["mas"]), (1, 1))
        self.assertNotEqual(item["status"], "unscheduled")
