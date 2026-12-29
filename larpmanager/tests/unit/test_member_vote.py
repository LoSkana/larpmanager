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

"""Tests for the vote of the members."""

import re
from http import HTTPStatus

from django.contrib.auth.models import User
from django.urls import reverse
from django.utils import timezone

from larpmanager.cache.config import save_single_config
from larpmanager.cache.feature import reset_association_features
from larpmanager.models.base import Feature
from larpmanager.models.member import Member, Vote
from larpmanager.tests.unit.base import BaseTestCase


class TestMemberVote(BaseTestCase):
    """The votes sent by the page are registered, within the limits set by the association."""

    def setUp(self) -> None:
        """Open a vote with three candidates, up to two votes each."""
        super().setUp()
        self.association = self.get_association()
        feature, _created = Feature.objects.get_or_create(slug="vote", defaults={"overall": True})
        membership = Feature.objects.filter(slug="membership").first()
        self.association.features.add(feature)
        if membership:
            self.association.features.remove(membership)
        reset_association_features(self.association.id)

        self.voter = self._create_member("vote_voter")
        self.candidates = [self._create_member(f"vote_candidate{index}") for index in range(3)]
        self._configure(
            vote_open="True",
            vote_candidates=",".join(str(candidate.id) for candidate in self.candidates),
            vote_min="1",
            vote_max="2",
        )

        self.client.force_login(self.voter.user, backend="django.contrib.auth.backends.ModelBackend")
        session = self.client.session
        session["debug_slug"] = self.association.slug
        session.save()

    @staticmethod
    def _create_member(username: str) -> Member:
        return User.objects.create_user(username=username, email=f"{username}@example.com").member

    def _configure(self, **configs: str) -> None:
        for name, value in configs.items():
            save_single_config(self.association, name, value)

    def _vote(self, *names: str) -> None:
        response = self.client.post(reverse("vote"), dict.fromkeys(names, "on"), follow=True)
        assert response.status_code == HTTPStatus.OK

    def _voted(self) -> set[int]:
        votes = Vote.objects.filter(member=self.voter, association=self.association, year=timezone.localdate().year)
        return set(votes.values_list("candidate_id", flat=True))

    def _field(self, candidate: Member) -> str:
        return f"vote_{candidate.uuid}"

    def test_votes_of_the_page_registered(self) -> None:
        """The fields shown by the page are the ones registered."""
        content = self.client.get(reverse("vote")).content.decode()
        names = set(re.findall(r'name="(vote_[^"]+)"', content))
        assert names == {self._field(candidate) for candidate in self.candidates}

        self._vote(self._field(self.candidates[0]), self._field(self.candidates[2]))

        assert self._voted() == {self.candidates[0].id, self.candidates[2].id}
        assert self.client.get(reverse("vote")).context["done"]

    def test_votes_over_limits_rejected(self) -> None:
        """Too many votes, or none, are not registered."""
        self._vote(*[self._field(candidate) for candidate in self.candidates])
        assert not self._voted()

        self._vote()
        assert not self._voted()

    def test_closed_vote_rejected(self) -> None:
        """Votes sent while the vote is closed are not registered."""
        self._configure(vote_open="False")
        self._vote(self._field(self.candidates[0]))
        assert not self._voted()

    def test_only_candidates_can_be_voted(self) -> None:
        """A vote for a member who is not a candidate is ignored."""
        self._vote(self._field(self.voter))
        assert not self._voted()

    def test_second_vote_ignored(self) -> None:
        """A member who already voted cannot change or add votes."""
        self._vote(self._field(self.candidates[0]))
        self._vote(self._field(self.candidates[1]))
        assert self._voted() == {self.candidates[0].id}

    def test_presentation_sanitized(self) -> None:
        """Scripts in the presentation of a candidate are not sent to the voters."""
        Member.objects.filter(pk=self.candidates[0].pk).update(presentation="<b>Hello</b><img src=x onerror=run()>")
        content = self.client.get(reverse("vote")).content.decode()
        assert "<b>Hello</b>" in content
        assert "onerror" not in content
