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

import logging
from functools import partial
from typing import TYPE_CHECKING, Any

from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _, override

from larpmanager.cache.basic import get_run_association_id, get_run_basic_cache
from larpmanager.cache.config import get_association_config, get_member_config
from larpmanager.mail.templates import (
    get_character_full_options_organizer_email,
    get_character_full_options_organizer_text,
    get_help_email,
    get_invoice_email,
    get_notify_refund_email,
    get_password_reminder_email,
    get_password_reset_url,
    get_pay_credit_email,
    get_pay_money_email,
    get_pay_token_email,
    get_registration_cancel_organizer_email,
    get_registration_new_organizer_email,
    get_registration_request_new_organizer_email,
    get_registration_update_organizer_email,
    get_token_credit_name,
)
from larpmanager.models.accounting import AccountingItemPayment, PaymentInvoice, RefundRequest
from larpmanager.models.association import Association
from larpmanager.models.member import Member, Membership, NotificationQueue, NotificationType
from larpmanager.models.miscellanea import HelpQuestion
from larpmanager.models.registration import Registration
from larpmanager.models.writing import Character
from larpmanager.utils.core.common import get_exec_language
from larpmanager.utils.core.headers import get_url, hdr_run
from larpmanager.utils.larpmanager.tasks import my_send_mail
from larpmanager.utils.registrations.characters import get_characters_full_options
from larpmanager.utils.users.member import queue_executive_notification, queue_organizer_notification

if TYPE_CHECKING:
    from larpmanager.models.event import Run

logger = logging.getLogger(__name__)


def my_send_digest_email(
    member: Member,
    run: Run,
    instance: Any,
    notification_type: Any,
) -> None:
    """Send notification email to a single organizer with digest mode support.

    Centralizes the logic for sending email to an organizer. Checks their personal
    digest preference:
    - If digest mode is enabled: queues notification for daily digest
    - If digest mode is disabled: sends immediate email

    This function standardizes email/notification handling across the codebase,
    replacing duplicate digest_mode checks. The appropriate email generator is
    selected based on the notification_type.

    Args:
        member: Member instance to notify
        run: Run instance for which to send the notification
        instance: Object of the notification (Registration, AccountingItemPayment, PaymentInvoice, etc.)
        notification_type: Type of notification for the queue (from NotificationType enum)

    Returns:
        None
    """
    # Digest mode enabled: queue for daily summary
    if get_member_config(member.pk, "mail_orga_digest"):
        object_id = getattr(instance, "id", None) or 0
        queue_organizer_notification(run=run, member=member, notification_type=notification_type, object_id=object_id)
        return

    generator = _get_run_notification_generator(notification_type)
    if generator is None:
        msg = f"Unknown notification type: {notification_type}"
        raise ValueError(msg)

    with override(member.language):
        subject, body = generator(instance, run)
        my_send_mail(subject, body, member, instance)


def _registration_email(email_function: callable) -> callable:
    """Wrap a registration organizer email generator to build its context."""

    def generate(instance: Any, _run: Run) -> tuple[str, str]:
        return email_function(instance, {"event": instance.run, "user": instance.member})

    return generate


def _payment_email(email_function: callable) -> callable:
    """Wrap a payment email generator appending the paying member to the subject."""

    def generate(instance: Any, run: Run) -> tuple[str, str]:
        subject, body = email_function(instance, run)
        subject += _(" for %(user)s") % {"user": instance.registration.member}
        return subject, body

    return generate


def _pay_money(instance: Any, run: Run) -> tuple[str, str]:
    """Build payment money email for organizers."""
    return get_pay_money_email(get_run_basic_cache(run.id)["currency_symbol"], instance, run)


def _pay_credit(instance: Any, run: Run) -> tuple[str, str]:
    """Build payment credit email for organizers."""
    _tokens_name, credits_name = get_token_credit_name(get_run_association_id(run.id))
    return get_pay_credit_email(credits_name, instance, run)


