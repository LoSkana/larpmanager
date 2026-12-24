# LarpManager - https://larpmanager.com
# Copyright (C) 2025 Scanagatta Mauro
#
# This file is part of LarpManager and is dual-licensed:
#
# 1. Under the terms of the GNU Affero General Public License (AGPL) version 3,
#    as published by the Free Software Foundation. You may use, modify, and
#    distribute this file under those terms.
#
# 2. Under a commercial license, allowing use in closed-source or proprietary
#    environments without the obligations of the AGPL.
#
# If you have obtained this file under the AGPL, and you make it available over
# a network, you must also make the complete source code available under the same license.
#
# For more information or to purchase a commercial license, contact:
# commercial@larpmanager.com
#
# SPDX-License-Identifier: AGPL-3.0-or-later OR Proprietary

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.shortcuts import redirect
from django.templatetags.static import static as static_url
from django.urls import include, path
from django.views.generic.base import RedirectView, TemplateView

from larpmanager.views import auth as views_auth
from larpmanager.views import larpmanager as views_lm

def redirect_register(request):
    return redirect('/register')


def redirect_favicon(request):
    """Redirect the root favicon requested by browsers and crawlers to the static icon."""
    return redirect(static_url('favicon.ico'), permanent=True)

urlpatterns = [
    path('admin/', admin.site.urls),
    path('tinymce/', include('tinymce.urls')),
    path('accounts/register/', redirect_register, name='django_registration_register'),
    path('accounts/', include('django_registration.backends.one_step.urls')),
    # Shadows the allauth credential login: the only one is the 'login' page
    path('accounts/login/', RedirectView.as_view(pattern_name='login', query_string=True)),
    # Shadows the allauth signup, that skips captcha, data sharing consent and membership.
    # Signups through a social login use their own url
    path('accounts/signup/', RedirectView.as_view(pattern_name='registration_register', query_string=True)),
    # Shadow the allauth pages, that need no other proof than the open session
    path('accounts/password/set/', views_auth.set_first_password),
    path('accounts/email/', views_auth.manage_email_addresses),
    path('accounts/', include('allauth.urls')),
    path('i18n/', include('django.conf.urls.i18n')),
    path('select2/', include('django_select2.urls')),
    path('favicon.ico', redirect_favicon),
    path(
        'robots.txt',
        TemplateView.as_view(template_name='robots.txt', content_type='text/plain'),
    ),
    path(
        'llms.txt',
        views_lm.llms,
        name='llms',
    ),
    path(
        'llms-full.txt',
        views_lm.llms_full,
        name='llms_full',
    ),
    path('__debug__/', include('debug_toolbar.urls')),
    path('', include('larpmanager.urls')),
]

# Error handlers are only read from the root urlconf
handler500 = 'larpmanager.views.base.error_500'

# Serve static and media files only in development
if settings.DEBUG:
    urlpatterns.extend(static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT))
    urlpatterns.extend(static(settings.STATIC_URL, document_root=settings.STATIC_ROOT))
