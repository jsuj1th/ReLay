from django import forms
from django.utils import timezone
from datetime import time, datetime, timedelta
from apps.tasks.models import DEFAULT_NOTIFY_TIME
from apps.leaves.models import Leave
from apps.accounts.models import Employee
from apps.shifts.models import Shift
from apps.messaging.models import AdminContact
from apps.tasks.models import Task

# Generate 30-minute time choices (7am - 6pm only)
TIME_CHOICES = [('', 'Select time...')]
for hour in range(7, 19):  # 7am to 6pm (18:00)
    for minute in [0, 30]:
        t = time(hour, minute)
        time_str = t.strftime('%H:%M')
        TIME_CHOICES.append((time_str, time_str))


def _blocks(first_hour, last_hour):
    """30-minute blocks from first_hour to last_hour inclusive, as
    (value "HH:MM", label "9:30 AM"). Labels built by hand — %-I isn't portable."""
    out = []
    for hour in range(first_hour, last_hour + 1):
        for minute in (0, 30):
            if hour == last_hour and minute:
                break  # stop on the hour
            out.append((
                f"{hour:02d}:{minute:02d}",
                f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}",
            ))
    return out


# Deadline picker: half-hour blocks grouped by part of day so the list is quick
# to scan, and typing jumps to a match (native <select> behaviour).
TASK_TIME_GROUPS = [
    ("Morning", _blocks(6, 11)),
    ("Afternoon", _blocks(12, 17)),
    ("Evening", _blocks(18, 22)),
]
DEADLINE_TIME_CHOICES = [("", "End of day (11:59 PM)")] + TASK_TIME_GROUPS
NOTIFY_TIME_CHOICES = list(TASK_TIME_GROUPS)


def _parse_block(value):
    """"HH:MM" -> time, blank -> None."""
    return datetime.strptime(value, "%H:%M").time() if value else None


def _active_roster():
    """Active staff for the pickers. Prefetched: the label reads location_display,
    which walks employee_locations."""
    return (
        Employee.objects.filter(is_active=True)
        .select_related("location")
        .prefetch_related("employee_locations__location")
        .order_by("employee_type", "name")
    )


def _search_text(emp):
    """Role and location stay searchable without cluttering the list, which
    shows the name alone."""
    parts = [emp.name, emp.get_employee_type_display()]
    where = emp.location_display
    if where and where != "Shared":
        parts.append(where)
    return " ".join(parts).lower()


def resolve_task_location(emp, raw_choice):
    """Where this person's task happens. One site → use it, no asking. Several →
    the form must have sent location_for_<pk>. Returns (location, error_or_None).
    """
    sites = emp.all_locations
    if not sites:
        return None, None
    if len(sites) == 1:
        return sites[0], None
    match = next((s for s in sites if str(s.pk) == str(raw_choice or "")), None)
    if match is None:
        return None, f"{emp.name} works at more than one location — pick one."
    return match, None


class _SearchableChoices:
    """Hangs each employee's searchable text on their input as data-search."""

    def create_option(self, name, value, label, selected, index, **kwargs):
        option = super().create_option(name, value, label, selected, index, **kwargs)
        emp = getattr(value, "instance", None)
        if emp is not None:
            option["attrs"]["data-search"] = _search_text(emp)
        return option


class EmployeeCheckboxes(_SearchableChoices, forms.CheckboxSelectMultiple):
    pass


class EmployeeRadios(_SearchableChoices, forms.RadioSelect):
    pass


class EmployeePickField(forms.ModelMultipleChoiceField):
    """Checkbox list (rendered as a searchable panel) instead of a
    multi-select, which needs ctrl-click and hides most of the roster."""
    widget = EmployeeCheckboxes

    def label_from_instance(self, obj):
        return obj.name


class SingleEmployeePickField(forms.ModelChoiceField):
    widget = EmployeeRadios

    def label_from_instance(self, obj):
        return obj.name