def _pay_token(instance: Any, run: Run) -> tuple[str, str]:
    """Build payment token email for organizers."""
    tokens_name, _credits_name = get_token_credit_name(get_run_association_id(run.id))
    return get_pay_token_email(instance, run, tokens_name)


def _get_run_notification_generator(notification_type: str) -> callable | None:
    """Get email generator (instance, run) -> (subject, body) for run-level notifications."""
    generators = {
        NotificationType.REGISTRATION_NEW: _registration_email(get_registration_new_organizer_email),
        NotificationType.REGISTRATION_UPDATE: _registration_email(get_registration_update_organizer_email),
        NotificationType.REGISTRATION_CANCEL: _registration_email(get_registration_cancel_organizer_email),
        NotificationType.REGISTRATION_REQUEST_NEW: _registration_email(get_registration_request_new_organizer_email),
        NotificationType.PAYMENT_MONEY: _payment_email(_pay_money),
        NotificationType.PAYMENT_CREDIT: _payment_email(_pay_credit),
        NotificationType.PAYMENT_TOKEN: _payment_email(_pay_token),
        NotificationType.INVOICE_APPROVAL: lambda instance, _run: get_invoice_email(instance),
        NotificationType.CHARACTER_OPTION_FULL: get_character_full_options_organizer_email,
    }
    return generators.get(notification_type)


def _get_association_notification_generator(notification_type: str) -> callable:
    """Get notification generator for association-level notifications."""
    generators = {
        NotificationType.HELP_QUESTION: get_help_email,
        NotificationType.PASSWORD_REMINDER: get_password_reminder_email,
        NotificationType.REFUND_REQUEST: get_notify_refund_email,
        NotificationType.INVOICE_APPROVAL_EXE: get_invoice_email,
    }

    notification_generator = generators.get(notification_type)
    if not notification_generator:
        msg = f"Unknown notification type: {notification_type}"
        raise ValueError(msg)

    return notification_generator


def my_send_digest_email_exe(
    member: Member | None,
    association: Association,
    instance: Any,
    notification_type: Any,
) -> None:
    """Send notification email to a single recipient with digest mode support.

    Based on personal digest preference (or association digest preference if member is None):
    - If digest mode is enabled: queues notification for daily digest
    - If digest mode is disabled: sends immediate email

    Args:
        member: Member instance to notify (association executive), or None for association main_mail
        association: Association instance for which to send the notification
        instance: Object of the notification (HelpQuestion, PaymentInvoice, etc.)
        notification_type: Type of notification for the queue (from NotificationType enum)

    Returns:
        None
    """
    # Get the notification generator for this type
    notification_generator = _get_association_notification_generator(notification_type)

    # Determine if we should queue the notification
    if member:
        # Check individual executive's digest preference
        should_queue = get_member_config(member.pk, "mail_orga_digest")
    else:
        # Check association-level digest preference for main_mail
        should_queue = get_association_config(association.pk, "mail_exe_digest")

    if should_queue:
        object_id = getattr(instance, "id", None) or 0
        # Queue notification for daily digest summary
        queue_executive_notification(
            association=association, member=member, notification_type=notification_type, object_id=object_id
        )
    # Send immediate email
    elif member:
        # Send to individual executive
        with override(member.language):
            subject, body = notification_generator(instance)
            my_send_mail(subject, body, member, instance)
    else:
        # Send to main_mail
        with override(get_exec_language(association)):
            subject, body = notification_generator(instance)
            my_send_mail(subject, body, association.main_mail, instance)


