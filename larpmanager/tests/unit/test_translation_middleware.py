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

"""Tests for the association translation middleware."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory
from django.utils import translation
from django.utils.translation import gettext_lazy

from larpmanager.middleware.translation import AssociationTranslationMiddleware
from larpmanager.models.association import AssociationTranslation
from larpmanager.tests.unit.base import BaseTestCase

MESSAGE = "You must be registered to view this page"


class TestAssociationTranslationMiddleware(BaseTestCase):
    """Test that the request language survives the cleanup of the translation overrides."""

    def tearDown(self) -> None:
        """Reset the active language."""
        translation.deactivate()
        super().tearDown()

    def _request(self, language: str) -> HttpRequest:
        """Return a request in the given language, with session and message storage."""
        request = RequestFactory().get("/")
        SessionMiddleware(lambda _request: HttpResponse()).process_request(request)
        MessageMiddleware(lambda _request: HttpResponse()).process_request(request)
        request.LANGUAGE_CODE = language
        request.association = {"id": self.get_association().id}
        translation.activate(language)
        return request

    def test_request_language_kept_after_response(self) -> None:
        """After the response the request language is still active, without the overrides."""
        request = self._request("de")
        middleware = AssociationTranslationMiddleware(lambda _request: HttpResponse())
        middleware.process_request(request)
        middleware.process_response(request, HttpResponse())
        assert translation.get_language() == "de"
        assert translation.gettext(MESSAGE) != MESSAGE

    def test_lazy_message_stored_translated(self) -> None:
        """A message added with a lazy string is stored in the language of the request."""
        request = self._request("de")
        messages.warning(request, gettext_lazy(MESSAGE))
        middleware = AssociationTranslationMiddleware(lambda _request: HttpResponse())
        middleware.process_request(request)
        response = middleware.process_response(request, HttpResponse())
        MessageMiddleware(lambda _request: HttpResponse()).process_response(request, response)

        translation.activate("en")
        stored = [str(message) for message in messages.get_messages(request)]
        assert stored == ["Du musst registriert sein, um diese Seite zu sehen"]

    def test_lazy_message_stored_with_association_override(self) -> None:
        """A message added with a lazy string is stored with the association custom translation."""
        AssociationTranslation.objects.create(
            association=self.get_association(), language="de", msgid=MESSAGE, msgstr="Eigene Meldung"
        )
        request = self._request("de")
        messages.warning(request, gettext_lazy(MESSAGE))
        middleware = AssociationTranslationMiddleware(lambda _request: HttpResponse())
        middleware.process_request(request)
        response = middleware.process_response(request, HttpResponse())
        MessageMiddleware(lambda _request: HttpResponse()).process_response(request, response)

        translation.activate("en")
        stored = [str(message) for message in messages.get_messages(request)]
        assert stored == ["Eigene Meldung"]
