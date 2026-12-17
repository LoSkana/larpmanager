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
"""Unit tests for the navigation language resolution."""

from types import SimpleNamespace

from django.conf import settings as conf_settings
from django.test import RequestFactory, override_settings
from django.utils import translation

from larpmanager.middleware.locale import LocaleAdvMiddleware
from larpmanager.models.member import default_member_language
from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.core.language import installation_language, request_language, supported_language


class TestSupportedLanguage(BaseTestCase):
    """Tests the mapping of language codes to supported languages."""

    def test_base_language(self) -> None:
        """Regional variants map to their supported base language."""
        assert supported_language("pt-BR") == "pt"
        assert supported_language("de-ch") == "de"
        assert supported_language("it") == "it"

    def test_unsupported_language(self) -> None:
        """Empty or unsupported codes return None."""
        assert supported_language(None) is None
        assert supported_language("") is None
        assert supported_language("zh-hans") is None

    @override_settings(LANGUAGE_CODE="de-de")
    def test_installation_language_variant(self) -> None:
        """A regional installation language maps to its base language."""
        assert installation_language() == "de"

    @override_settings(LANGUAGE_CODE="xx")
    def test_installation_language_unsupported(self) -> None:
        """An unsupported installation language falls back to English."""
        assert installation_language() == "en"


@override_settings(LANGUAGE_CODE="de")
class TestRequestLanguage(BaseTestCase):
    """Tests the language detected from the request."""

    def test_cookie_wins(self) -> None:
        """The language cookie has priority over the browser language."""
        request = RequestFactory().get("/", HTTP_ACCEPT_LANGUAGE="fr")
        request.COOKIES[conf_settings.LANGUAGE_COOKIE_NAME] = "it"
        assert request_language(request) == "it"

    def test_accept_language_quality(self) -> None:
        """The supported browser language with the highest quality is used."""
        request = RequestFactory().get("/", HTTP_ACCEPT_LANGUAGE="zh;q=0.9,es;q=0.5,pt-BR;q=0.8")
        assert request_language(request) == "pt"

    def test_accept_language_wildcard(self) -> None:
        """A wildcard stops the scan and falls back to the installation language."""
        request = RequestFactory().get("/", HTTP_ACCEPT_LANGUAGE="zh,*;q=0.5,fr;q=0.1")
        assert request_language(request) == "de"

    def test_installation_fallback(self) -> None:
        """Unsupported or missing browser languages fall back to the installation language."""
        assert request_language(RequestFactory().get("/", HTTP_ACCEPT_LANGUAGE="zh")) == "de"
        assert request_language(RequestFactory().get("/")) == "de"

    def test_member_preference(self) -> None:
        """The member preference wins, otherwise the request language is used."""
        request = RequestFactory().get("/", HTTP_ACCEPT_LANGUAGE="fr")
        request.user = SimpleNamespace(member=SimpleNamespace(language="it"))
        assert LocaleAdvMiddleware.get_lang(request) == "it"

        request.user = SimpleNamespace(member=SimpleNamespace(language=None))
        assert LocaleAdvMiddleware.get_lang(request) == "fr"

        request.user = SimpleNamespace()
        assert LocaleAdvMiddleware.get_lang(request) == "fr"


@override_settings(LANGUAGE_CODE="de")
class TestDefaultMemberLanguage(BaseTestCase):
    """Tests the navigation language given to new members."""

    def test_active_language(self) -> None:
        """New members get the active request language."""
        with translation.override("it"):
            assert default_member_language() == "it"

    def test_no_active_language(self) -> None:
        """Without an active language, new members get the installation language."""
        with translation.override(None):
            assert default_member_language() == "de"