def send_daily_organizer_summaries() -> None:
    """Send daily summary emails to organizers and executives with queued notifications.

    For each member with unsent notifications, collects all their notifications,
    groups them by event (for event organizers) or association (for executives),
    generates summary emails, and marks notifications as sent.

    Handles both event-level notifications (sent to event organizers) and
    association-level notifications (sent to association executives or main_mail).
    """
    # Get all unsent notifications
    notifications = NotificationQueue.objects.filter(sent=False).select_related("run__event", "association")

    member_notifications = {}
    association_notifications = {}
    for notification in notifications:
        if notification.member_id:
            if notification.member_id not in member_notifications:
                member_notifications[notification.member_id] = []
            member_notifications[notification.member_id].append(notification)
        else:
            if notification.association_id not in association_notifications:
                association_notifications[notification.association_id] = []
            association_notifications[notification.association_id].append(notification)

    for member_id, notifications in member_notifications.items():
        _daily_member_summaries(member_id, notifications)

    # Handle association notifications (member is None, sent to association.main_mail)
    for association_id, notifications in association_notifications.items():
        association = Association.objects.get(pk=association_id)

        logger.info(
            "Sending daily summary to %s main_mail with %d notifications",
            association.name,
            len(notifications),
        )

        # Activate association's executive language
        with override(get_exec_language(association)):
            # Generate summary email content for this association
            email_content = generate_association_summary_email(association, notifications)

            # Build email subject
            email_subject = f"[{association.name}] " + _("Daily Summary")

            # Send the email to main_mail
            my_send_mail(
                email_subject,
                email_content,
                association.main_mail,
                association,
            )

        # Mark all notifications for this association's main_mail as sent
        _mark_notifications_sent(notifications)
        logger.info("Daily summary sent to %s main_mail", association.name)


def _mark_notifications_sent(notifications: list) -> None:
    """Mark as sent the notifications in the list."""
    NotificationQueue.objects.filter(id__in=[n.id for n in notifications]).update(sent=True, sent_at=timezone.now())


def _daily_member_summaries(member_id: int, all_notifications: list) -> None:
    """Send a summary of all unsent notifications for a member."""
    member = Member.objects.get(pk=member_id)

    # Separate run-level and association-level notifications
    runs_notifications = {}
    associations_notifications = {}
    for notification in all_notifications:
        if notification.run:
            # Run-level notification
            run = notification.run
            if run not in runs_notifications:
                runs_notifications[run] = []
            runs_notifications[run].append(notification)

        elif notification.association:
            # Association-level notification
            association = notification.association
            if association not in associations_notifications:
                associations_notifications[association] = []
            associations_notifications[association].append(notification)

    logger.info(
        "Sending daily summary to %s for %d runs and %d associations with %d total notifications",
        str(member),
        len(runs_notifications),
        len(associations_notifications),
        len(all_notifications),
    )

    # Send a summary email for each run this member has notifications for
    for run, notifications in runs_notifications.items():
        # Activate member's preferred language
        with override(member.language):
            # Generate summary email content for this run
            email_content = generate_summary_email(run, notifications)

            # Build email subject
            email_subject = hdr_run(run.id) + _("Daily Summary") + f" - {run}"

            # Send the email
            my_send_mail(
                email_subject,
                email_content,
                member,
                run.event,
            )

    # Send a summary email for each association this member has notifications for
    for association, notifications in associations_notifications.items():
        # Activate member's preferred language
        with override(member.language):
            # Generate summary email content for this association
            email_content = generate_association_summary_email(association, notifications)

            # Build email subject
            email_subject = f"[{association.name}] " + _("Daily Summary")

            # Send the email
            my_send_mail(
                email_subject,
                email_content,
                member,
                association,
            )

    # Mark all notifications for this member as sent
    _mark_notifications_sent(all_notifications)
    logger.info("Daily summary sent to %s", str(member))


def generate_summary_email(run: Run, notifications: list) -> str:
    """Generate HTML email content for daily organizer summary.

    Args:
        run: Run instance
        notifications: List of notifications to include

    Returns:
        str: HTML formatted email body
    """
    # Group notifications by type
    grouped_notifications = _digest_organize_notifications(notifications)

    email_body = ""
    run_cache = get_run_basic_cache(run.id)
    currency_symbol = run_cache["currency_symbol"]
    association_id = run_cache["association_id"]

    # Map group keys to their handler functions (in display order)
    notification_handlers = [
        ("new_registrations", _digest_new_registrations),
        ("updated_registrations", _digest_updated_registrations),
        ("cancelled_registrations", _digest_cancelled_registrations),
        ("request_registrations", _digest_request_registrations),
        ("all_payments", partial(_digest_payments, association_id=association_id)),
        ("invoice_approvals", partial(_digest_invoices, association_id=association_id)),
        ("character_options_full", _digest_character_options_full),
    ]

    # Process each notification group using its handler
    for group_key, handler_func in notification_handlers:
        if group_key in grouped_notifications:
            email_body = handler_func(run, email_body, grouped_notifications[group_key], currency_symbol)

    # Footer
    email_body += "<br/><hr/>"
    event_dashboard_url = get_url(reverse("manage", kwargs={"event_slug": run.get_slug()}), run.event)
    email_body += "<p>" + _("Go to event dashboard") + f': <a href="{event_dashboard_url}">{run}</a></p>'

    return email_body


