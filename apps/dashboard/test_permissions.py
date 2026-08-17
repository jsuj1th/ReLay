"""The Super Admin gate. Managers are ordinary Users; Raj sir is is_superuser."""
from django.contrib.auth.models import User
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware

from apps.dashboard.permissions import superuser_required


@superuser_required
def sample_view(request):
    return HttpResponse("secret")


class SuperuserRequiredTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.boss = User.objects.create_superuser(
            username="raj", password="pw", email="raj@example.com",
        )
        self.manager = User.objects.create_user(username="priya", password="pw")

    def _request(self, user):
        """A request with the session/message machinery the decorator needs."""
        request = self.factory.get("/dashboard/users/")
        request.user = user
        SessionMiddleware(lambda r: None).process_request(request)
        MessageMiddleware(lambda r: None).process_request(request)
        return request

    def test_superuser_passes_through(self):
        response = sample_view(self._request(self.boss))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"secret")

    def test_manager_is_redirected_to_the_overview(self):
        response = sample_view(self._request(self.manager))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, "/dashboard/")

    def test_anonymous_is_sent_to_login(self):
        from django.contrib.auth.models import AnonymousUser

        response = sample_view(self._request(AnonymousUser()))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/dashboard/login/", response.url)
