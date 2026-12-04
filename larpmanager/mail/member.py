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
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django.conf import settings as conf_settings
from django.utils import timezone, translation
from django.utils.html import escape
from django.utils.translation import gettext_lazy as _, override

from larpmanager.cache.basic import get_run_event_id
from larpmanager.cache.config import get_association_config
from larpmanager.cache.feature import get_event_features
from larpmanager.mail.accounting import _receipt_attachment_path
from larpmanager.mail.base import notify_organization_exe
from larpmanager.mail.templates import get_help_email, get_password_reminder_email
from larpmanager.models.access import get_event_organizers
from larpmanager.models.member import Badge, Member, NotificationType
from larpmanager.utils.core.headers import get_url, hdr
from larpmanager.utils.larpmanager.tasks import my_send_mail
from larpmanager.utils.users.member import update_leaderboard

if TYPE_CHECKING:
    from django.http import HttpRequest

    from larpmanager.models.accounting import AccountingItemMembership


def send_membership_confirm(request: HttpRequest, membership: Any) -> None:
    """Send confirmation email when membership application is submitted.

    Args:
        request: Django HTTP request object with user context
        membership: Membership instance that was submitted

    Side Effects:
        Sends confirmation email to member about application status

    """
    # Get user profile and set language context
    member_profile = request.user.member
    with override(member_profile.language):
        # Prepare email subject and initial body content
        email_subject = hdr(membership) + _("Membership Application Received")
        email_body = _(
            "Thank you for submitting your membership application. Your event registrations are provisionally confirmed.",
        )

        # Add review process information
        email_body += "<br /><br />" + _(
            "In accordance with our statutes, the board will review your application at the next "
            "meeting. You will receive an update by email once a decision has been made "
            "(typically within a few weeks).",
        )

        # Add payment information for approved membership
        email_body += "<br /><br />" + _(
            "Once your membership is approved, you can proceed with the payment for your registered events.",
        )

        # Check if membership fee is required and add fee information
        membership_fee_amount = int(get_association_config(membership.association_id, "membership_fee"))
        if membership_fee_amount:
            email_body += " " + _(
                "Please note that an annual membership fee of %(amount)d %(currency)s "
                "is required for each year in which you take part in our events.",
            ) % {"amount": membership_fee_amount, "currency": request.association["currency_symbol"]}

        # Add closing message and send email
        email_body += "<br /><br />" + _("Thank you for joining our community!")
        my_send_mail(email_subject, email_body, member_profile, membership)


def send_membership_payment_notification_email(membership_item: AccountingItemMembership) -> None:
    """Send notification when membership fee payment is received."""
    if membership_item.pk:
        return
    # to user
    with override(membership_item.member.language):
        subject = hdr(membership_item) + _("Membership Fee Payment Received - %(year)s") % {
            "year": membership_item.year
        }
        body = _("We have successfully received your membership fee payment for this year.")
        my_send_mail(
            subject, body, membership_item.member, membership_item, **_receipt_attachment_path(membership_item)
        )


def handle_badge_assignment_notifications(instance: Any, pk_set: Any) -> None:
    """Handle badge assignment notifications for a set of members.

    Args:
        instance: Badge instance that was assigned
        pk_set: Set of member IDs who received the badge

    Side effects:
        Sends badge achievement notification emails to members

    """
    for member_id in pk_set:
        member = Member.objects.get(pk=member_id)
        with override(member.language):
            badge = instance.show()
            subject = hdr(instance) + _("Achievement Unlocked: %(badge)s") % {"badge": badge["name"]}
            body = _("You have unlocked a new achievement!") + "<br /><br />"
            body += _("Description") + f": {badge['descr']}<br /><br />"
            profile_url = get_url(f"public/{member.uuid}/", instance)
            body += _("View your achievements on your <a href='%(url)s'>public profile</a>.") % {"url": profile_url}
            my_send_mail(subject, body, member, instance)


def on_member_badges_m2m_changed(sender: Any, **kwargs: Any) -> None:  # noqa: ARG001
    """Handle badge assignment notifications and leaderboard cache update."""
    action = kwargs.pop("action", None)
    instance: Badge | None = kwargs.pop("instance", None)
    pk_set: list[int] | None = kwargs.pop("pk_set", None)

    if action == "post_add":
        handle_badge_assignment_notifications(instance, pk_set)

    if action in ("post_add", "post_remove", "post_clear") and instance:
        update_leaderboard(instance.association_id)


