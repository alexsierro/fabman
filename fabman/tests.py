from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse


class AdminLoginLockoutTests(TestCase):

    def setUp(self):
        self.login_url = reverse('admin:login')
        self.user = User.objects.create_superuser('admin', 'admin@example.com', 'correct-password')

    def test_lockout_after_five_failures_per_ip(self):
        attacker = {'HTTP_X_REAL_IP': '203.0.113.50'}
        admin_ip = {'HTTP_X_REAL_IP': '198.51.100.10'}

        for attempt in range(4):
            response = self.client.post(
                self.login_url,
                {'username': 'admin', 'password': 'wrong-password'},
                **attacker,
            )
            self.assertEqual(response.status_code, 200, f'Attempt {attempt + 1} should fail normally')

        # 5th failure triggers lockout (429 + Retry-After)
        response = self.client.post(
            self.login_url,
            {'username': 'admin', 'password': 'wrong-password'},
            **attacker,
        )
        self.assertEqual(response.status_code, 429)
        self.assertIn('Retry-After', response.headers)

        # Even the right password is blocked from the locked IP
        response = self.client.post(
            self.login_url,
            {'username': 'admin', 'password': 'correct-password'},
            **attacker,
        )
        self.assertEqual(response.status_code, 429)

        # GET /admin/login/ still returns 200 (keeps healthcheck working)
        self.assertEqual(self.client.get(self.login_url, **attacker).status_code, 200)

        # Another IP is unaffected and can still log in
        response = self.client.post(
            self.login_url,
            {'username': 'admin', 'password': 'correct-password'},
            **admin_ip,
        )
        self.assertEqual(response.status_code, 302)

    def test_successful_login_resets_failure_count(self):
        client_ip = {'HTTP_X_REAL_IP': '198.51.100.20'}

        for _ in range(3):
            response = self.client.post(
                self.login_url,
                {'username': 'admin', 'password': 'wrong-password'},
                **client_ip,
            )
            self.assertEqual(response.status_code, 200)

        # Successful login clears prior failures
        response = self.client.post(
            self.login_url,
            {'username': 'admin', 'password': 'correct-password'},
            **client_ip,
        )
        self.assertEqual(response.status_code, 302)
        self.client.logout()

        # 4 more failures still do not trigger lockout (counter was reset)
        for _ in range(4):
            response = self.client.post(
                self.login_url,
                {'username': 'admin', 'password': 'wrong-password'},
                **client_ip,
            )
            self.assertEqual(response.status_code, 200)
