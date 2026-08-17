from django.contrib.auth.models import User
from django.test import TestCase

from apps.locations.models import Location


class LocationManagerTests(TestCase):
    """Assigning a manager records responsibility. It must NOT filter data —
    managers see every location by design."""

    def setUp(self):
        self.site = Location.objects.create(
            name="North Clinic", address="1 North St", city="Testville", state="TX",
        )
        self.priya = User.objects.create_user(username="priya", password="pw")

    def test_a_location_starts_with_no_managers(self):
        self.assertEqual(self.site.managers.count(), 0)

    def test_assigning_a_manager_is_visible_from_both_sides(self):
        self.site.managers.add(self.priya)
        self.assertIn(self.priya, self.site.managers.all())
        self.assertIn(self.site, self.priya.managed_locations.all())

    def test_a_manager_can_run_more_than_one_site(self):
        south = Location.objects.create(
            name="South Clinic", address="2 South St", city="Testville", state="TX",
        )
        self.site.managers.add(self.priya)
        south.managers.add(self.priya)
        self.assertEqual(self.priya.managed_locations.count(), 2)
