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
import time
from functools import partial
from typing import TYPE_CHECKING, Any

from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError, transaction
from django.utils.html import escape
from django.utils.translation import gettext_lazy as _, override

from larpmanager.accounting.base import is_registration_provisional
from larpmanager.cache.association_text import get_association_text
from larpmanager.cache.basic import get_run_association_id, get_run_basic_cache, get_run_event_id
from larpmanager.cache.config import (
    get_association_config,
    get_element_configs,
    get_event_config,
    reset_element_configs,
)
from larpmanager.cache.event_text import get_event_text
from larpmanager.cache.feature import get_event_features
from larpmanager.mail.digest import my_send_digest_email
from larpmanager.mail.templates import registration_options
from larpmanager.models.access import get_event_organizers
from larpmanager.models.association import AssociationTextType
from larpmanager.models.event import DevelopStatus, EventTextType
from larpmanager.models.member import NotificationType
from larpmanager.models.registration import Registration, RegistrationCharacterRel
from larpmanager.models.writing import Character, CharacterConfig
from larpmanager.utils.core.headers import get_association_url, hdr, hdr_run
from larpmanager.utils.larpmanager.tasks import background_auto, my_send_mail
from larpmanager.utils.registrations.characters import get_character_full_options_message
from larpmanager.utils.registrations.context import get_checkin_qr_path
from larpmanager.utils.registrations.shared_requests import get_request_run_names

if TYPE_CHECKING:
    from django.http import HttpRequest

    from larpmanager.models.event import Run
    from larpmanager.models.form import WritingOption
    from larpmanager.models.member import Member

logger = logging.getLogger(__name__)


@background_auto(queue="acc", skip_duplicates=True)
def update_registration_status_bkg(registration_id: Any) -> None:
    """Background task to update registration status with delay."""
    time.sleep(1)
    registration = Registration.objects.get(pk=registration_id)
    update_registration_status(registration)


def _get_checkin_qr_attachment(instance: Registration, event_id: int) -> tuple[str | None, str | None]:
    """Return the check-in QR attachment path/name for a registration, or (None, None) if the feature is off."""
    if "checkin" not in get_event_features(event_id):
        return None, None
    return get_checkin_qr_path(instance), str(_("Check-in QR code.png"))


REGISTRATION_MAIL_NEW = "new"
REGISTRATION_MAIL_UPDATE = "update"
REGISTRATION_MAIL_CANCEL = "cancel"
# Only brings the EasyVerein invoice: of a registration still to confirm, or issued after its own mail
REGISTRATION_MAIL_INVOICE = "invoice"


def _defer_to_invoice(instance: Registration, kind: str) -> bool:
    """Return whether the mail to the participant waits for the EasyVerein invoice, to be sent with it."""
    # Imported here: the EasyVerein services import the mail utilities
    from larpmanager.utils.services.easyverein.mail import defer_registration_mail  # noqa: PLC0415

    return defer_registration_mail(instance, kind)


def _has_issued_invoice(instance: Registration) -> bool:
    """Return whether the participant got an EasyVerein invoice, that must not be paid once cancelled."""
    # Imported here: the EasyVerein services import the mail utilities
    from larpmanager.utils.services.easyverein.invoice import has_issued_invoice  # noqa: PLC0415

    return has_issued_invoice(instance)


def _get_void_invoice_text(instance: Registration) -> str:
    """Return the text telling not to pay the invoice of a cancelled registration, empty if none is left unpaid."""
    if instance.tot_payed > 0 or not _has_issued_invoice(instance):
        return ""
    return "<br /><br />" + _("The invoice you received is no longer valid: please do not pay it.")


