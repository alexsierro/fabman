import json

from axes.handlers.proxy import AxesProxyHandler
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import REDIRECT_FIELD_NAME, login
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, resolve_url
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
import django_otp
from django_otp.decorators import otp_required
from django_otp.plugins.otp_totp.models import TOTPDevice
from two_factor.forms import MethodForm, TOTPDeviceForm
from two_factor.plugins.webauthn.models import WebauthnDevice
from two_factor.utils import default_device
from two_factor.views import ProfileView as BaseProfileView, SetupView
from webauthn import (
    generate_authentication_options,
    options_to_json,
    verify_authentication_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.exceptions import (
    InvalidAuthenticationResponse,
    InvalidJSONStructure,
)
from webauthn.helpers.parse_authentication_credential_json import (
    parse_authentication_credential_json,
)
from webauthn.helpers.structs import UserVerificationRequirement


def _user_devices(user):
    totp_devices = list(TOTPDevice.objects.filter(user=user, confirmed=True).order_by('pk'))
    webauthn_devices = list(WebauthnDevice.objects.filter(user=user, confirmed=True).order_by('pk'))
    return totp_devices, webauthn_devices


def _webauthn_rp_id(request):
    return getattr(settings, 'TWO_FACTOR_WEBAUTHN_RP_ID', None) or request.get_host().split(':')[0]


def _webauthn_origin(request):
    scheme = 'https' if request.is_secure() else 'http'
    return f'{scheme}://{request.get_host()}'


def _upgrade_creation_options_for_passkey(request):
    raw = request.session.get('webauthn_creation_options')
    if not raw:
        return
    options = json.loads(raw)
    selection = options.setdefault('authenticatorSelection', {})
    selection['residentKey'] = 'required'
    selection['requireResidentKey'] = True
    selection['userVerification'] = 'required'
    request.session['webauthn_creation_options'] = json.dumps(options)


class FabmanSetupView(SetupView):
    def get_form(self, step=None, data=None, files=None):
        form = super().get_form(step=step, data=data, files=files)
        if (step or self.steps.current) == 'webauthn' and not data:
            _upgrade_creation_options_for_passkey(self.request)
        return form


class MultiDeviceProfileView(BaseProfileView):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        totp_devices, webauthn_devices = _user_devices(self.request.user)
        devices = [
            {
                'kind': 'totp',
                'id': device.pk,
                'name': device.name,
                'type_label': 'Authenticator app (TOTP)',
                'is_primary': device.name == 'default',
            }
            for device in totp_devices
        ] + [
            {
                'kind': 'webauthn',
                'id': device.pk,
                'name': device.name,
                'type_label': 'Passkey / WebAuthn',
                'is_primary': device.name == 'default',
            }
            for device in webauthn_devices
        ]
        context['devices'] = devices
        context['can_remove_device'] = len(devices) > 1
        return context


class AddDeviceMethodForm(MethodForm):
    device_name = forms.CharField(
        label='Device label (optional)',
        max_length=64,
        required=False,
        help_text='e.g. Phone, YubiKey, Laptop Touch ID',
    )


@method_decorator([never_cache, otp_required], name='dispatch')
class AddDeviceView(FabmanSetupView):
    success_url = 'two_factor:profile'
    form_list = (
        ('method', AddDeviceMethodForm),
    )

    def get(self, request, *args, **kwargs):
        # Bypass SetupView's single-device guard so verified users can enroll extra devices.
        return super(SetupView, self).get(request, *args, **kwargs)

    def get_context_data(self, form, **kwargs):
        context = super().get_context_data(form, **kwargs)
        context['cancel_url'] = resolve_url('two_factor:profile')
        return context

    def done(self, form_list, **kwargs):
        try:
            del self.request.session[self.session_key_name]
        except KeyError:
            pass

        method = self.get_method()
        if method.code == 'generator':
            form = [form for form in form_list if isinstance(form, TOTPDeviceForm)][0]
            device = form.save()
        elif method.code == 'webauthn':
            device = self.get_device()
            device.confirmed = True
            device.save()
        else:
            return super().done(form_list, **kwargs)

        method_data = self.storage.validated_step_data.get('method', {})
        label = (method_data.get('device_name') or '').strip()
        if not label:
            count = type(device).objects.filter(user=self.request.user, confirmed=True).count()
            prefix = 'Authenticator' if method.code == 'generator' else 'Passkey'
            label = f'{prefix} #{count}'
        if label == 'default' and default_device(self.request.user):
            label = f'{label} (2)'

        device.name = label
        device.save(update_fields=['name'])
        messages.success(self.request, f'Added 2FA device "{device.name}".')
        return redirect(self.get_success_url())


@never_cache
@otp_required
@require_POST
def delete_device(request, kind, pk):
    model = {'totp': TOTPDevice, 'webauthn': WebauthnDevice}.get(kind)
    if model is None:
        raise Http404()

    device = get_object_or_404(model, pk=pk, user=request.user, confirmed=True)
    totp_devices, webauthn_devices = _user_devices(request.user)
    all_devices = totp_devices + webauthn_devices
    if len(all_devices) <= 1:
        messages.error(request, 'Cannot remove your last 2FA device. Add another device first.')
        return redirect('two_factor:profile')

    was_default = device.name == 'default'
    was_session_device = getattr(request.user, 'otp_device', None) == device
    device_name = device.name
    device.delete()

    remaining_totp, remaining_webauthn = _user_devices(request.user)
    remaining = remaining_totp + remaining_webauthn
    if remaining:
        replacement = remaining[0]
        if was_default and not any(d.name == 'default' for d in remaining):
            replacement.name = 'default'
            replacement.save(update_fields=['name'])
        if was_session_device:
            django_otp.login(request, replacement)

    messages.success(request, f'Removed 2FA device "{device_name}".')
    return redirect('two_factor:profile')


@never_cache
@require_GET
def passkey_login_options(request):
    options = generate_authentication_options(
        rp_id=_webauthn_rp_id(request),
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    request.session['passkey_login_challenge'] = bytes_to_base64url(options.challenge)
    return HttpResponse(options_to_json(options), content_type='application/json')


@never_cache
@require_POST
def passkey_login_verify(request):
    if AxesProxyHandler.is_locked(request):
        return JsonResponse({'error': 'Too many failed login attempts. Try again later.'}, status=429)

    challenge = request.session.pop('passkey_login_challenge', None)
    if not challenge:
        return JsonResponse({'error': 'Passkey challenge expired. Please try again.'}, status=400)

    try:
        payload = json.loads(request.body.decode('utf-8'))
        credential_data = payload.get('credential')
        parsed = parse_authentication_credential_json(credential_data)
    except (ValueError, TypeError, InvalidJSONStructure):
        return JsonResponse({'error': 'Invalid passkey payload.'}, status=400)

    device = WebauthnDevice.objects.select_related('user').filter(
        key_handle=parsed.id, confirmed=True
    ).first()
    if device is None or not device.user.is_active:
        return JsonResponse({'error': 'Passkey not recognized.'}, status=401)

    try:
        verified = verify_authentication_response(
            credential=parsed,
            expected_challenge=base64url_to_bytes(challenge),
            expected_rp_id=_webauthn_rp_id(request),
            expected_origin=_webauthn_origin(request),
            credential_public_key=base64url_to_bytes(device.public_key),
            credential_current_sign_count=device.sign_count,
            require_user_verification=True,
        )
    except InvalidAuthenticationResponse:
        return JsonResponse({'error': 'Passkey verification failed.'}, status=401)

    device.sign_count = verified.new_sign_count
    device.last_used_at = timezone.now()
    device.save(update_fields=['sign_count', 'last_used_at'])

    login(request, device.user, backend='django.contrib.auth.backends.ModelBackend')
    django_otp.login(request, device)

    next_url = payload.get(REDIRECT_FIELD_NAME) or ''
    if not url_has_allowed_host_and_scheme(
        url=next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        next_url = resolve_url(settings.LOGIN_REDIRECT_URL)

    return JsonResponse({'redirect_url': next_url})
