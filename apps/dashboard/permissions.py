"""Role gate. Relay has exactly two kinds of login: the Super Admin
(User.is_superuser) and managers (every other active User). Employees do not
have User rows at all — they sign in through the OTP portal.

ponytail: Django's own is_superuser flag carries the whole distinction, so
there is no Role model to keep in sync. If a third dashboard role ever appears,
that is the moment to introduce one — not before.
"""
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect


def superuser_required(view):
    """Super Admin only. Managers land back on the overview with a message
    rather than a bare 403 — they are staff, not intruders."""

    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        if not request.user.is_superuser:
            messages.error(request, "That area is for the super admin only.")
            return redirect("dashboard:overview")
        return view(request, *args, **kwargs)

    return wrapper