def send_registration_status_mail(instance: Registration, kind: str, extra_attachments: list | None = None) -> None:
    """Send the participant the mail of a new, updated or cancelled registration, with further attachments."""
    if kind == REGISTRATION_MAIL_CANCEL:
        _send_registration_cancellation_mail(instance, extra_attachments)
        return
    if kind == REGISTRATION_MAIL_INVOICE:
        _send_registration_invoice_mail(instance, extra_attachments)
        return

    email_context = {"event": instance.run, "user": instance.member}
    context: dict = {}
    with override(instance.member.language):
        # Determine email subject and body based on modification type
        if kind == REGISTRATION_MAIL_NEW:
            email_subject = hdr_run(instance.run_id) + _("Registration for %(event)s") % email_context
            email_body = _("Hello! Your registration for <b>%(event)s</b> has been confirmed.") % email_context
        else:
            email_subject = hdr_run(instance.run_id) + _("Registration updated for %(event)s") % email_context
            email_body = _("Hello! Your registration for <b>%(event)s</b> has been updated.") % email_context

        # Append registration details to email body
        email_body += registration_options(instance)

        # Add link to cancel registration
        cancel_path = f"{instance.run.get_slug()}/unregister/"
        cancel_label = _("cancel your registration")
        cancel_url = get_association_url(cancel_path, get_run_association_id(instance.run_id, context=context))
        email_body += "<br /><br />" + _("If you no longer wish to attend, you can")
        email_body += f" <a href='{cancel_url}'>{cancel_label}</a>."

        # Add custom messages from event and association configurations
        run_cache = get_run_basic_cache(instance.run_id, context=context)
        for custom_message in [
            get_event_text(run_cache["event_id"], EventTextType.SIGNUP, instance.member.language),
            get_association_text(
                run_cache["association_id"],
                AssociationTextType.SIGNUP,
                instance.member.language,
            ),
        ]:
            if custom_message:
                email_body += "<br />" + custom_message

        # Prepare the check-in QR code if the feature is enabled
        attachment_path, attachment_name = _get_checkin_qr_attachment(instance, run_cache["event_id"])
        # Send email to the user
        my_send_mail(
            email_subject,
            email_body,
            instance.member,
            instance.run,
            attachment_path=attachment_path,
            attachment_name=attachment_name,
            extra_attachments=extra_attachments,
        )


def _send_registration_invoice_mail(instance: Registration, extra_attachments: list | None = None) -> None:
    """Send the participant the invoice of the registration."""
    payment_url = get_association_url("accounting/pay", get_run_association_id(instance.run_id))
    email_context = {"event": instance.run, "url": f"{payment_url}/{instance.run.get_slug()}"}
    with override(instance.member.language):
        email_subject = hdr_run(instance.run_id) + _("Invoice for %(event)s") % email_context
        email_body = (
            _("Hello! You will find attached the invoice of your registration for <b>%(event)s</b>.") % email_context
        )
        email_body += " " + _("You can find the payment details <a href='%(url)s'>on this page</a>.") % email_context
        my_send_mail(email_subject, email_body, instance.member, instance.run, extra_attachments=extra_attachments)


def _send_registration_cancellation_mail(instance: Registration, extra_attachments: list | None = None) -> None:
    """Send the participant the confirmation of the cancellation of the registration."""
    email_context = {"event": instance.run, "user": instance.member}
    with override(instance.member.language):
        email_subject = hdr_run(instance.run_id) + _("Registration cancelled for %(event)s") % email_context
        email_body = _("Your registration for this event has been successfully cancelled. We are sorry to see you go!")
        email_body += _get_void_invoice_text(instance)
        my_send_mail(email_subject, email_body, instance.member, instance.run, extra_attachments=extra_attachments)


