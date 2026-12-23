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
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from dateutil.relativedelta import relativedelta
from django.conf import settings as conf_settings
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist
from django.core.management.base import BaseCommand
from django.db import connection
from django.db.models import Sum
from django.utils import dateparse, timezone
from imagekit.registry import cachefile_registry, generator_registry

from larpmanager.accounting.balance import check_accounting, check_run_accounting
from larpmanager.accounting.gateway.registry import PAYMENT_GATEWAYS
from larpmanager.accounting.token_credit import get_regs, get_regs_paying_incomplete
from larpmanager.cache.basic import (
    get_association_basic_cache,
    get_run_association_id,
    get_run_basic_cache,
    get_run_event_id,
)
from larpmanager.cache.config import get_association_config, get_event_config, save_single_config_by_id
from larpmanager.cache.feature import get_association_features, get_event_features
from larpmanager.cache.registration_lookup import get_active_registrations
from larpmanager.cache.sidebar import flush_sidebar_usage
from larpmanager.mail.accounting import notify_invoice_check
from larpmanager.mail.base import check_holiday
from larpmanager.mail.digest import send_daily_organizer_summaries
from larpmanager.mail.member import send_password_reset_remainder
from larpmanager.mail.remind import (
    notify_deadlines,
    remember_character_creation,
    remember_membership,
    remember_membership_fee,
    remember_pay,
    remember_profile,
)
from larpmanager.models.access import AssociationRole, EventRole, get_association_executives
from larpmanager.models.accounting import (
    AccountingItemMembership,
    AccountingItemPayment,
    PaymentInvoice,
    PaymentStatus,
    PaymentType,
)
from larpmanager.models.association import Association, AssociationConfig, AssociationPlan
from larpmanager.models.base import PaymentMethod
from larpmanager.models.event import DevelopStatus, Event, Run, RunConfig
from larpmanager.models.larpmanager import LarpManagerChatLog
from larpmanager.models.member import Badge, Member, Membership, MembershipStatus, get_user_membership
from larpmanager.models.miscellanea import Log
from larpmanager.models.registration import Registration, TicketTier
from larpmanager.models.utils import delete_old_media_backups
from larpmanager.models.writing import Character, CharacterStatus, get_event_class_parent
from larpmanager.utils.core.common import ensure_timezone_aware, get_time_diff_today
from larpmanager.utils.io.pdf import print_run_bkg
from larpmanager.utils.larpmanager.csp import send_csp_digest
from larpmanager.utils.larpmanager.tasks import my_send_mail, notify_admins
from larpmanager.utils.publication.base import publish_event_all
from larpmanager.utils.services.easyverein.calendar import sync_missing_calendar_events
from larpmanager.utils.services.easyverein.invoice import sync_easyverein_payments, sync_missing_invoices
from larpmanager.utils.services.easyverein.mail import send_all_waiting_mails
from larpmanager.utils.services.easyverein.member import sync_easyverein_members
from larpmanager.utils.services.event import reload_registration
from larpmanager.utils.services.mattermost import sync_missing_mattermost
from larpmanager.utils.services.miscellanea import _newsletter_set_non_active
from larpmanager.views.larpmanager import get_run_lm_payment

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

# AWS reviews accounts above 5% bounces or 0.1% complaints
BOUNCE_RATE_LIMIT = 0.05
COMPLAINT_RATE_LIMIT = 0.001

# Fraction of the AWS limits at which the alert is raised, to leave room to react
REPUTATION_WARNING_RATIO = 0.7

# Rates are meaningless on a handful of messages
MIN_REPUTATION_SAMPLE = 100

# A failing SES statistics call is only reported once a week
SES_ERROR_ALERT_TIMEOUT = 86400 * 7