class LeaveForm(forms.ModelForm):
    """Form for editing leave records in admin dashboard."""

    employee = forms.ModelChoiceField(
        queryset=Employee.objects.filter(is_active=True).order_by('name'),
        widget=forms.Select(attrs={'class': 'form-control'}),
    )

    start_date = forms.DateField(
        widget=forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
    )

    end_date = forms.DateField(
        widget=forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
    )

    reason = forms.CharField(
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        required=False,
    )

    status = forms.ChoiceField(
        choices=Leave.Status.choices,
        widget=forms.Select(attrs={'class': 'form-control'}),
    )

    class Meta:
        model = Leave
        fields = ('employee', 'start_date', 'end_date', 'reason', 'status')

    def clean(self):
        cleaned_data = super().clean()
        start_date = cleaned_data.get('start_date')
        end_date = cleaned_data.get('end_date')

        if start_date and end_date and start_date > end_date:
            raise forms.ValidationError("Start date must be before or equal to end date.")

        return cleaned_data


class ShiftForm(forms.ModelForm):
    """Form for creating and editing shift assignments."""

    start_time = forms.ChoiceField(
        choices=TIME_CHOICES,
        widget=forms.Select(attrs={'class': 'form-control'}),
    )
    end_time = forms.ChoiceField(
        choices=TIME_CHOICES,
        widget=forms.Select(attrs={'class': 'form-control'}),
    )

    class Meta:
        model = Shift
        fields = ('employee', 'location', 'date', 'start_time', 'end_time')
        widgets = {
            'employee': forms.Select(attrs={'class': 'form-control'}),
            'location': forms.Select(attrs={'class': 'form-control'}),
            'date': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
        }
        help_texts = {
            'location': 'Where the shift is worked. Leave blank to use the employee\'s home location.',
        }

    def clean(self):
        cleaned_data = super().clean()
        start_time = cleaned_data.get('start_time')
        end_time = cleaned_data.get('end_time')

        # Validate start_time is on 30-min block (times are already HH:MM strings)
        if start_time:
            minutes = int(start_time.split(':')[1])
            if minutes not in [0, 30]:
                raise forms.ValidationError("Start time must be on 30-minute blocks (e.g., 10:00, 10:30)")

        # Validate end_time is on 30-min block
        if end_time:
            minutes = int(end_time.split(':')[1])
            if minutes not in [0, 30]:
                raise forms.ValidationError("End time must be on 30-minute blocks (e.g., 10:00, 10:30)")

        # Validate end_time is after start_time
        if start_time and end_time and start_time >= end_time:
            raise forms.ValidationError("End time must be after start time.")

        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)
        if instance.start_time and isinstance(instance.start_time, str):
            h, m = instance.start_time.split(':')
            instance.start_time = time(int(h), int(m))
        if instance.end_time and isinstance(instance.end_time, str):
            h, m = instance.end_time.split(':')
            instance.end_time = time(int(h), int(m))
        if commit:
            instance.save()
        return instance


class AdminContactForm(forms.ModelForm):
    """Add/edit an admin contact for leave alerts."""

    class Meta:
        model = AdminContact
        fields = ["name", "role", "email", "phone", "channel", "is_active"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "Jane Doe"}),
            "role": forms.TextInput(attrs={"class": "form-control", "placeholder": "Office Manager"}),
            "email": forms.EmailInput(attrs={"class": "form-control", "placeholder": "jane@clinic.com"}),
            "phone": forms.TextInput(attrs={"class": "form-control", "placeholder": "(512) 555-0142"}),
            "channel": forms.Select(attrs={"class": "form-control"}),
        }

    def clean_phone(self):
        return Employee.normalize_phone(self.cleaned_data.get("phone", ""))

    def clean(self):
        cleaned = super().clean()
        channel = cleaned.get("channel")
        if channel in (AdminContact.Channel.EMAIL, AdminContact.Channel.BOTH) and not cleaned.get("email"):
            self.add_error("email", "An email address is required for this notification mode.")
        if channel in (AdminContact.Channel.SMS, AdminContact.Channel.BOTH) and not cleaned.get("phone"):
            self.add_error("phone", "A mobile number is required for this notification mode.")
        return cleaned


