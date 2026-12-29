"""fabman URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/3.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.contrib.auth.views import LogoutView
from django.http import Http404
from django.shortcuts import redirect
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from django.utils.html import format_html
from two_factor.admin import AdminSiteOTPRequiredMixin
from two_factor.urls import urlpatterns as tf_urls
from two_factor.utils import default_device
from fabman import views
from fabman.two_factor_views import (
    AddDeviceView,
    FabmanSetupView,
    MultiDeviceProfileView,
    delete_device,
    passkey_login_options,
    passkey_login_verify,
)


class FabmanAdminSite(AdminSiteOTPRequiredMixin, admin.AdminSite):
    def has_permission(self, request):
        if not admin.AdminSite.has_permission(self, request):
            return False
        if not getattr(settings, 'ADMIN_OTP_REQUIRED', True):
            return True
        return request.user.is_verified()

    def login(self, request, extra_context=None):
        if (
            getattr(settings, 'ADMIN_OTP_REQUIRED', True)
            and request.user.is_authenticated
            and admin.AdminSite.has_permission(self, request)
            and not request.user.is_verified()
            and not default_device(request.user)
        ):
            return redirect('two_factor:setup')
        return super().login(request, extra_context=extra_context)


admin.site.__class__ = FabmanAdminSite

def _disabled_view(request):
    raise Http404()


urlpatterns = [
    path('members/', include('members.urls')),
    path('invoicing/', include('invoicing.urls')),
    #path('nonmember/', include('non_member.urls')),
    path('account/login/passkey/options/', passkey_login_options, name='passkey_login_options'),
    path('account/login/passkey/verify/', passkey_login_verify, name='passkey_login_verify'),
    path('account/two_factor/', MultiDeviceProfileView.as_view()),
    path('account/two_factor/setup/', FabmanSetupView.as_view()),
    path('account/two_factor/add/', AddDeviceView.as_view(), name='two_factor_add_device'),
    path('account/two_factor/devices/<str:kind>/<int:pk>/delete/', delete_device, name='two_factor_delete_device'),
    path('account/two_factor/backup/tokens/', _disabled_view),
    path('account/two_factor/disable/', _disabled_view),
    path('account/logout/', LogoutView.as_view(next_page='two_factor:login'), name='account_logout'),
    path('', include(tf_urls)),
    path('admin/', admin.site.urls),
    path('', include('legacy.urls')),
] + static(settings.STATIC_URL, document_root=settings.STATIC_ROOT) \
  + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

if settings.DEBUG:
    from debug_toolbar.toolbar import debug_toolbar_urls
    urlpatterns += debug_toolbar_urls()

if not settings.DEBUG:
    urlpatterns.append(path('', views.index))


admin.site.site_header = format_html(
    'Fablab Sion - FabMan <small style="font-size: 0.6em; opacity: 0.7;">{}</small>',
    settings.APP_VERSION)
admin.site.site_title = "FabMan"
admin.site.index_title = ''