class Command(BaseCommand):
    """Django management command for automated background processes.

    Handles periodic tasks including:
    - Registration accounting updates
    - Reminder email sending
    - Badge achievement processing
    - Payment invoice cleanup
    - Database maintenance
    """

    help = "Automate processes "

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ARG002
        """Handle command execution with exception handling."""
        try:
            self.go()
        except Exception as e:  # noqa: BLE001 - Top-level handler must catch all errors to notify admins
            notify_admins("Automate", "", e)

    @staticmethod
    def run_easyverein_steps(*steps: Callable[[], int]) -> None:
        """Run daily EasyVerein synchronizations, isolated so that a failing one does not stop the others."""
        for step in steps:
            try:
                step()
            except Exception as err:
                logger.exception("EasyVerein step %s failed", step.__name__)
                notify_admins("Automate EasyVerein", step.__name__, err)

    def go(self) -> None:
        """Execute all automated processes.

        Performs comprehensive automation tasks including database cleanup,
        accounting updates, reminder checks, badge processing, and payment
        validation across all associations and runs.

        This method orchestrates the daily automation workflow by:
        1. Cleaning up the database
        2. Updating accounting for incomplete registrations
        3. Running feature-specific checks for each association
        4. Performing standard system-wide checks
        5. Processing run-specific automation tasks

        Note:
            This method should be scheduled to run daily via cron job or
            similar scheduling mechanism.

        """
        # Clean up database records and perform initial maintenance
        self.clean_db()

        # Clean up stale test and inactive associations
        self.clean_associations()

        # Regenerate image thumbnails missing from storage
        self.regenerate_missing_thumbnails()

        # Delete backups of replaced uploads past their retention
        delete_old_media_backups()

        # Update the registrations with incomplete payments
        self.reload_incomplete_registrations()

        # EasyVerein: refresh the linked members and book the reconciled payments, before reminding who has to pay
        self.run_easyverein_steps(sync_easyverein_members, sync_easyverein_payments)

        # Process feature-specific checks for each association
        # Only run checks if the association has the required features enabled
        for association in Association.objects.all():
            with timezone.override(association.timezone):
                self.check_association(association)
                self.check_free_plan_summary(association)

        # Perform standard system-wide maintenance checks
        # These checks run regardless of feature flags
        self.check_password_reset()
        self.check_payment_not_approved()
        self.check_old_payments()
        self.check_gateway_payments()

        # EasyVerein: issue the invoices and send the mails that failed before, publish the missing sessions
        self.run_easyverein_steps(sync_missing_invoices, send_all_waiting_mails, sync_missing_calendar_events)

        # Send daily organizer summaries for events with digest mode enabled
        self.send_organizer_summaries()

        # Send weekly recap of ask-larpmanager chat questions to admins
        self.send_chat_log_recap()

        # Warn admins when SES bounce or complaint rates approach AWS thresholds
        self.check_email_reputation()

        # Send admins weekly the Content-Security-Policy violations collected since the last digest
        if timezone.now().weekday() == 0:
            send_csp_digest()

        # Persist to the database the sidebar usage collected in cache
        flush_sidebar_usage()

        # Remind admins about paid-plan runs still unpaid
        self.check_lm_payment_reminders()

        # Retry the Mattermost sync of confirmed registrations (e.g. accounts created after the invitation)
        sync_missing_mattermost()

        # Process automation tasks for active runs only
        # Skip completed or cancelled runs to avoid unnecessary processing
        for run in Run.objects.exclude(development__in=[DevelopStatus.DONE, DevelopStatus.CANC]):
            event_features = get_event_features(run.event_id)

            with timezone.override(get_association_basic_cache(get_run_association_id(run.id))["timezone"]):
                # Check and process deadline notifications
                if "deadlines" in event_features:
                    self.check_deadline(run)

                # Update run-specific accounting records
                if "record_acc" in event_features:
                    check_run_accounting(run)

                # Generate background PDF documents for the run
                if "print_pdf" in event_features:
                    print_run_bkg(get_run_basic_cache(run.id)["association_slug"], run.get_slug())

    def check_association(self, association: Association) -> None:
        """Run all feature-specific automation checks for a single association."""
        enabled_features = get_association_features(association.id)

        # Check if reminder notifications need to be sent
        if "remind" in enabled_features:
            self.check_remind(association)

        # Process achievement/badge updates for members
        if "badge" in enabled_features:
            self.check_achievements(association)

        # Validate and update accounting records
        if "record_acc" in enabled_features:
            check_accounting(association.id)

        # Sync published events to ILDB for all upcoming runs
        if "publisher" in enabled_features:
            self.publish_runs(association)

    @staticmethod
    def publish_runs(association: Association) -> None:
        """Trigger publication sync for all visible runs."""
        for run in Run.objects.filter(event__association=association, development=DevelopStatus.SHOW):
            publish_event_all(run)

    _FREE_SUMMARY_MIN_REGISTRATIONS = 5
    _FREE_SUMMARY_FEE_RATE = Decimal("0.06")
    _FIRST_EVENT_SUMMARY_KEY = "free_summary_sent_first_event"

    @staticmethod
    def check_free_plan_summary(association: Association) -> None:
        """Email system admins a metrics summary for free-plan associations.

        Two independent triggers, each sent at most once per condition:
        - the association's first concluded event with more than 5 registrations
        - the yearly anniversary of the association's creation, if there was any
          registration activity since the previous anniversary
        """
        if association.plan != AssociationPlan.FREE:
            return

        Command._check_free_plan_first_event(association)
        Command._check_free_plan_birthday(association)

    @staticmethod
    def _admin_notice_contacts_html(association: Association) -> str:
        """Render an HTML list of the association's contact emails (main mail and executives).

        For inclusion in the body of an admin notice email; the notice itself is
        still only sent to system admins.
        """
        contacts = []
        if association.main_mail:
            contacts.append(association.main_mail)
        contacts.extend(executive.email for executive in get_association_executives(association) if executive.email)
        contact_lines = "".join(f"<li>{contact}</li>" for contact in contacts)
        return f"<ul>{contact_lines or '<li>None</li>'}</ul>"

    @staticmethod
    def _free_plan_metrics(association: Association, since: date | None = None) -> dict:
        """Aggregate registration, revenue, fee and character metrics for an association.

        Args:
            association: Association to aggregate metrics for
            since: If given, restrict to items created on/after this date; otherwise all-time
        """
        registrations = Registration.objects.filter(
            run__event__association=association, cancellation_date__isnull=True, pending=False
        )
        payments = AccountingItemPayment.objects.filter(association=association)
        characters = Character.objects.filter(event__association=association)
        if since is not None:
            registrations = registrations.filter(created__date__gte=since)
            payments = payments.filter(created__date__gte=since)
            characters = characters.filter(created__date__gte=since)

        revenue = payments.aggregate(total=Sum("value"))["total"] or 0
        fee = (revenue * Command._FREE_SUMMARY_FEE_RATE).quantize(Decimal("0.01"))

        return {
            "registrations": registrations.count(),
            "revenue": revenue,
            "fee": fee,
            "characters": characters.count(),
        }

    @staticmethod
    def _format_metrics_html(metrics: dict, currency_symbol: str) -> str:
        """Render a metrics dict (from `_free_plan_metrics`) as an HTML list."""
        return f"""<ul>
                <li>Registrations: {metrics["registrations"]}</li>
                <li>Revenue: {metrics["revenue"]}{currency_symbol}</li>
                <li>6% fee: {metrics["fee"]}{currency_symbol}</li>
                <li>Characters: {metrics["characters"]}</li>
            </ul>"""

    @staticmethod
    def _check_free_plan_first_event(association: Association) -> None:
        """Send the one-shot summary email after the first concluded event with enough registrations."""
        if AssociationConfig.objects.filter(association=association, name=Command._FIRST_EVENT_SUMMARY_KEY).exists():
            return

        today = timezone.localdate()
        for run in Run.objects.filter(event__association=association, end__lt=today).select_related("event"):
            registration_count = get_active_registrations(run.id).count()
            if registration_count <= Command._FREE_SUMMARY_MIN_REGISTRATIONS:
                continue

            metrics = Command._free_plan_metrics(association)
            currency_symbol = association.get_currency_symbol()
            subject = f"[LarpManager] First concluded event for free-plan association '{association.name}'"
            body = f"""
                Admin notice,<br /><br />
                Free-plan association <i>{association.name}</i> (slug: <b>{association.slug}</b>) just
                concluded its first event with more than {Command._FREE_SUMMARY_MIN_REGISTRATIONS}
                registrations: <b>{run.event.name}</b>.<br /><br />
                <b>All-time metrics:</b><br />
                {Command._format_metrics_html(metrics, currency_symbol)}
                <b>Association contacts:</b><br />
                {Command._admin_notice_contacts_html(association)}
                - LarpManager Automate
                """
            for _name, email in conf_settings.ADMINS:
                my_send_mail(subject, body, email)

            save_single_config_by_id(
                Association, association.id, Command._FIRST_EVENT_SUMMARY_KEY, timezone.now().isoformat()
            )
            return

    @staticmethod
    def _check_free_plan_birthday(association: Association) -> None:
        """Send the yearly anniversary summary email, catching up if a run was missed on the exact day."""
        if association.demo_type_id is not None:
            return

        today = timezone.localdate()
        created = timezone.localtime(association.created).date()

        if today.year == created.year:
            # Skip anniversary in the year the association was created
            return

        try:
            this_year_anniversary = date(today.year, created.month, created.day)
        except ValueError:
            # Feb 29 birthday, non-leap year
            this_year_anniversary = date(today.year, 2, 28)

        if today < this_year_anniversary:
            return

        year_key = f"free_summary_sent_birthday_{today.year}"
        if AssociationConfig.objects.filter(association=association, name=year_key).exists():
            return

        try:
            previous_anniversary = date(today.year - 1, created.month, created.day)
        except ValueError:
            previous_anniversary = date(today.year - 1, 2, 28)

        metrics_since_last_year = Command._free_plan_metrics(association, since=previous_anniversary)
        if metrics_since_last_year["registrations"] < Command._FREE_SUMMARY_BIRTHDAY_MIN_REGISTRATIONS:
            return

        metrics_all_time = Command._free_plan_metrics(association)
        currency_symbol = association.get_currency_symbol()
        subject = f"[LarpManager] Yearly summary for free-plan association '{association.name}'"
        body = f"""
            Admin notice,<br /><br />
            Free-plan association <i>{association.name}</i> (slug: <b>{association.slug}</b>) reached its
            yearly anniversary on LarpManager (created {created.strftime("%Y-%m-%d")}).<br /><br />
            <b>Metrics since last anniversary:</b><br />
            {Command._format_metrics_html(metrics_since_last_year, currency_symbol)}
            <b>All-time metrics:</b><br />
            {Command._format_metrics_html(metrics_all_time, currency_symbol)}
            <b>Association contacts:</b><br />
            {Command._admin_notice_contacts_html(association)}
            - LarpManager Automate
            """
        for _name, email in conf_settings.ADMINS:
            my_send_mail(subject, body, email)

        save_single_config_by_id(Association, association.id, year_key, timezone.now().isoformat())

    _FREE_SUMMARY_BIRTHDAY_MIN_REGISTRATIONS = 10

    _LM_PAYMENT_REMINDER_MONTHS = 2
    _LM_PAYMENT_MIN_REGISTRATIONS = 10
    _LM_PAYMENT_REMINDER_KEY = "lm_payment_reminder_sent"

    @staticmethod
    def check_lm_payment_reminders() -> None:
        """Notify admins about paid-plan runs still unpaid 2 months after they ended.

        For each qualifying run, lists its own registration count plus the
        registration counts of the same association's other previous unpaid runs.
        """
        cutoff = timezone.localdate() - relativedelta(months=Command._LM_PAYMENT_REMINDER_MONTHS)
        due_runs = (
            Run.objects.filter(paid__isnull=True, end__lte=cutoff)
            .exclude(plan__in=[AssociationPlan.FREE, None])
            .select_related("event", "event__association")
        )

        for run in due_runs:
            if RunConfig.objects.filter(run=run, name=Command._LM_PAYMENT_REMINDER_KEY).exists():
                continue

            get_run_lm_payment(run)
            if run.active_registrations < Command._LM_PAYMENT_MIN_REGISTRATIONS:
                continue

            association = run.event.association
            other_unpaid_runs = (
                Run.objects.filter(event__association=association, paid__isnull=True, end__lt=run.end)
                .exclude(plan__in=[AssociationPlan.FREE, None])
                .select_related("event")
            )
            other_lines = ""
            for other_run in other_unpaid_runs:
                get_run_lm_payment(other_run)
                if other_run.active_registrations < Command._LM_PAYMENT_MIN_REGISTRATIONS:
                    continue
                other_lines += f"<li>{other_run.event.name} ({other_run.get_slug()}) - {other_run.active_registrations} registrations</li>"

            subject = f"[LarpManager] Payment reminder: '{association.name}' - {run.event.name}"
            body = f"""
                Admin notice,<br /><br />
                The run <i>{run.event.name}</i> ({run.get_slug()}) of association <b>{association.name}</b>
                (slug: <b>{association.slug}</b>) ended more than
                {Command._LM_PAYMENT_REMINDER_MONTHS} months ago and is still unpaid.<br /><br />
                <b>Registrations for this run:</b> {run.active_registrations}<br /><br />
                <b>Other previous unpaid runs of this association:</b><br />
                <ul>{other_lines or "<li>None</li>"}</ul>
                <b>Association contacts:</b><br />
                {Command._admin_notice_contacts_html(association)}
                - LarpManager Automate
                """
            for _name, email in conf_settings.ADMINS:
                my_send_mail(subject, body, email)

            save_single_config_by_id(Run, run.id, Command._LM_PAYMENT_REMINDER_KEY, timezone.now().isoformat())

    _DELETION_WARNING_KEY = "deletion_warning_sent"
    _NO_DELETE_KEY = "no_delete"
    _INACTIVE_SIGNUP_THRESHOLD = 10
    _INACTIVE_LOG_DAYS = 360
    _WARNING_GRACE_DAYS = 30
    _ADMIN_NOTICE_DAYS_BEFORE = 3

    @staticmethod
    def clean_associations() -> None:
        """Delete test associations older than 1 week, and warn/delete inactive non-test ones.

        Test associations (slug starts with 'test-') are deleted after 7 days.
        Non-test associations with fewer than 10 signups and no log activity in
        the last year receive a warning email before deletion.
        Associations with the 'no_delete' config key set are never deleted.
        Admins receive a notice 7 days before an association is deleted.
        """
        now = timezone.now()

        # Process inactive non-test associations
        log_cutoff = now - timedelta(days=Command._INACTIVE_LOG_DAYS)
        for association in Association.objects.filter(created__lte=log_cutoff, demo_types__isnull=True):
            # Skip associations explicitly protected from deletion
            if AssociationConfig.objects.filter(association=association, name=Command._NO_DELETE_KEY).exists():
                continue

            has_recent_activity = Log.objects.filter(association=association, created__gte=log_cutoff).exists()
            if has_recent_activity:
                # Recent activity: clear any pending warning
                AssociationConfig.objects.filter(association=association, name=Command._DELETION_WARNING_KEY).delete()
                continue

            signup_count = Registration.objects.filter(
                run__event__association=association, cancellation_date__isnull=True, pending=False
            ).count()
            if signup_count >= Command._INACTIVE_SIGNUP_THRESHOLD:
                # Active enough: clear any pending warning
                AssociationConfig.objects.filter(association=association, name=Command._DELETION_WARNING_KEY).delete()
                continue

            warning_config = AssociationConfig.objects.filter(
                association=association, name=Command._DELETION_WARNING_KEY
            ).first()

            if warning_config is None:
                Command._send_deletion_warning(association)
                AssociationConfig.objects.create(
                    association=association,
                    name=Command._DELETION_WARNING_KEY,
                    value=now.isoformat(),
                )
            else:
                warning_date = dateparse.parse_datetime(warning_config.value)
                if not warning_date:
                    continue
                warning_date = ensure_timezone_aware(warning_date)
                days_since_warning = (now - warning_date).days
                admin_notice_threshold = Command._WARNING_GRACE_DAYS - Command._ADMIN_NOTICE_DAYS_BEFORE
                if days_since_warning >= admin_notice_threshold:
                    Command._send_admin_deletion_link(association, days_since_warning)

    @staticmethod
    def _deactivate_organizer_newsletters(association: Association) -> None:
        """Deactivate newsletter for all organizers (role number=1) before association deletion."""
        emails: set[str] = set()

        for email in AssociationRole.objects.filter(association=association, number=1).values_list(
            "members__email", flat=True
        ):
            if email:
                emails.add(email)

        for email in EventRole.objects.filter(event__association=association, number=1).values_list(
            "members__email", flat=True
        ):
            if email:
                emails.add(email)

        if association.main_mail:
            emails.add(association.main_mail)

        for email in emails:
            _newsletter_set_non_active(email)

    @staticmethod
    def _send_deletion_warning(association: Association) -> None:
        """Email association executives (or main_mail) that the org will be deleted in 30 days."""
        subject = f"Can we delete '{association.name}' on LarpManager, since it has been inactive?"
        body = f"""
            Hello,<br /><br />
            We noticed that your LarpManager organization <a href='https://{association.slug}.larpmanager.com/manage'>
            <i>{association.name}</i></a> has been inactive for a significant period. <br /><br />
            <b>Action required</b>: If you wish to keep this organization and its data,
            please reply to this email within <b>30 days</b>.<br /><br />
            If we don't hear from you, the organization and all associated data will
            be permanently removed.<br /><br />
            - LarpManager Team
            """

        recipients = list(get_association_executives(association))
        if association.main_mail:
            recipients.append(association.main_mail)
        for _name, email in conf_settings.ADMINS:
            recipients.append(email)

        for recipient in recipients:
            my_send_mail(subject, body, recipient)

    @staticmethod
    def _send_admin_deletion_link(association: Association, days_since_warning: int) -> None:
        """Email system admins a deletion confirmation link with full association details."""
        executives = get_association_executives(association)
        exec_lines = "".join(f"<li>{m.user.get_full_name()} &lt;{m.user.email}&gt;</li>" for m in executives)
        events = list(Event.objects.filter(association=association).values("name", "slug", "created"))
        event_lines = "".join(
            f"<li>{e['name']} ({e['slug']}) - created {timezone.localtime(e['created']).strftime('%Y-%m-%d')}</li>"
            for e in events
        )
        registration_count = Registration.objects.filter(run__event__association=association).count()
        delete_url = f"https://larpmanager.com/lm/clean/{association.slug}/"

        subject = f"[LarpManager] Action required: delete inactive association '{association.name}'"
        body = f"""
            Admin notice,<br /><br />
            The LarpManager organization <i>{association.name}</i> (slug: <b>{association.slug}</b>) has been
            inactive for <b>{days_since_warning} days</b> since the deletion warning was sent.<br /><br />
            <b>Association details:</b><br />
            <ul>
                <li>Name: {association.name}</li>
                <li>Slug: {association.slug}</li>
                <li>Created: {timezone.localtime(association.created).strftime("%Y-%m-%d")}</li>
                <li>Contact email: {association.main_mail or "-"}</li>
                <li>Total registrations: {registration_count}</li>
            </ul>
            <b>Executive members:</b><br />
            <ul>{exec_lines or "<li>None</li>"}</ul>
            <b>Events ({len(events)}):</b><br />
            <ul>{event_lines or "<li>None</li>"}</ul>
            To permanently delete this association, visit:<br />
            <a href='{delete_url}'>{delete_url}</a><br /><br />
            To prevent deletion, set the <code>no_delete</code> config key on this association.<br /><br />
            - LarpManager Automate
            """

        for _name, email in conf_settings.ADMINS:
            my_send_mail(subject, body, email)

    @staticmethod
    def check_old_payments() -> None:
        """Delete payment invoices older than 365 days with CREATED status."""
        # Bulk delete old payment invoices in a single query
        reference_date = timezone.now() - timedelta(days=365)
        PaymentInvoice.objects.filter(status=PaymentStatus.CREATED, created__lte=reference_date).delete()

    _GATEWAY_STUCK_RATIO_THRESHOLD = 0.5

    @staticmethod
    def check_gateway_payments() -> None:
        """Notify admins if a payment gateway looks broken.

        For each payment method with an actual gateway (excludes the ones
        which are manually confirmed), compares the number of
        invoices left in CREATED status against the number that reached
        CHECKED status over the last 3 days. A high ratio of created-but-
        never-checked invoices points to a gateway integration failure.
        """
        reference_date = timezone.now() - timedelta(days=3)
        gateway_methods = PaymentMethod.objects.filter(slug__in=PAYMENT_GATEWAYS)

        for method in gateway_methods:
            created_count = PaymentInvoice.objects.filter(
                method=method, status=PaymentStatus.CREATED, created__gte=reference_date
            ).count()
            checked_count = PaymentInvoice.objects.filter(
                method=method, status=PaymentStatus.CHECKED, created__gte=reference_date
            ).count()

            if created_count == 0:
                continue

            ratio = created_count / (checked_count or 1)
            if ratio > Command._GATEWAY_STUCK_RATIO_THRESHOLD:
                notify_admins(
                    "Gateway payment issue",
                    f"Method '{method.slug}': {created_count} created vs {checked_count} checked "
                    f"in last 3 days (ratio {ratio:.2f})",
                )

    @staticmethod
    def check_payment_not_approved() -> None:
        """Notify admins about payment invoices awaiting approval.

        Sends notifications for submitted payment invoices and cleans up
        orphaned invoices that reference non-existent objects.
        """
        # Notify payment invoices not approved
        for payment_invoice in PaymentInvoice.objects.filter(status=PaymentStatus.SUBMITTED):
            try:
                notify_invoice_check(payment_invoice, reminder=True)
            except ObjectDoesNotExist:
                payment_invoice.delete()
            except Exception as exception:  # noqa: BLE001 - Batch operation must continue and notify admins on any error
                notify_admins("notify_invoice_check fail", payment_invoice.idx, exception)

    @staticmethod
    def check_password_reset() -> None:
        """Send password reset reminders and clear processed requests."""
        # check password reset
        pending_reset_memberships = Membership.objects.exclude(password_reset__exact="")
        for membership in pending_reset_memberships.exclude(password_reset__isnull=True):
            send_password_reset_remainder(membership)
            membership.password_reset = ""
            membership.save()

    @staticmethod
    def check_email_reputation() -> None:
        """Notify admins when SES bounce or complaint rates get close to the AWS limits.

        AWS places an account under review above 5% bounces or 0.1% complaints,
        so the alert fires well before sending is suspended.
        """
        if not all(
            [
                getattr(conf_settings, "AWS_SES_ACCESS_KEY_ID", None),
                getattr(conf_settings, "AWS_SES_SECRET_ACCESS_KEY", None),
                getattr(conf_settings, "AWS_SES_REGION_NAME", None),
            ]
        ):
            return

        try:
            client = boto3.client(
                "ses",
                aws_access_key_id=conf_settings.AWS_SES_ACCESS_KEY_ID,
                aws_secret_access_key=conf_settings.AWS_SES_SECRET_ACCESS_KEY,
                region_name=conf_settings.AWS_SES_REGION_NAME,
            )
            data_points = client.get_send_statistics().get("SendDataPoints", [])
        except (ClientError, BotoCoreError) as exc:
            # A misconfiguration fails on every daily run: warn once a week, not every day
            if cache.add("ses_statistics_unavailable", 1, SES_ERROR_ALERT_TIMEOUT):
                notify_admins("SES statistics unavailable", str(exc))
            return

        # Aggregate the last day of data points, which SES reports in 15 minute buckets
        limit = datetime.now(UTC) - timedelta(days=1)
        sent = bounces = complaints = 0
        for point in data_points:
            timestamp = point.get("Timestamp")
            # A point without a timestamp cannot be placed in the window: SES reports up to
            # two weeks of data, so counting it would inflate a rate advertised as daily
            if not timestamp:
                continue
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=UTC)
            if timestamp < limit:
                continue
            sent += point.get("DeliveryAttempts", 0)
            bounces += point.get("Bounces", 0)
            complaints += point.get("Complaints", 0)

        if sent < MIN_REPUTATION_SAMPLE:
            return

        bounce_rate = bounces / sent
        complaint_rate = complaints / sent
        bounce_warning = BOUNCE_RATE_LIMIT * REPUTATION_WARNING_RATIO
        complaint_warning = COMPLAINT_RATE_LIMIT * REPUTATION_WARNING_RATIO
        if bounce_rate <= bounce_warning and complaint_rate <= complaint_warning:
            return

        notify_admins(
            "SES reputation warning",
            f"Sent: {sent} - bounces: {bounces} ({bounce_rate:.2%}) - complaints: {complaints} ({complaint_rate:.2%})",
        )

    @staticmethod
    def reload_incomplete_registrations() -> None:
        """Recalculate the registrations with incomplete payments, retrying the campaign character assignment."""
        for registration in get_regs_paying_incomplete().select_related("run", "run__event", "ticket", "member"):
            reload_registration(registration)

    @staticmethod
    def clean_db() -> None:
        """Execute configured database cleanup operations."""
        with connection.cursor() as database_cursor:
            for cleanup_sql_query in conf_settings.CLEAN_DB:
                database_cursor.execute(cleanup_sql_query)

    @staticmethod
    def regenerate_missing_thumbnails() -> None:
        """Generate imagekit cache files whose source image exists but cached file is missing from storage."""
        regenerated = 0
        failed = 0
        for generator_id in generator_registry.get_ids():
            for image_file in cachefile_registry.get(generator_id):
                try:
                    if not image_file.name or image_file.storage.exists(image_file.name):
                        continue
                    image_file.generate(force=True)
                    regenerated += 1
                except Exception:  # noqa: BLE001 - Missing or corrupted source must not stop the other images
                    failed += 1
        if regenerated or failed:
            logger.info("Thumbnails regenerated: %s - failed: %s", regenerated, failed)

    def check_achievements(self, association: Association) -> None:
        """Process badge achievements for association members.

        Analyzes past and future event registrations and past event roles to award
        badges based on participation, organization, and friend referral patterns.
        """
        # Initialize cache for badges and player data
        cache = {"badges": {}, "players": {}}
        events_by_id = {}

        # Track which members have already been processed for roles per event to prevent double counting
        processed_orga_events = set()
        processed_staff_events = set()

        # Process past events for participation and staff/organizer roles
        for run in Run.objects.filter(end__lt=timezone.localdate(), event__association=association):
            # Process regular player registrations
            registrations = get_active_registrations(run.id)
            for registration in registrations.exclude(
                ticket__tier__in=[TicketTier.WAITING, TicketTier.STAFF, TicketTier.NPC],
            ):
                self.check_ach_player(registration, cache)

            # Process staff and organizer roles for this event
            event = run.event
            event_roles = EventRole.objects.filter(event=event).prefetch_related("members")

            for role in event_roles:
                for member in role.members.all():
                    if role.number == 1:
                        # Organizer role tracking
                        tracking_key = (member.id, event.id)
                        if tracking_key not in processed_orga_events:
                            processed_orga_events.add(tracking_key)
                            self.get_count("orga", cache, member)
                            self.check_badge_orga(member, cache)
                    else:
                        # Staff role tracking
                        tracking_key = (member.id, event.id)
                        if tracking_key not in processed_staff_events:
                            processed_staff_events.add(tracking_key)
                            self.get_count("staff", cache, member)
                            self.check_badge_staff(member, cache)

            # Cache event data for reference
            events_by_id[run.event_id] = run.event

    def add_member_badge(self, badge_code: str, member: Member, badge_cache: dict) -> None:
        """Award a badge to a member if not already possessed.

        This method checks if a member already has a specific badge and awards it
        if they don't. It uses a cache for performance optimization to avoid
        repeated database queries.

        Args:
            badge_code: Badge code identifier to award
            member: Member instance to award the badge to
            badge_cache: Badge and player cache dictionary for performance optimization

        Returns:
            None

        """
        # Check if member already possesses this badge
        if badge_code in self.get_cache_badges_player(badge_cache, member):
            return

        # Retrieve badge object from cache
        badge = self.get_cache_badge(badge_cache, badge_code)
        if not badge:
            return

        # Award badge to member by adding to many-to-many relationship
        badge.members.add(member)

    def check_event_badge(self, event: Event, m: Member, cache: dict[str, Any]) -> None:
        """Award event-specific badge to member."""
        self.add_member_badge(event.slug, m, cache)

    @staticmethod
    def get_cache_badges_player(cache: dict, member: Member) -> list:
        """Get cached list of badge codes for a member."""
        # Check if member's badges are already cached
        if member.id not in cache["players"]:
            # Build list of badge codes from member's badges
            badge_codes = [badge.cod for badge in member.badges.all()]

            # Cache the badge codes for this member
            cache["players"][member.id] = badge_codes

        # Return cached badge codes
        return cache["players"][member.id]

    @staticmethod
    def get_cache_badge(badge_cache: dict, badge_code: str) -> Badge | None:
        """Get badge instance from cache or database.

        Retrieves a badge by code from the provided cache dictionary. If the badge
        is not found in cache, attempts to fetch it from the database and stores
        it in the cache for future use.

        Args:
            badge_cache: Dictionary containing cached badge instances under 'badges' key
            badge_code: Badge code string used to identify and retrieve the badge

        Returns:
            Badge instance if found in cache or database, None if not found or on error

        Note:
            Modifies the cache dictionary by adding newly fetched badges

        """
        try:
            # Check if badge code is not already cached
            if badge_code not in badge_cache["badges"]:
                # Fetch badge from database and store in cache
                badge_cache["badges"][badge_code] = Badge.objects.get(cod=badge_code)

            # Return cached badge instance
            return badge_cache["badges"][badge_code]
        except ObjectDoesNotExist:
            # Return None if badge not found
            return None

    @staticmethod
    def get_count(
        counter_name: str,
        activity_cache: dict[str, dict[int, int]],
        member: Member,
        increment_value: int = 1,
    ) -> int:
        """Track and increment member activity counters.

        Args:
            counter_name: Counter name (e.g., 'play', 'staff', 'orga')
            activity_cache: Activity cache mapping counter names to member ID counters
            member: Member instance
            increment_value: Value to add to counter (default: 1)

        Returns:
            Updated counter value for the member

        """
        # Initialize counter type if not exists
        if counter_name not in activity_cache:
            activity_cache[counter_name] = {}

        # Initialize member counter if not exists
        if member.id not in activity_cache[counter_name]:
            activity_cache[counter_name][member.id] = 0

        # Increment counter and return new value
        activity_cache[counter_name][member.id] += increment_value
        return activity_cache[counter_name][member.id]

    def check_ach_player(self, registration: Registration, cache: dict) -> None:
        """Check and award player participation badges based on play count.

        Awards bronze, silver, gold, and platinum badges to players based on
        their number of registrations/participation events.

        Args:
            registration: Registration instance for the current player
            cache: Activity cache dictionary for tracking play counts across members

        Returns:
            None

        """
        # Count total registrations/plays for this member
        play_count = self.get_count("play", cache, registration.member)

        # Define badge tiers and their required play count thresholds
        badge_types = ["bronze", "silver", "gold", "platinum"]
        play_count_limits = [1, 5, 10, 15]

        # Iterate through each badge tier and award if threshold is met
        for badge_index in range(len(badge_types)):
            if play_count < play_count_limits[badge_index]:
                continue

            # Generate badge key and award to member
            badge_key = f"player-{badge_types[badge_index]}"
            self.add_member_badge(badge_key, registration.member, cache)

    def check_badge_help(self, m: Member, cache: dict) -> None:
        """Check and award help/support badges based on member activity.

        Evaluates a member's help activity count and awards bronze-level badges
        when specific thresholds are met. Currently supports bronze tier badges
        for members who have provided help at least once.

        Args:
            m: Member instance to check for badge eligibility
            cache: Activity cache dictionary for tracking help counts and badges

        Returns:
            None: Function modifies cache in-place by adding badges

        """
        # Retrieve the current help activity count for this member
        count = self.get_count("help", cache, m)

        # Define badge tiers and their corresponding thresholds
        tp = ["bronze"]  # Available badge tiers
        lm = [1]  # Minimum help count required for each tier

        # Iterate through each badge tier and check eligibility
        for i in range(len(tp)):
            # Skip if member hasn't reached the threshold for this tier
            if count < lm[i]:
                continue

            # Generate badge key and award it to the member
            k = f"help-{tp[i]}"
            self.add_member_badge(k, m, cache)

    def check_badge_trad(self, m: Member, cache: dict) -> None:
        """Check and award translation/localization badges based on member activity.

        Evaluates a member's translation contributions and awards appropriate badges
        based on predefined thresholds. Currently supports bronze badge for 1+ translations.

        Args:
            m: Member instance to check for badge eligibility
            cache: Activity cache dictionary for tracking translation counts and badge state

        Returns:
            None: Function modifies cache in-place by adding eligible badges

        """
        # Retrieve translation count from cache for the member
        count = self.get_count("trad", cache, m)

        # Define badge types and their minimum requirements
        tp = ["bronze"]
        lm = [1]

        # Iterate through each badge type and check eligibility
        for i in range(len(tp)):
            # Skip if member hasn't met minimum requirement for this badge
            if count < lm[i]:
                continue

            # Award badge if requirements are met
            k = f"trad-{tp[i]}"
            self.add_member_badge(k, m, cache)

    def check_badge_staff(self, m: Member, cache: dict) -> None:
        """Check and award staff participation badges based on staff registration count.

        Evaluates a member's staff participation history and awards bronze, silver,
        gold, or platinum badges based on the number of staff registrations. Badges
        are awarded cumulatively (e.g., a member with 7 registrations gets bronze,
        silver, and gold badges).

        Args:
            m: Member instance to check for badge eligibility
            cache: Activity cache dictionary for tracking staff participation counts
                  and preventing duplicate badge awards

        Returns:
            None: Function modifies cache state and awards badges as side effects

        """
        # Get total count of staff registrations for this member
        count = self.get_count("staff", cache, m)

        # Define badge types and their minimum requirements
        tp = ["bronze", "silver", "gold", "platinum"]
        lm = [1, 4, 7, 10]

        # Iterate through each badge tier and award if requirements are met
        for i in range(len(tp)):
            # Skip if member hasn't reached the minimum count for this badge
            if count < lm[i]:
                continue

            # Generate badge key and award the badge to the member
            k = f"staff-{tp[i]}"
            self.add_member_badge(k, m, cache)

    def check_badge_orga(self, m: Member, cache: dict) -> None:
        """Check and award organizer badges based on event organization count.

        Evaluates a member's organizing activity and awards bronze, silver, gold,
        or platinum organizer badges based on predefined thresholds.

        Args:
            m: Member instance to check for organizer badges
            cache: Activity cache dictionary for tracking organizer counts
                  and preventing duplicate badge awards

        Returns:
            None: Badges are awarded as side effects through add_member_badge

        """
        # Get the total count of events organized by this member
        count = self.get_count("orga", cache, m)

        # Define badge types and their corresponding thresholds
        tp = ["bronze", "silver", "gold", "platinum"]
        lm = [1, 3, 5, 7]

        # Iterate through each badge tier and award if threshold is met
        for i in range(len(tp)):
            # Skip if member hasn't reached this threshold yet
            if count < lm[i]:
                continue

            # Construct badge key and award the badge
            k = f"organizzatore-{tp[i]}"
            self.add_member_badge(k, m, cache)

    def check_remind(self, association: Association) -> None:
        """Check and send reminder emails for association registrations.

        This function processes reminders for upcoming event registrations based on
        association configuration. It respects holiday settings and reminder day
        preferences while filtering for future events.

        Args:
            association (Association): Association instance to process reminders for.
                Must have get_config method for accessing configuration values.

        Returns:
            None: This function performs side effects (sending emails) but returns nothing.

        Note:
            The function filters out registrations for events that start within 3 days
            or have already started, and only processes events with valid start dates.

        """
        # Check if reminders should be sent during holidays
        send_reminders_during_holidays = association.get_config("remind_holidays")

        # Skip processing if it's a holiday and holiday reminders are disabled
        if not send_reminders_during_holidays and check_holiday():
            return

        # Get the number of days before event to send reminders
        reminder_days_before_event = int(association.get_config("remind_days"))

        # Get all registrations for this association
        registrations_queryset = get_regs(association)

        # Calculate reference date (3 days from now) to filter out immediate events
        minimum_start_date = timezone.localdate() + timedelta(days=3)

        # Filter registrations to exclude events without start dates or starting too soon
        registrations_queryset = registrations_queryset.exclude(run__start__isnull=True).exclude(
            run__start__lte=minimum_start_date,
        )

        # Process each qualifying registration for reminder emails
        for registration in registrations_queryset.select_related("run", "ticket"):
            self.remind_reg(registration, association, reminder_days_before_event)

    def remind_reg(self, registration: Registration, association: Association, remind_days: int) -> None:
        """Process reminder logic for a specific registration.

        Handles various reminder scenarios based on registration status, membership state,
        and event features. Sends appropriate reminder emails based on the registration's
        current state and membership requirements.

        Args:
            registration: Registration instance to check reminders for
            association: Association instance containing the registration
            remind_days: Interval in days for sending reminders

        Returns:
            None

        """
        # Get event features and user membership for this registration
        event_features = get_event_features(get_run_event_id(registration.run_id))
        get_user_membership(registration.member, association.id)

        # Check if today is the scheduled day to send reminder emails
        # Only send reminders on specific intervals based on registration creation date
        if get_time_diff_today(registration.created) % remind_days != 1:
            return

        # Process reminders only for non-waiting registrations
        if registration.ticket and registration.ticket.tier != TicketTier.WAITING:
            membership = registration.member.membership
            reminder_sent = False

            # Handle membership-related reminders if membership feature is enabled
            if "membership" in event_features:
                # Send membership reminder for empty or joined members
                if membership.status in (MembershipStatus.EMPTY, MembershipStatus.JOINED):
                    remember_membership(registration)
                    reminder_sent = True
                # Check membership fee payment for accepted members (except LAOG events)
                elif "laog" not in event_features and membership.status == MembershipStatus.ACCEPTED:
                    self.check_membership_fee(registration)
                    reminder_sent = True

            # Send profile completion reminder if membership wasn't handled and profile incomplete
            if not reminder_sent and not membership.compiled:
                remember_profile(registration)

            # Send character creation/confirmation reminder if character creation is enabled
            if "user_character" in event_features and registration.ticket.tier not in (
                TicketTier.STAFF,
                TicketTier.NPC,
            ):
                self.check_character(registration)

        # Check payment status and send payment reminders if registration has alerts
        if registration.alert:
            self.check_payment(registration)

    @staticmethod
    def check_character(registration: Registration) -> None:
        """Check if character creation/confirmation reminder should be sent.

        Args:
            registration: Registration instance to check character status for

        Returns:
            None: Function performs side effects (sending reminders) but returns nothing

        Note:
            Sends a "not created" reminder if the player has fewer characters than
            required, or a "not approved" reminder if approval is required and the
            player's characters have not all been approved yet.

        """
        event_id = get_run_event_id(registration.run_id)
        required_characters = int(get_event_config(event_id, "user_character_max"))

        # characters are an inheritable element: in a campaign they live on the parent event
        characters_event_id = get_event_class_parent(event_id, Character)
        characters = Character.objects.filter(
            event_id=characters_event_id, player_id=registration.member_id, deleted__isnull=True
        )
        if characters.count() < required_characters:
            remember_character_creation(registration)
            return

        requires_approval = get_event_config(event_id, "user_character_approval")
        if not requires_approval:
            return

        uncorfimed_characters = characters.filter(status__in=[CharacterStatus.CREATION, CharacterStatus.REVIEW]).count()
        if uncorfimed_characters > 0:
            remember_character_creation(registration, requires_approval=True)

    @staticmethod
    def check_membership_fee(registration: Registration) -> None:
        """Check if membership fee reminder should be sent.

        This function determines whether a membership fee reminder should be sent
        to a member based on their registration status, payment history, and
        pending invoices for the current year.

        Args:
            registration: Registration instance to check membership fee for

        Returns:
            None: Function performs side effects (sending reminders) but returns nothing

        Note:
            Only processes registrations for the current year and sends reminders
            only if no membership fee has been paid and no payment is pending.

        """
        # Get current year for membership fee validation
        current_year = timezone.localdate().year

        # Skip if registration is not for current year
        if current_year != registration.run.end.year:
            return

        # Check if membership fee has already been paid for this year
        membership_fee_already_paid = AccountingItemMembership.objects.filter(
            year=registration.run.end.year,
            member=registration.member,
            association_id=get_run_association_id(registration.run_id),
        ).count()
        if membership_fee_already_paid > 0:
            return

        # Check if there are pending membership payments
        membership_payment_pending = PaymentInvoice.objects.filter(
            member=registration.member,
            status=PaymentStatus.SUBMITTED,
            typ=PaymentType.REGISTRATION,
        ).count()
        if membership_payment_pending > 0:
            return

        # Send membership fee reminder if no payment exists and none pending
        remember_membership_fee(registration)

    @staticmethod
    def check_payment(registration: Registration) -> None:
        """Check if payment reminder should be sent for registration.

        This function determines whether a payment reminder should be sent to a member
        for their registration by checking various conditions including alert status,
        quota availability, and existing pending payments.

        Args:
            registration: Registration instance to check payment alerts for

        Returns:
            None: This function performs actions but does not return a value

        """
        # Check if alerts are enabled for this registration
        if not registration.alert:
            return

        # Verify that the registration has an associated quota
        if not registration.quota:
            return

        # Query for any existing submitted payment invoices for this registration
        # to avoid sending duplicate payment reminders
        pending_payment_invoices = PaymentInvoice.objects.filter(
            member_id=registration.member_id,
            status=PaymentStatus.SUBMITTED,
            typ=PaymentType.REGISTRATION,
            idx=registration.id,
        )

        # If there are pending payments, skip sending reminder
        if pending_payment_invoices.count() > 0:
            return

        # Send payment reminder if all conditions are met
        remember_pay(registration)

    @staticmethod
    def check_deadline(run: Run) -> None:
        """Check and send deadline notifications for run.

        This function performs deadline checking for a specific run, considering holidays,
        run timing constraints, and configured deadline intervals. It will send notifications
        when appropriate based on the deadline_days configuration.

        Args:
            run: Run instance to check deadlines for. Must have start date and associated event.

        Returns:
            None

        """
        # Skip processing if today is a holiday
        if check_holiday():
            return

        # Calculate reference date (7 days ago) and skip if run is too old or has no start date
        reference_date = timezone.localdate() - timedelta(days=7)
        if not run.start or run.start < reference_date:
            return

        # Get deadline interval configuration for the association
        deadline_interval_days = int(get_association_config(get_run_association_id(run.id), "deadline_days"))
        if not deadline_interval_days:
            return

        # Check if today matches the deadline notification schedule
        # Only notify when days until run start modulo deadline_days equals 1
        if get_time_diff_today(run.start) % deadline_interval_days != 1:
            return

        # Send deadline notifications for this run
        notify_deadlines(run)

    @staticmethod
    def send_organizer_summaries() -> None:
        """Send daily summary emails to organizers for events with digest mode enabled."""
        send_daily_organizer_summaries()

    @staticmethod
    def send_chat_log_recap() -> None:
        """Send admins a weekly recap of questions asked through the ask-larpmanager chat widget."""
        # Only run once a week
        if timezone.now().weekday() != 0:
            return

        week_ago = timezone.now() - timedelta(days=7)
        chat_logs = (
            LarpManagerChatLog.objects.filter(created__gte=week_ago).select_related("member").order_by("created")
        )
        if not chat_logs:
            return

        body = "<br /><br />".join(
            f"{chat_log.created:%Y-%m-%d %H:%M} - {chat_log.member} - {chat_log.question}" for chat_log in chat_logs
        )
        notify_admins("Weekly ask-larpmanager questions recap", body)