def update_registration_status(instance: Any) -> None:
    """Send email notifications for registration status changes.

    Handles automated emails for registration confirmations and updates,
    sending notifications to both the registering member and event organizers
    based on association configuration settings.

    Args:
        instance: Registration instance with member, run, and modification status.
                 Expected to have attributes: modified, member, run.

    Returns:
        None

    Note:
        - Skips notifications for non-gifted registrations (modified == 0)
        - Provisional registrations only get their EasyVerein invoice, if any
        - Sends different messages based on modification type (1=new, other=update)
        - Organizer notifications depend on association configuration settings
        - With EasyVerein invoices, the mail to the participant waits for the invoice, attached to it

    """
    # Skip registration not gifted - no notifications needed
    if instance.modified == 0:
        return

    # Skip provisional registrations - wait for confirmation, sending only the EasyVerein invoice to pay
    if is_registration_provisional(instance):
        _defer_to_invoice(instance, REGISTRATION_MAIL_INVOICE)
        return

    context: dict = {}
    run_cache = get_run_basic_cache(instance.run_id, context=context)

    # Send notification to the registering user, unless it waits for the EasyVerein invoice
    kind = REGISTRATION_MAIL_NEW if instance.modified == 1 else REGISTRATION_MAIL_UPDATE
    if not _defer_to_invoice(instance, kind):
        send_registration_status_mail(instance, kind)

    # Send notifications to event organizers based on configuration
    association_id = run_cache["association_id"]

    # Handle new registration notifications to organizers
    if instance.modified == 1 and get_association_config(association_id, "mail_signup_new"):
        for organizer in get_event_organizers(instance.run_id):
            my_send_digest_email(
                member=organizer,
                run=instance.run,
                instance=instance,
                notification_type=NotificationType.REGISTRATION_NEW,
            )

    # Handle registration update notifications to organizers
    elif get_association_config(association_id, "mail_signup_update"):
        for organizer in get_event_organizers(instance.run_id):
            my_send_digest_email(
                member=organizer,
                run=instance.run,
                instance=instance,
                notification_type=NotificationType.REGISTRATION_UPDATE,
            )


def notify_character_full_options(
    registration: Registration,
    character: Character,
    full_options: list[WritingOption],
    request: HttpRequest | None = None,
) -> None:
    """Notify that a character was not assigned since its limited options have no spots left.

    The player sees an error on screen when a request is available, otherwise receives an
    email; the organizers are notified (through their digest, if enabled). Player and
    organizers are notified only once for the same character, run and full options, after
    the transaction commits; the on-screen error is shown only once per request.
    """
    notified_options = ",".join(str(option.id) for option in sorted(full_options, key=lambda option: option.id))

    if request:
        shown = getattr(request, "_full_options_shown", set())
        shown_key = (character.id, notified_options)
        if shown_key not in shown:
            messages.error(request, get_character_full_options_message(character, full_options))
            shown.add(shown_key)
            request._full_options_shown = shown  # noqa: SLF001

    if not request and _mark_full_options_notified(
        character, _full_options_emailed_key(registration.run_id), notified_options
    ):
        transaction.on_commit(partial(_email_player_full_options, registration, character, full_options))

    if not _mark_full_options_notified(character, _full_options_notified_key(registration.run_id), notified_options):
        return

    transaction.on_commit(partial(_notify_organizers_full_options, registration, character))


def _email_player_full_options(
    registration: Registration, character: Character, full_options: list[WritingOption]
) -> None:
    """Email the player that the character was not assigned since its options have no spots left."""
    with override(registration.member.language):
        email_subject = hdr_run(registration.run_id) + _("Character not assigned for %(event)s") % {
            "event": registration.run,
        }
        email_body = "<p>" + escape(get_character_full_options_message(character, full_options)) + "</p>"
        email_body += "<p>" + _("Please choose different options for the character, or contact the organizers.")
        email_body += "</p>"
        my_send_mail(email_subject, email_body, registration.member, registration.run)


def _notify_organizers_full_options(registration: Registration, character: Character) -> None:
    """Notify the organizers of the run about a character blocked by options without spots."""
    for organizer in get_event_organizers(registration.run_id):
        my_send_digest_email(
            member=organizer,
            run=registration.run,
            instance=character,
            notification_type=NotificationType.CHARACTER_OPTION_FULL,
        )


