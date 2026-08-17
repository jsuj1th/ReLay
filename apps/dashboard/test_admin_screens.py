"""Super-Admin-only screens: managing manager logins and locations."""
from django.contrib.auth.models import User
from django.test import Client, TestCase

from apps.accounts.models import Employee
from apps.locations.models import Location


class ManagerAccountTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.boss = User.objects.create_superuser(
            username="raj", password="pw", email="raj@example.com",
        )
        self.manager = User.objects.create_user(username="priya", password="pw")
        self.client.force_login(self.boss)

    def test_managers_cannot_open_the_users_screen(self):
        self.client.force_login(self.manager)
        response = self.client.get("/dashboard/users/")
        self.assertRedirects(response, "/dashboard/")

    def test_super_admin_sees_every_login(self):
        response = self.client.get("/dashboard/users/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "priya")
        self.assertContains(response, "raj")

    def test_creating_a_manager(self):
        response = self.client.post("/dashboard/users/new/", {
            "username": "sam",
            "email": "sam@example.com",
            "password1": "a-good-long-passphrase",
            "password2": "a-good-long-passphrase",
        })
        self.assertRedirects(response, "/dashboard/users/")
        sam = User.objects.get(username="sam")
        self.assertFalse(sam.is_superuser)   # new logins are managers, never bosses
        self.assertTrue(sam.is_active)

    def test_creating_a_manager_can_link_an_employee(self):
        priya_emp = Employee.objects.create(
            name="Priya", phone="+15550009999",
            employee_type=Employee.Type.MANAGEMENT,
        )
        self.client.post("/dashboard/users/new/", {
            "username": "sam",
            "email": "",
            "password1": "a-good-long-passphrase",
            "password2": "a-good-long-passphrase",
            "employee": priya_emp.pk,
        })
        priya_emp.refresh_from_db()
        self.assertEqual(priya_emp.user.username, "sam")

    def test_mismatched_passwords_are_rejected(self):
        response = self.client.post("/dashboard/users/new/", {
            "username": "sam",
            "email": "",
            "password1": "a-good-long-passphrase",
            "password2": "something-else-entirely",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username="sam").exists())

    def test_removing_a_manager(self):
        response = self.client.post(f"/dashboard/users/{self.manager.pk}/delete/")
        self.assertRedirects(response, "/dashboard/users/")
        self.assertFalse(User.objects.filter(pk=self.manager.pk).exists())

    def test_removing_a_manager_keeps_their_employee_record(self):
        emp = Employee.objects.create(
            name="Priya", phone="+15550009999",
            employee_type=Employee.Type.MANAGEMENT, user=self.manager,
        )
        self.client.post(f"/dashboard/users/{self.manager.pk}/delete/")
        emp.refresh_from_db()
        self.assertIsNone(emp.user)
        self.assertEqual(emp.name, "Priya")

    def test_the_super_admin_cannot_delete_themselves(self):
        response = self.client.post(f"/dashboard/users/{self.boss.pk}/delete/")
        self.assertRedirects(response, "/dashboard/users/")
        self.assertTrue(User.objects.filter(pk=self.boss.pk).exists())

    def test_delete_rejects_get(self):
        response = self.client.get(f"/dashboard/users/{self.manager.pk}/delete/")
        self.assertEqual(response.status_code, 405)

    def test_resetting_a_password(self):
        self.client.post(f"/dashboard/users/{self.manager.pk}/reset-password/", {
            "new_password1": "a-fresh-long-passphrase",
            "new_password2": "a-fresh-long-passphrase",
        })
        self.manager.refresh_from_db()
        self.assertTrue(self.manager.check_password("a-fresh-long-passphrase"))