def _digest_organize_notifications(notifications: list) -> dict:
    """Organize notifications to be sent."""
    # Map notification types to their respective dictionary keys
    type_to_key = {
        NotificationType.REGISTRATION_NEW: "new_registrations",
        NotificationType.REGISTRATION_UPDATE: "updated_registrations",
        NotificationType.REGISTRATION_CANCEL: "cancelled_registrations",
        NotificationType.REGISTRATION_REQUEST_NEW: "request_registrations",
        NotificationType.PAYMENT_MONEY: "all_payments",
        NotificationType.PAYMENT_CREDIT: "all_payments",
        NotificationType.PAYMENT_TOKEN: "all_payments",
        NotificationType.INVOICE_APPROVAL: "invoice_approvals",
        NotificationType.CHARACTER_OPTION_FULL: "character_options_full",
    }

    # Group notifications by type using the mapping
    process = {}
    for notification in notifications:
        key = type_to_key.get(notification.notification_type)
        if not key:
            continue
        if key not in process:
            process[key] = []
        process[key].append(notification)

    return process


def _digest_character_options_full(
    run: Run,
    email_body: str,
    character_options_full: list,
    currency_symbol: str,  # noqa: ARG001
) -> str:
    """Generate email content for digest characters not assigned since their options have no spots left."""
    character_ids = {notification.object_id for notification in character_options_full}
    characters = list(Character.objects.filter(pk__in=character_ids).select_related("player"))
    full_options = get_characters_full_options(run.id, character_ids)
    email_body += "<h4>" + _("Characters not assigned for options without spots") + f": {len(characters)}" + "</h4>"
    email_body += "<ul>"
    for character in characters:
        character_text = get_character_full_options_organizer_text(character, run, full_options.get(character.id, []))
        email_body += "<li>" + character_text + "</li>"
    email_body += "</ul>"

    return email_body


def _digest_invoices(
    run: Run, email_body: str, invoice_approvals: list, currency_symbol: str, association_id: int
) -> str:
    """Generate email content for digest invoice to approve."""
    email_body += "<h4>" + _("Payments Awaiting Approval") + f": {len(invoice_approvals)}" + "</h4>"
    email_body += "<ul>"
    invoice_ids = [notification.object_id for notification in invoice_approvals]
    for invoice in PaymentInvoice.objects.filter(pk__in=invoice_ids, association_id=association_id):
        email_body += f"<li><b>{invoice.member}</b> - {invoice.causal} - {invoice.mc_gross:.2f} {currency_symbol}"
        approve_url = get_url(
            reverse("orga_invoices_confirm", kwargs={"event_slug": run.get_slug(), "invoice_uuid": invoice.uuid}),
            run.event,
        )
        email_body += f' - <a href="{approve_url}">' + _("Approve") + "</a></li>"
    email_body += "</ul>"

    return email_body


def _digest_payments(_run: Run, email_body: str, all_payments: list, currency_symbol: str, association_id: int) -> str:
    """Generate email content for digest payments received."""
    email_body += "<h4>" + _("Payments Received") + f": {len(all_payments)}" + "</h4>"
    email_body += "<ul>"

    payment_ids = [notification.object_id for notification in all_payments]
    for payment in AccountingItemPayment.objects.filter(pk__in=payment_ids, association_id=association_id):
        # Calculate net value (without transaction fees)
        net_value = payment.value
        if payment.inv and payment.inv.mc_fee:
            net_value = payment.value - payment.inv.mc_fee

        email_body += (
            f"<li><b>{payment.member}</b> - {net_value:.2f} {currency_symbol} - {payment.get_pay_display()}</li>"
        )
    email_body += "</ul>"

    return email_body