def _mark_full_options_notified(character: Character, config_name: str, notified_options: str) -> bool:
    """Store the full options notified in the character config, returning False if already stored.

    The config row is locked, so concurrent requests store (and notify) the same options only once.
    """
    try:
        with transaction.atomic():
            config = CharacterConfig.objects.select_for_update().filter(character=character, name=config_name).first()
            if config and config.value == notified_options:
                return False
            if config:
                config.value = notified_options
                config.save()
            else:
                CharacterConfig.objects.create(character=character, name=config_name, value=notified_options)
    except IntegrityError:
        # A concurrent request stored the config first
        return False

    # Reset the cache again on commit, in case it was filled with the previous configs meanwhile
    transaction.on_commit(partial(reset_element_configs, character.id, "character"))
    return True


def _full_options_notified_key(run_id: int) -> str:
    """Return the name of the character config storing the full options notified to organizers for the run."""
    return f"full_options_notified_{run_id}"


def _full_options_emailed_key(run_id: int) -> str:
    """Return the name of the character config storing the full options emailed to the player for the run."""
    return f"full_options_emailed_{run_id}"


def clear_character_full_options_notified(character_id: int, run_id: int) -> None:
    """Forget the full options notified for the character in the run, so a new block is notified again."""
    config_names = [_full_options_notified_key(run_id), _full_options_emailed_key(run_id)]
    # Check the cached configs first, to avoid a query on every assignment save
    character_configs = get_element_configs(character_id, "character")
    if not any(config_name in character_configs for config_name in config_names):
        return

    deleted_count, _deleted_by_model = CharacterConfig.objects.filter(
        character_id=character_id,
        name__in=config_names,
        deleted=None,
    ).delete()
    if deleted_count:
        reset_element_configs(character_id, "character")
        # Reset again on commit, in case it was filled with the previous configs meanwhile
        transaction.on_commit(partial(reset_element_configs, character_id, "character"))


def send_character_assignment_email(instance: RegistrationCharacterRel) -> None:
    """Send character assignment email when registration-character relation is created.

    This function sends an email notification to a member when they are assigned
    a character for a LARP event. The email includes character details and a link
    to access the character information.

    Args:
        instance: RegistrationCharacterRel instance representing the assignment

    Returns:
        None

    """
    # Set the language context for email localization
    with override(instance.registration.member.language):
        # Early return if no character is assigned
        if not instance.character:
            return

        run_cache = get_run_basic_cache(instance.registration.run_id)

        # Check if character assignment emails are disabled for this event
        if get_event_config(run_cache["event_id"], "mail_character"):
            return

        # Prepare context data for email template
        email_context = {
            "event": instance.registration.run,
            "character": instance.character.name,
        }

        # Construct email subject with event header and localized text
        email_subject = hdr_run(instance.registration.run_id) + _("Character assigned for %(event)s") % email_context

        # Build the main email body with character assignment information
        email_body = (
            _("You have been assigned the character <b>%(character)s</b> for <b>%(event)s</b>.") % email_context
        )

        # Generate URL for character access page
        character_url = get_association_url(
            f"{instance.registration.run.get_slug()}/character/your",
            run_cache["association_id"],
        )

        # Add character access link to email body
        email_body += "<br/><br />" + _("Access your character profile <a href='%(url)s'>here</a>.") % {
            "url": character_url
        }

        # Append custom assignment message if configured for the event
        custom_assignment_message = get_event_text(run_cache["event_id"], EventTextType.ASSIGNMENT)
        if custom_assignment_message:
            email_body += "<br />" + custom_assignment_message

        # Send the email to the registered member
        my_send_mail(email_subject, email_body, instance.registration.member, instance.registration.run)


