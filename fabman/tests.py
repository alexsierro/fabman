import json
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.oath import totp
from django_otp.plugins.otp_totp.models import TOTPDevice
from two_factor.plugins.webauthn.models import WebauthnDevice


def _login_payload(username, password):
    return {
        'login_view-current_step': 'auth',
        'auth-username': username,
        'auth-password': password,
    }


class AdminLoginLockoutTests(TestCase):

    def setUp(self):
        self.login_url = reverse('two_factor:login')
        self.user = User.objects.create_superuser('admin', 'admin@example.com', 'correct-password')

    def test_lockout_after_five_failures_per_ip(self):
        attacker = {'HTTP_X_REAL_IP': '203.0.113.50'}
        admin_ip = {'HTTP_X_REAL_IP': '198.51.100.10'}

        for attempt in range(4):
            response = self.client.post(
                self.login_url,
                _login_payload('admin', 'wrong-password'),
                **attacker,
            )
            self.assertEqual(response.status_code, 200, f'Attempt {attempt + 1} should fail normally')

        # 5th failure triggers lockout (429 + Retry-After)
        response = self.client.post(
            self.login_url,
            _login_payload('admin', 'wrong-password'),
            **attacker,
        )
        self.assertEqual(response.status_code, 429)
        self.assertIn('Retry-After', response.headers)
        self.assertContains(response, 'img/login_error.webp', status_code=429)

        # Even the right password is blocked from the locked IP
        response = self.client.post(
            self.login_url,
            _login_payload('admin', 'correct-password'),
            **attacker,
        )
        self.assertEqual(response.status_code, 429)

        # GET /admin/login/ (302) and GET /account/login/ (200) keep healthcheck working
        self.assertEqual(self.client.get(reverse('admin:login'), **attacker).status_code, 302)
        self.assertEqual(self.client.get(self.login_url, **attacker).status_code, 200)

        # Another IP is unaffected and can still log in
        response = self.client.post(
            self.login_url,
            _login_payload('admin', 'correct-password'),
            **admin_ip,
        )
        self.assertEqual(response.status_code, 302)

    def test_successful_login_resets_failure_count(self):
        client_ip = {'HTTP_X_REAL_IP': '198.51.100.20'}

        for _ in range(3):
            response = self.client.post(
                self.login_url,
                _login_payload('admin', 'wrong-password'),
                **client_ip,
            )
            self.assertEqual(response.status_code, 200)

        # Successful login clears prior failures
        response = self.client.post(
            self.login_url,
            _login_payload('admin', 'correct-password'),
            **client_ip,
        )
        self.assertEqual(response.status_code, 302)
        self.client.logout()

        # 4 more failures still do not trigger lockout (counter was reset)
        for _ in range(4):
            response = self.client.post(
                self.login_url,
                _login_payload('admin', 'wrong-password'),
                **client_ip,
            )
            self.assertEqual(response.status_code, 200)


