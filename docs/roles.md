# Roles

| Role | How it is stored | Can do |
|---|---|---|
| Super Admin (Raj sir) | `User.is_superuser = True` | Everything, plus add/remove manager logins, add/remove locations, assign managers to locations |
| Manager | any other active `User` | Everything else — all locations' data, no admin screens |
| Employee | `Employee` row, no `User` | Their own texted task links; the OTP portal (Plan C) |

A person who both manages and receives work has an `Employee` row (name, phone)
whose `user` field points at their login. The link is optional in both
directions.

There is deliberately no Role model, no Group, and no Permission matrix: the
system has exactly two dashboard roles and Django already stores that
distinction. Adding a third dashboard role is the moment to revisit this — not
before.

Managers are **not** restricted by location. `Location.managers` records
responsibility for display and alert routing; it does not filter any queryset.