def update_registration_cancellation(instance: Registration) -> None:
    """Send cancellation notification emails to user and organizers.

    Sends email notifications when a registration is cancelled:
    - Confirmation email to the user who cancelled
    - Optional notification emails to event organizers (if enabled in config)

    Args:
        instance: Registration instance that was cancelled. Must have attributes:
            - run: Event run the registration was for
            - member: User who had the registration

    Returns:
        None

    Note:
        If the registration is provisional, only a user who got its EasyVerein invoice is notified.
        Organizer notifications are only sent if 'mail_signup_del' config is enabled for the association.

    """
    # Skip processing for provisional registrations, unless there is an invoice the user may still pay
    if is_registration_provisional(instance):
        if _has_issued_invoice(instance) and not _defer_to_invoice(instance, REGISTRATION_MAIL_CANCEL):
            _send_registration_cancellation_mail(instance)
        return

    # Send confirmation email to the user who cancelled, unless it waits for the EasyVerein cancellation invoice
    if not _defer_to_invoice(instance, REGISTRATION_MAIL_CANCEL):
        _send_registration_cancellation_mail(instance)

    # Send notification emails to organizers if feature is enabled
    if get_association_config(get_run_association_id(instance.run_id), "mail_signup_del"):
        # Store member and ticket info in details since registration might be deleted
        for organizer in get_event_organizers(instance.run_id):
            my_send_digest_email(
                member=organizer,
                run=instance.run,
                instance=instance,
                notification_type=NotificationType.REGISTRATION_CANCEL,
            )


def send_registration_cancellation_email(instance: Registration) -> None:
    """Handle pre-save events for registration instances.

    Sends a cancellation email when a registration is cancelled for the first time.
    Skips processing if the event run is already completed.

    Args:
        instance: Registration instance being saved

    Returns:
        None

    """
    # Skip if run is completed/done
    if instance.run and instance.run.development == DevelopStatus.DONE:
        return

    # Retrieve previous state of the registration if it exists
    previous_registration = None
    if instance.pk:
        try:
            previous_registration = Registration.objects.get(pk=instance.pk)
        except ObjectDoesNotExist as e:
            logger.debug("Registration pk=%s not found in pre-save: %s", instance.pk, e)

    # Send cancellation email only when registration is newly cancelled
    if previous_registration and instance.cancellation_date and not previous_registration.cancellation_date:
        # Send email when canceled
        update_registration_cancellation(instance)


def send_registration_deletion_email(instance: Registration) -> None:
    """Handle registration deletion notifications.

    Sends email notifications to both the user and event organizers when a
    registration is cancelled. Skips registrations that already have a cancellation date;
    for provisional ones, only a user who got the EasyVerein invoice is notified.

    Args:
        instance: Registration instance being deleted. Must have member, run,
                 and cancellation_date attributes.

    Returns:
        None

    """
    # Skip if registration already has a cancellation date
    if instance.cancellation_date:
        return

    # Skip notifications for provisional registrations, unless there is an invoice the user may still pay
    provisional = is_registration_provisional(instance)
    if provisional and not _has_issued_invoice(instance):
        return

    # Prepare context for email templates
    context = {"event": instance.run, "user": instance.member}

    # Send cancellation notification to the registered user
    with override(instance.member.language):
        email_subject = hdr_run(instance.run_id) + _("Registration cancelled for %(event)s") % context
        email_body = _("Your registration for this event has been successfully cancelled.")
        email_body += _get_void_invoice_text(instance)
        my_send_mail(email_subject, email_body, instance.member, instance.run)

    # Check if organization wants to receive deletion notifications
    if not provisional and get_association_config(get_run_association_id(instance.run_id), "mail_signup_del"):
        # Store member and ticket info in details since registration is being deleted
        for organizer in get_event_organizers(instance.run_id):
            my_send_digest_email(
                member=organizer,
                run=instance.run,
                instance=instance,
                notification_type=NotificationType.REGISTRATION_CANCEL,
            )


def _get_request_events(instance: Registration, context: dict) -> str:
    """Return the names of the runs a signup request is for: its own, and the ones it can be approved into."""
    return get_request_run_names(instance.run, context=context) or str(instance.run)


def _append_event_text(
    email_body: str,
    run_id: int,
    text_type: str,
    language: str,
    *,
    fallback_run_id: int | None = None,
    context: dict | None = None,
) -> str:
    """Return the email body followed by the event text of the run's event, or of the fallback run's one, if set."""
    custom_message = get_event_text(get_run_event_id(run_id, context=context), text_type, language)
    if not custom_message and fallback_run_id:
        custom_message = get_event_text(get_run_event_id(fallback_run_id, context=context), text_type, language)
    if custom_message:
        return email_body + "<br />" + custom_message
    return email_body