@override_settings(ADMIN_OTP_REQUIRED=True)
class AdminTwoFactorTests(TestCase):

    def setUp(self):
        self.login_url = reverse('two_factor:login')
        self.setup_url = reverse('two_factor:setup')
        self.admin_url = reverse('admin:index')
        self.user = User.objects.create_superuser('admin', 'admin@example.com', 'correct-password')

    def test_login_page_uses_self_hosted_template(self):
        response = self.client.get(self.login_url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'cdnjs.cloudflare.com')
        self.assertContains(response, 'img/login1.webp')

        bad = self.client.post(self.login_url, _login_payload('admin', 'wrong-password'))
        self.assertEqual(bad.status_code, 200)
        self.assertContains(bad, 'img/login_error.webp')

    def test_unenrolled_staff_redirected_to_2fa_setup_and_cannot_bypass(self):
        # Anonymous visit to /admin/ redirects through /admin/login/ to two_factor login
        response = self.client.get(self.admin_url, follow=True)
        self.assertRedirects(response, f'{self.login_url}?next={self.admin_url}')

        # Logging in without a 2FA device redirects straight to 2FA setup
        response = self.client.post(
            f'{self.login_url}?next={self.admin_url}',
            _login_payload('admin', 'correct-password'),
        )
        self.assertRedirects(response, self.setup_url)

        # Attempting to hit /admin/ directly without completing 2FA setup still redirects to setup
        response = self.client.get(self.admin_url, follow=True)
        self.assertRedirects(response, self.setup_url)
        # Setup page hides the Cancel button while unverified, and offers Log out instead of Admin
        self.assertNotContains(response, '>Cancel<')
        self.assertContains(response, reverse('account_logout'))

        # User can still log out cleanly from the setup screen
        logout_response = self.client.post(reverse('account_logout'))
        self.assertRedirects(logout_response, self.login_url)

    def test_setup_wizard_offers_totp_and_webauthn(self):
        self.client.force_login(self.user)
        # Step 1: welcome -> advance to method selection
        response = self.client.get(self.setup_url)
        self.assertEqual(response.status_code, 200)
        response = self.client.post(self.setup_url, {'fabman_setup_view-current_step': 'welcome'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="generator"')
        self.assertContains(response, 'value="webauthn"')

    def test_enrolled_staff_requires_totp_for_admin(self):
        device = TOTPDevice.objects.create(user=self.user, name='default', confirmed=True)

        # Step 1: password accepted -> advances to token step (200)
        response = self.client.post(
            f'{self.login_url}?next={self.admin_url}',
            _login_payload('admin', 'correct-password'),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'token-otp_token')
        self.assertContains(response, 'img/totp.webp')

        # Still cannot access /admin/ before completing OTP step
        self.assertEqual(self.client.get(self.admin_url).status_code, 302)

        # Step 2: valid TOTP completes login and grants access to /admin/
        token = f'{totp(device.bin_key):06d}'
        response = self.client.post(
            f'{self.login_url}?next={self.admin_url}',
            {
                'login_view-current_step': 'token',
                'token-otp_token': token,
            },
        )
        self.assertRedirects(response, self.admin_url)
        self.assertEqual(self.client.get(self.admin_url).status_code, 200)

        # Backup tokens and disable endpoints are disabled and hidden from Account Security
        self.assertEqual(self.client.get(reverse('two_factor:backup_tokens')).status_code, 404)
        self.assertEqual(self.client.post(reverse('two_factor:backup_tokens')).status_code, 404)
        self.assertEqual(self.client.get(reverse('two_factor:disable')).status_code, 404)
        profile_response = self.client.get(reverse('two_factor:profile'))
        self.assertEqual(profile_response.status_code, 200)
        self.assertNotContains(profile_response, 'Backup Tokens')

    def test_add_multiple_totp_devices_and_remove_primary(self):
        first = TOTPDevice.objects.create(user=self.user, name='default', confirmed=True)

        # Log in with the first TOTP device
        self.client.post(f'{self.login_url}?next={self.admin_url}', _login_payload('admin', 'correct-password'))
        self.client.post(
            f'{self.login_url}?next={self.admin_url}',
            {'login_view-current_step': 'token', 'token-otp_token': f'{totp(first.bin_key):06d}'},
        )

        # Cannot remove the only device
        delete_first_url = reverse('two_factor_delete_device', args=('totp', first.pk))
        self.client.post(delete_first_url)
        self.assertTrue(TOTPDevice.objects.filter(pk=first.pk).exists())

        # Enroll a second TOTP device via AddDeviceView
        add_url = reverse('two_factor_add_device')
        response = self.client.get(add_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="generator"')
        self.assertContains(response, 'value="webauthn"')

        response = self.client.post(
            add_url,
            {
                'add_device_view-current_step': 'method',
                'method-method': 'generator',
                'method-device_name': 'Backup Phone',
            },
        )
        self.assertEqual(response.status_code, 200)
        secret_key = self.client.session['django_two_factor-qr_secret_key']
        from base64 import b32decode
        second_token = f'{totp(b32decode(secret_key)):06d}'
        response = self.client.post(
            add_url,
            {
                'add_device_view-current_step': 'generator',
                'generator-token': second_token,
            },
        )
        self.assertRedirects(response, reverse('two_factor:profile'))

        devices = list(TOTPDevice.objects.filter(user=self.user, confirmed=True).order_by('pk'))
        self.assertEqual(len(devices), 2)
        second = devices[1]
        self.assertEqual(second.name, 'Backup Phone')

        # Deleting the primary device succeeds, promotes the remaining device to 'default',
        # and keeps the current session verified for /admin/
        response = self.client.post(delete_first_url)
        self.assertRedirects(response, reverse('two_factor:profile'))
        self.assertFalse(TOTPDevice.objects.filter(pk=first.pk).exists())
        second.refresh_from_db()
        self.assertEqual(second.name, 'default')
        self.assertEqual(self.client.get(self.admin_url).status_code, 200)

        # Logging in again works with the promoted second device
        self.client.logout()
        self.client.post(f'{self.login_url}?next={self.admin_url}', _login_payload('admin', 'correct-password'))
        response = self.client.post(
            f'{self.login_url}?next={self.admin_url}',
            {'login_view-current_step': 'token', 'token-otp_token': f'{totp(second.bin_key):06d}'},
        )
        self.assertRedirects(response, self.admin_url)

    def test_webauthn_setup_requests_discoverable_passkey(self):
        self.client.force_login(self.user)
        self.client.get(self.setup_url)
        self.client.post(self.setup_url, {'fabman_setup_view-current_step': 'welcome'})
        response = self.client.post(
            self.setup_url,
            {'fabman_setup_view-current_step': 'method', 'method-method': 'webauthn'},
        )
        self.assertEqual(response.status_code, 200)
        creation_opts = json.loads(self.client.session['webauthn_creation_options'])
        selection = creation_opts['authenticatorSelection']
        self.assertEqual(selection['residentKey'], 'required')
        self.assertTrue(selection['requireResidentKey'])
        self.assertEqual(selection['userVerification'], 'required')

    @patch('fabman.two_factor_views.verify_authentication_response')
    @patch('fabman.two_factor_views.parse_authentication_credential_json')
    def test_passwordless_passkey_login_grants_admin_and_prevents_replay(
        self, mock_parse, mock_verify
    ):
        device = WebauthnDevice.objects.create(
            user=self.user,
            name='default',
            confirmed=True,
            public_key='AAAA',
            key_handle='cred-123',
            sign_count=1,
        )
        mock_parse.return_value = SimpleNamespace(id='cred-123')
        mock_verify.return_value = SimpleNamespace(new_sign_count=2)

        # Login page exposes the Passkey button
        login_page = self.client.get(self.login_url)
        self.assertContains(login_page, 'passkey-login-btn')

        # Step 1: fetch challenge options
        opt_res = self.client.get(reverse('passkey_login_options'))
        self.assertEqual(opt_res.status_code, 200)
        opts = opt_res.json()
        self.assertEqual(opts['userVerification'], 'required')
        self.assertIn('passkey_login_challenge', self.client.session)

        # Step 2: verify assertion (and reject unsafe external next URL)
        verify_url = reverse('passkey_login_verify')
        verify_res = self.client.post(
            verify_url,
            data=json.dumps({'credential': {'id': 'cred-123'}, 'next': 'https://evil.example/'}),
            content_type='application/json',
        )
        self.assertEqual(verify_res.status_code, 200)
        self.assertEqual(verify_res.json()['redirect_url'], self.admin_url)

        # User is logged in AND OTP-verified -> direct access to /admin/
        self.assertEqual(self.client.get(self.admin_url).status_code, 200)
        device.refresh_from_db()
        self.assertEqual(device.sign_count, 2)
        self.assertIsNotNone(device.last_used_at)
        self.assertTrue(mock_verify.call_args.kwargs['require_user_verification'])

        # Replaying the same request fails because the challenge was popped (one-time use)
        replay_res = self.client.post(
            verify_url,
            data=json.dumps({'credential': {'id': 'cred-123'}}),
            content_type='application/json',
        )
        self.assertEqual(replay_res.status_code, 400)

    @patch('fabman.two_factor_views.parse_authentication_credential_json')
    def test_passwordless_passkey_rejects_unknown_credential(self, mock_parse):
        mock_parse.return_value = SimpleNamespace(id='unknown-cred')
        self.client.get(reverse('passkey_login_options'))
        res = self.client.post(
            reverse('passkey_login_verify'),
            data=json.dumps({'credential': {'id': 'unknown-cred'}}),
            content_type='application/json',
        )
        self.assertEqual(res.status_code, 401)


class ErrorPageTemplatesTests(TestCase):

    def test_django_error_views_render_custom_templates(self):
        from django.test import RequestFactory
        from django.views import defaults

        rf = RequestFactory()
        for handler, kwargs, status, img in (
            (defaults.permission_denied, {'exception': Exception('denied')}, 403, '/static/img/401.webp'),
            (defaults.page_not_found, {'exception': Exception('missing')}, 404, '/static/img/404.webp'),
            (defaults.server_error, {}, 500, '/static/img/500.webp'),
        ):
            response = handler(rf.get('/missing'), **kwargs)
            self.assertEqual(response.status_code, status)
            self.assertIn(img, response.content.decode('utf-8'))
