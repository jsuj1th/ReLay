from django import forms
from datetime import time, datetime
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

    class Meta:
        model = Task
        fields = ("title", "description", "employee", "location", "due_date",
                  "due_time", "notify_time", "nag_until_done", "proof", "recurrence")
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "employee": forms.Select(attrs={"class": "form-control"}),
            "location": forms.Select(attrs={"class": "form-control"}),
            "due_date": forms.DateInput(attrs={"type": "date", "class": "form-control"}),
            "due_time": forms.TimeInput(attrs={"type": "time", "class": "form-control"}),
            "notify_time": forms.TimeInput(attrs={"type": "time", "class": "form-control"}),
            "proof": forms.Select(attrs={"class": "form-control"}),
            "recurrence": forms.Select(attrs={"class": "form-control"}),
        }
        help_texts = {
            "due_time": "Deadline time of day. Leave blank for end of day.",
            "notify_time": "Recurring tasks are created and texted at this time.",
            "nag_until_done": "Text every 24 hours after the deadline until it's done.",
            "proof": "What the employee must submit when marking this done.",
            "recurrence": "Repeats are generated hourly by the run_tasks command.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "employee" in self.fields:
            self.fields["employee"].queryset = Employee.objects.filter(
                is_active=True
            ).order_by("name")
        self.fields["location"].required = False
        self.fields["description"].required = False
        self.fields["due_time"].required = False


class TaskCreateForm(TaskForm):
    """Assignment form: the same task can be handed to several people at once,
    producing one independent task each."""

    employees = forms.ModelMultipleChoiceField(
        queryset=Employee.objects.none(),
        widget=forms.SelectMultiple(attrs={"class": "form-control", "size": 8}),
        help_text="Pick one or more. Each person gets their own copy of this task.",
    )

    class Meta(TaskForm.Meta):
        fields = tuple(f for f in TaskForm.Meta.fields if f != "employee")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employees"].queryset = Employee.objects.filter(
            is_active=True
        ).order_by("name")