def _digest_cancelled_registrations(
    run: Run,
    email_body: str,
    cancelled_registrations: list,
    currency_symbol: str,  # noqa: ARG001
) -> str:
    """Generate email content for digest cancelled registrations."""
    email_body += "<h4>" + _("Cancelled Registrations") + f": {len(cancelled_registrations)}" + "</h4>"
    email_body += "<ul>"
    registration_ids = [notification.object_id for notification in cancelled_registrations]
    for registration in Registration.objects.filter(pk__in=registration_ids, run=run, pending=False):
        ticket_name = registration.ticket.name if registration.ticket else _("No ticket")
        email_body += f"<li><b>{registration.member}</b> - {ticket_name}</li>"
    email_body += "</ul>"

    return email_body


def _digest_updated_registrations(run: Run, email_body: str, updated_registrations: list, currency_symbol: str) -> str:
    """Generate email content for digest updated registrations."""
    email_body += "<h4>" + _("Updated Registrations") + f": {len(updated_registrations)}" + "</h4>"
    email_body += "<ul>"
    registration_ids = [notification.object_id for notification in updated_registrations]
    for registration in Registration.objects.filter(pk__in=registration_ids, run=run, pending=False):
        ticket_name = registration.ticket.name if registration.ticket else _("No ticket")
        email_body += (
            f"<li><b>{registration.member}</b> - {ticket_name} - {registration.tot_iscr:.2f} {currency_symbol}"
        )
        edit_url = get_url(
            reverse(
                "orga_registrations_edit",
                kwargs={"event_slug": run.get_slug(), "registration_uuid": registration.uuid},
            ),
            run.event,
        )
        email_body += f' - <a href="{edit_url}">' + _("View") + "</a></li>"
    email_body += "</ul>"

    return email_body


def _digest_new_registrations(run: Run, email_body: str, new_registrations: list, currency_symbol: str) -> str:
    """Generate email content for digest updated registrations."""
    email_body += "<h4>" + _("New Registrations") + f": {len(new_registrations)}" + "</h4>"
    email_body += "<ul>"
    registration_ids = [notification.object_id for notification in new_registrations]
    for registration in Registration.objects.filter(pk__in=registration_ids, run=run, pending=False):
        ticket_name = registration.ticket.name if registration.ticket else _("No ticket")
        email_body += (
            f"<li><b>{registration.member}</b> - {ticket_name} - {registration.tot_iscr:.2f} {currency_symbol}"
        )
        edit_url = get_url(
            reverse(
                "orga_registrations_edit",
                kwargs={"event_slug": run.get_slug(), "registration_uuid": registration.uuid},
            ),
            run.event,
        )
        email_body += f' - <a href="{edit_url}">' + _("View") + "</a></li>"

    email_body += "</ul>"
    return email_body


def _digest_request_registrations(
    run: Run,
    email_body: str,
    request_registrations: list,
    currency_symbol: str,  # noqa: ARG001
) -> str:
    """Generate email content for digest new signup requests."""
    email_body += "<h4>" + _("Signup Requests") + f": {len(request_registrations)}" + "</h4>"
    email_body += "<ul>"
    registration_ids = [notification.object_id for notification in request_registrations]
    for registration in Registration.objects.filter(pk__in=registration_ids, run=run, pending=True):
        email_body += f"<li><b>{registration.member}</b>"
        requests_url = get_url(
            reverse("orga_registration_requests", kwargs={"event_slug": run.get_slug()}),
            run.event,
        )
        email_body += f' - <a href="{requests_url}">' + _("View") + "</a></li>"

    email_body += "</ul>"
    return email_body