def send_registration_request_received_email(instance: Registration) -> None:
    """Send confirmation that a signup approval request was received, and notify organizers.

    Args:
        instance: Pending Registration instance created from the request form.

    """
    context: dict = {}
    events = _get_request_events(instance, context)
    with override(instance.member.language):
        email_subject = hdr_run(instance.run_id) + _("Registration request received for %(event)s") % {"event": events}
        email_body = _(
            "Hello! We have received your request to register for <b>%(event)s</b>. An organizer will review it shortly."
        ) % {"event": escape(events)}

        email_body = _append_event_text(
            email_body,
            instance.run_id,
            EventTextType.REGISTRATION_APPROVAL,
            instance.member.language,
            context=context,
        )

        my_send_mail(email_subject, email_body, instance.member, instance.run)

    association_id = get_run_association_id(instance.run_id, context=context)
    if get_association_config(association_id, "mail_signup_new"):
        for organizer in get_event_organizers(instance.run_id):
            my_send_digest_email(
                member=organizer,
                run=instance.run,
                instance=instance,
                notification_type=NotificationType.REGISTRATION_REQUEST_NEW,
            )


def send_registration_request_accepted_email(instance: Registration) -> None:
    """Send email to the player when their signup request is approved, with a link to complete registration.

    Args:
        instance: Registration instance whose request was just approved (pending set to False).

    """
    send_registration_request_assigned_email(instance.member, [instance.run], instance.run_id)


def send_registration_request_assigned_email(member: Member, runs: list[Run], request_run_id: int) -> None:
    """Send an email to the player for each run their signup request is approved into, with the link to register.

    Each email ends with the text of the event of its run or, without one, of the event the request was sent to.

    Args:
        member: Member who sent the request.
        runs: Runs where the request was approved.
        request_run_id: Run the request was sent to.

    """
    context: dict = {}
    with override(member.language):
        for run in runs:
            email_subject = hdr_run(run.id) + _("Registration request approved for %(event)s") % {"event": run}
            email_body = _("Great news! Your request to register for <b>%(event)s</b> has been approved.") % {
                "event": escape(run)
            }

            register_url = get_association_url(
                run.get_slug() + "/register", get_run_association_id(run.id, context=context)
            )
            email_body += "<br /><br />" + _("Please <a href='%(url)s'>complete your registration</a>.") % {
                "url": register_url
            }

            email_body = _append_event_text(
                email_body,
                run.id,
                EventTextType.REGISTRATION_REQUEST_APPROVED,
                member.language,
                fallback_run_id=request_run_id,
                context=context,
            )

            my_send_mail(email_subject, email_body, member, run)


def send_registration_request_rejected_email(instance: Registration) -> None:
    """Send email to the player when their pending signup request is rejected (soft-deleted).

    Args:
        instance: Pending Registration instance about to be soft-deleted.

    """
    context: dict = {}
    events = _get_request_events(instance, context)
    with override(instance.member.language):
        email_subject = hdr_run(instance.run_id) + _("Registration request declined for %(event)s") % {"event": events}
        email_body = _(
            "We regret to inform you that your request to register for <b>%(event)s</b> was not accepted."
        ) % {"event": escape(events)}
        email_body = _append_event_text(
            email_body,
            instance.run_id,
            EventTextType.REGISTRATION_REQUEST_DECLINED,
            instance.member.language,
            context=context,
        )
        my_send_mail(email_subject, email_body, instance.member, instance.run)


def send_pre_registration_confirmation_email(pre_registration: Any) -> None:
    """Handle pre-registration pre-save notifications."""
    context = {"event": pre_registration.event}
    if not pre_registration.pk:
        with override(pre_registration.member.language):
            subject = hdr(pre_registration.event) + _("Pre-registration for %(event)s") % context
            body_text = _("Your pre-registration for <b>%(event)s</b> has been successfully confirmed.") % context
            my_send_mail(subject, body_text, pre_registration.member, pre_registration.event)