class TaskForm(forms.ModelForm):
    """Edit a single assigned task. Proof, deadline and recurrence are the
    manager's call."""

    employee = SingleEmployeePickField(queryset=Employee.objects.none())

    # Half-hour blocks instead of a free-form time input: fewer keystrokes and
    # no odd deadlines like 14:17.
    due_time = forms.ChoiceField(
        choices=DEADLINE_TIME_CHOICES, required=False,
        widget=forms.Select(attrs={"class": "form-control"}),
    )
    # Typed straight in (step=1800 nudges the browser's picker to half hours).
    notify_time = forms.TimeField(
        required=False,
        widget=forms.TimeInput(
            attrs={"type": "time", "step": 1800, "class": "form-control"},
            format="%H:%M",
        ),
    )

    class Meta:
        model = Task
        # No location field: a task happens where its employee works, so it is
        # resolved from the chosen employee (see resolve_task_location).
        fields = ("title", "description", "employee", "due_date",
                  "due_time", "notify_time", "nag_until_done", "recurrence")
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "due_date": forms.DateInput(attrs={"type": "date", "class": "form-control"}),
            "recurrence": forms.Select(attrs={"class": "form-control"}),
        }
        help_texts = {
            "due_time": "Deadline time of day. Leave blank for end of day.",
            "due_date": "Leave blank for tomorrow.",
            "notify_time": "Recurring tasks are created and texted at this time. Half hours only (:00 or :30). Blank means 9:00 AM.",
            "nag_until_done": "Text every 24 hours after the deadline until it's done.",
            "recurrence": "Repeats are generated hourly by the run_tasks command.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "employee" in self.fields:
            self.fields["employee"].queryset = _active_roster()
        self.fields["description"].required = False
        self.fields["due_time"].required = False
        self.fields["due_date"].required = False

        # due_time is a picker of "HH:MM" strings but the instance holds a time
        # object, so format the initial value to match an option. An off-block
        # time from older data is added as its own option rather than being
        # silently snapped to 6:00 AM.
        value = self.initial.get("due_time")
        if hasattr(value, "strftime"):
            key = value.strftime("%H:%M")
            self.initial["due_time"] = key
            field = self.fields["due_time"]
            known = {v for _, group in field.choices if isinstance(group, (list, tuple))
                     for v, _ in group}
            if key not in known:
                field.choices = [(key, f"{key} (existing)")] + list(field.choices)

    @property
    def picker(self):
        """The roster field for the template's assign-to panel: many on the
        assign form, one on the edit form."""
        return self["employees"] if "employees" in self.fields else self["employee"]

    def clean_due_time(self):
        return _parse_block(self.cleaned_data.get("due_time"))

    def clean_due_date(self):
        """Blank means tomorrow — the common case for "deal with this next day"."""
        return self.cleaned_data.get("due_date") or (
            timezone.localdate() + timedelta(days=1)
        )

    def clean_notify_time(self):
        """Half hours only. The widget's step=1800 is a browser hint, not a rule,
        so reject odd minutes here rather than silently rounding the manager's
        input to something they didn't pick."""
        value = self.cleaned_data.get("notify_time")
        if value is None:
            return DEFAULT_NOTIFY_TIME
        if value.minute not in (0, 30):
            raise forms.ValidationError(
                "Use half hours — minutes must be 00 or 30 (e.g. 8:00 or 8:30)."
            )
        return value.replace(second=0, microsecond=0)

    def clean(self):
        """Editing one task: its location follows the assignee."""
        cleaned = super().clean()
        emp = cleaned.get("employee")
        if emp:
            location, error = resolve_task_location(
                emp, self.data.get(f"location_for_{emp.pk}")
            )
            if error:
                raise forms.ValidationError(error)
            self.instance.location = location
        return cleaned


class TaskCreateForm(TaskForm):
    """Assignment form: the same task can be handed to several people at once,
    producing one independent task each."""

    employees = EmployeePickField(
        queryset=Employee.objects.none(),
        help_text="Each person gets their own copy of this task.",
    )

    class Meta(TaskForm.Meta):
        fields = tuple(f for f in TaskForm.Meta.fields if f != "employee")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # `employee` is declared on TaskForm, and declared fields ignore
        # Meta.fields — drop it so this form only asks for `employees`.
        self.fields.pop("employee", None)
        self.fields["employees"].queryset = _active_roster()
        self.location_for = {}

    def clean(self):
        """One location per person: each copy of the task lands where that
        employee works, so a batch spanning sites still records the right one."""
        cleaned = forms.ModelForm.clean(self)  # skip TaskForm's single-employee rule
        errors, self.location_for = [], {}
        for emp in cleaned.get("employees") or []:
            location, error = resolve_task_location(
                emp, self.data.get(f"location_for_{emp.pk}")
            )
            if error:
                errors.append(error)
            else:
                self.location_for[emp.pk] = location
        if errors:
            raise forms.ValidationError(errors)
        return cleaned
