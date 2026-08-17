from django.test import TestCase

# Create your tests here.


from apps.accounts.models import Employee


class EmployeeUserLinkTests(TestCase):
    """A person may have a phone (Employee), a login (User), or both."""

    def setUp(self):
        from django.contrib.auth.models import User

        self.user = User.objects.create_user(username="priya", password="pw")
        self.emp = Employee.objects.create(
            name="Priya", phone="+15550009999",
            employee_type=Employee.Type.MANAGEMENT,
        )

    def test_employee_starts_unlinked(self):
        self.assertIsNone(self.emp.user)

    def test_linking_works_in_both_directions(self):
        self.emp.user = self.user
        self.emp.save(update_fields=["user"])
        self.user.refresh_from_db()
        self.assertEqual(self.user.employee, self.emp)

    def test_deleting_the_login_keeps_the_employee(self):
        """Removing a manager must not erase the person or their history."""
        self.emp.user = self.user
        self.emp.save(update_fields=["user"])
        self.user.delete()
        self.emp.refresh_from_db()
        self.assertIsNone(self.emp.user)
        self.assertEqual(self.emp.name, "Priya")