def generate_association_summary_email(association: Association, notifications: list) -> str:
    """Generate HTML email content for daily association executive summary.

    Args:
        association: Association instance
        notifications: List of notifications to include

    Returns:
        str: HTML formatted email body
    """
    email_body = ""

    # Map notification types to their handler functions
    notification_handlers = {
        NotificationType.HELP_QUESTION: digest_help_questions,
        NotificationType.INVOICE_APPROVAL_EXE: digest_invoice_approvals,
        NotificationType.REFUND_REQUEST: digest_refund_request,
        NotificationType.PASSWORD_REMINDER: digest_password_reminders,
    }

    # Group notifications by type
    grouped_notifications = {}
    for notification in notifications:
        notification_type = notification.notification_type
        if notification_type in notification_handlers:
            if notification_type not in grouped_notifications:
                grouped_notifications[notification_type] = []
            grouped_notifications[notification_type].append(notification)

    # Process each notification type using its handler
    for notification_type, handler_func in notification_handlers.items():
        if notification_type in grouped_notifications:
            email_body += handler_func(association, grouped_notifications[notification_type])

    # Footer
    email_body += "<br/><hr/>"
    assoc_url = get_url(reverse("manage"), association)
    email_body += "<p>" + _("Go to organization dashboard") + f': <a href="{assoc_url}">{association.name}</a></p>'

    return email_body


def digest_password_reminders(association: Association, password_reminders: list[NotificationQueue]) -> str:
    """Handles password reminders digest summary emails."""
    content = "<h4>" + _("Password Reset Requests") + f": ({len(password_reminders)})" + "</h4>"
    content += "<ul>"
    membership_ids = [notification.object_id for notification in password_reminders]
    for membership in Membership.objects.filter(pk__in=membership_ids, association=association):
        content += (
            "<li>"
            + _("Password reset request url for")
            + f"""
             {membership.member}: <a href='{get_password_reset_url(membership)}'>link</a>
            </li>
            """
        )
    content += "</ul>"
    return content


def digest_refund_request(association: Association, refund_requests: list[NotificationQueue]) -> str:
    """Handles refund request digest summary emails."""
    content = "<h4>" + _("Refund Requests") + f": ({len(refund_requests)})" + "</h4>"
    content += "<ul>"
    request_ids = [notification.object_id for notification in refund_requests]
    for refund in RefundRequest.objects.filter(pk__in=request_ids, association=association):
        content += f"<li><b>{refund.member}</b> - {refund.details} - {refund.value:.2f}"
        content += " - " + _("Refund requested")
        view_url = get_url(reverse("exe_refunds"), association)
        content += f' - <a href="{view_url}">' + _("View") + "</a></li>"
    content += "</ul>"
    return content


def digest_invoice_approvals(association: Association, invoice_approvals: list[NotificationQueue]) -> str:
    """Handles invoice approvals digest summary emails."""
    content = "<h4>" + _("Payments Awaiting Approval") + f": ({len(invoice_approvals)})" + "</h4>"
    content += "<ul>"
    invoice_ids = [notification.object_id for notification in invoice_approvals]
    for invoice in PaymentInvoice.objects.filter(pk__in=invoice_ids, association=association):
        content += f"<li><b>{invoice.member}</b> - {invoice.causal} - {invoice.mc_gross:.2f}"
        content += " - " + _("Awaiting approval")
        approve_url = get_url(reverse("exe_invoices_confirm", kwargs={"invoice_uuid": invoice.uuid}), association)
        content += f' - <a href="{approve_url}">' + _("Approve") + "</a></li>"
    content += "</ul>"
    return content


def digest_help_questions(association: Association, help_questions: list[NotificationQueue]) -> str:
    """Handles help questions digest summary emails."""
    content = "<h4>" + _("Help Questions") + f": ({len(help_questions)})" + "</h4>"
    content += "<ul>"
    question_ids = [notification.object_id for notification in help_questions]
    for question in HelpQuestion.objects.filter(pk__in=question_ids, association=association):
        content += f"<li><b>{question.member}</b>: {question.text[:100]}..."
        help_url = get_url(reverse("exe_questions"), association)
        content += f' - <a href="{help_url}">' + _("View") + "</a></li>"
    content += "</ul>"
    return content