def notify_membership_approved(member: Member, resp: str) -> None:
    """Send notification when membership application is approved.

    Args:
        member: Member instance whose membership was approved
        resp: Optional response message from board

    Side Effects:
        Sends approval email with payment instructions and card number

    """
    # Activate member's language for localized messages
    with override(member.language):
        # Build notification subject and body
        subject = hdr(member.membership) + _("Membership Approved!")
        body = _("Your membership application has been approved by the board. Welcome to the organization!")

        # Add card number to notification
        body += "<br /><br />" + _("Your membership card number is: <b>%(number)03d</b>.") % {
            "number": member.membership.card_number
        }

        # Add additional response details if provided
        if resp:
            body += " " + _("Additional details") + f": {resp}"

        # Check for pending payments across member's registrations
        association_id = member.membership.association_id
        member_registrations = member.registrations.filter(
            run__event__association_id=association_id,
            run__start__gte=timezone.localdate(),
        )
        requires_membership_fee = False
        unpaid_registration_links = []

        # Process each registration for payment requirements
        for registration in member_registrations:
            features = get_event_features(get_run_event_id(registration.run_id))
            run_starts_this_year = registration.run.start and registration.run.start.year == timezone.localdate().year

            # Check if membership fee is required for this event
            if run_starts_this_year and "laog" not in features:
                requires_membership_fee = True

            # Skip registrations with no payment due
            if not registration.tot_iscr:
                continue

            # Build payment link for unpaid registrations
            payment_url = get_url("accounting/pay", member.membership)
            payment_link = f"{payment_url}/{registration.run.get_slug()}"
            unpaid_registration_links.append(f" <a href='{payment_link}'><b>{registration.run.search}</b></a>")

        # Add registration payment instructions if needed
        if unpaid_registration_links:
            body += (
                "<br /><br />"
                + _("To confirm your event registration, please complete your payment within one week:")
                + " "
                + ", ".join(unpaid_registration_links)
            )

        # Add membership fee payment instructions if required
        if requires_membership_fee and get_association_config(association_id, "membership_fee"):
            membership_fee_url = get_url("accounting/membership", member.membership)
            body += "<br /><br />" + _(
                "Payment of the membership fee for this year is required to take part in the events you are registered for. "
                "You can pay your fee <a href='%(url)s'>here</a>.",
            ) % {"url": membership_fee_url}

        # Send the notification email
        my_send_mail(subject, body, member, member.membership)


def notify_membership_reject(member: Any, resp: Any) -> None:
    """Send notification when membership application is rejected."""
    # Manda Mail
    with override(member.language):
        subject = hdr(member.membership) + _("Membership Application Status")
        body = _("We regret to inform you that your membership application was not approved by the board.")
        if resp:
            body += " " + _("Reason") + f": {resp}"
        membership_url = get_url("membership", member.membership)
        body += "<br /><br />" + _(
            "You can review and submit again your data <a href='%(url)s'>here</a>.",
        ) % {"url": membership_url}
        body += " " + _("If you have questions, feel free to contact us.")
        my_send_mail(subject, body, member, member.membership)


def send_help_question_notification_email(instance: Any) -> None:
    """Send notifications for help questions and answers.

    Args:
        instance: HelpQuestion instance being saved

    Side effects:
        Sends notifications to organizers for questions or to users for answers

    """
    if instance.pk:
        return

    member = instance.member

    if instance.is_user:
        if instance.run:
            for organizer in get_event_organizers(instance.run_id):
                with override(organizer.language):
                    subject, body = get_help_email(instance)
                    subject += " " + _("for %(event)s") % {"event": instance.run}
                    url = get_url(
                        f"{instance.run.get_slug()}/manage/questions/",
                        instance,
                    )
                    body += "<br /><br />" + _("(<a href='%(url)s'>Reply here</a>)") % {"url": url}
                    my_send_mail(subject, body, organizer, instance.run)

        elif instance.association:
            notify_organization_exe(instance.association, instance, notification_type=NotificationType.HELP_QUESTION)
        else:
            with translation.override(conf_settings.LANGUAGE_CODE):
                subject, body = get_help_email(instance)
            for _name, email in conf_settings.ADMINS:
                my_send_mail(subject, body, email, instance)

    else:
        # new answer
        with override(member.language):
            subject = hdr(instance) + _("New Answer Received")
            body = _("Your question has been answered") + f": {escape(instance.text)}"

            url = get_url(f"{instance.run.get_slug()}/help", instance) if instance.run else get_url("help", instance)

            body += "<br /><br />" + _("(<a href='%(url)s'>View reply</a>)") % {"url": url}

            my_send_mail(subject, body, member, instance)


def send_chat_message_notification_email(instance: Any) -> None:
    """Send notification for new chat messages."""
    if instance.pk:
        return
    with override(instance.receiver.language):
        subject = hdr(instance) + _("New message from %(user)s") % {"user": instance.sender.display_member()}
        chat_url = get_url(f"chat/{instance.sender.uuid}/", instance)
        email_body = f"<br /><br />{escape(instance.message)} (<a href='{chat_url}'>" + _("reply here") + "</a>)"
        my_send_mail(subject, email_body, instance.receiver, instance)


# ACTIVATION ACCOUNT


def send_password_reset_remainder(membership: Any) -> None:
    """Send password reset reminder to association executives and admins."""
    association = membership.association
    notify_organization_exe(association, membership, notification_type=NotificationType.PASSWORD_REMINDER)

    with translation.override(conf_settings.LANGUAGE_CODE):
        subject, body = get_password_reminder_email(membership)
    for _admin_name, admin_email in conf_settings.ADMINS:
        my_send_mail(subject, body, admin_email, association)
