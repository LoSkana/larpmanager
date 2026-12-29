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
from typing import Any

from allauth.account.signals import user_logged_in as allauth_user_logged_in
from allauth.socialaccount.models import SocialAccount
from allauth.socialaccount.signals import pre_social_login, social_account_added
from axes.signals import user_locked_out
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_save
from django.dispatch import receiver
from django_otp.plugins.otp_static.models import StaticDevice
from django_otp.plugins.otp_totp.models import TOTPDevice
from paypal.standard.ipn.signals import invalid_ipn_received, valid_ipn_received
from safedelete.signals import post_softdelete, pre_softdelete

from larpmanager.accounting.balance import refresh_concluded_run_balance
from larpmanager.accounting.base import (
    handle_accounting_item_collection_post_save,
    handle_accounting_item_payment_pre_save,
    handle_collection_pre_save,
)
from larpmanager.accounting.gateway.paypal import handle_invalid_paypal_ipn, handle_valid_paypal_ipn
from larpmanager.accounting.payment import (
    cleanup_membership_fee_reservation,
    process_collection_status_change,
    process_payment_invoice_status_change,
    process_refund_request_status_change,
)
from larpmanager.accounting.recompute import (
    check_automatic_discounts_member,
    check_automatic_discounts_runs,
    check_registration_events,
    log_registration_ticket_saved,
    process_accounting_discount_post_save,
    process_discount_post_save,
    process_registration_deleted_discounts,
    process_registration_option_post_save,
    process_registration_question_post_save,
    recompute_after_item_saved,
    store_discount_previous_terms,
    store_registration_question_previous_charge,
)
from larpmanager.accounting.registration import process_registration_pre_save
from larpmanager.accounting.token_credit import (
    store_previous_balance_owner,
)
from larpmanager.accounting.vat import calculate_payment_vat
from larpmanager.cache.accounting import refresh_member_accounting_cache
from larpmanager.cache.association import clear_association_cache
from larpmanager.cache.association_text import (
    update_association_text_cache_on_save,
)
from larpmanager.cache.association_translation import clear_association_translation_cache
from larpmanager.cache.basic import (
    get_event_association_id,
    get_run_basic_cache,
    reset_association_basic_cache,
    reset_event_basic_cache,
    reset_run_basic_cache,
)
from larpmanager.cache.bulk import on_bulk_model_changed, on_event_role_deleted, on_event_role_members_changed
from larpmanager.cache.button import clear_event_button_cache
from larpmanager.cache.character import (
    clear_event_cache_all_runs,
    clear_run_cache_and_media,
    on_character_factions_m2m_changed,
    on_character_pre_save_update_cache,
    on_faction_pre_save_update_cache,
    on_quest_pre_save_update_cache,
    on_quest_type_pre_save_update_cache,
    on_trait_pre_save_update_cache,
    reset_character_registration_cache,
    update_member_event_character_cache,
)
from larpmanager.cache.config import (
    reset_association_configs,
    reset_character_configs,
    reset_event_configs,
    reset_member_configs,
    reset_run_configs,
)
from larpmanager.cache.event_text import update_event_text_cache_on_save
from larpmanager.cache.experience import (
    EXP_RELATIONSHIPS,
    clear_event_exp_calls_cache,
    clear_event_exp_exclusives_cache,
    clear_event_exp_systems_cache,
    on_ability_saved,
    on_character_saved,
    on_exclusive_abilities_m2m_changed,
    on_writing_option_saved,
    refresh_criterion_relationships,
    refresh_delivery_relationships,
    refresh_modifier_relationships,
    refresh_modifier_rels_dirty_background,
    refresh_rule_relationships,
)
from larpmanager.cache.feature import (
    clear_event_features_cache,
    get_event_features,
    on_association_post_save_reset_features_cache,
)
from larpmanager.cache.fields import clear_event_fields_cache
from larpmanager.cache.larpmanager import (
    clear_blog_cache,
    clear_larpmanager_collaborators_cache,
    clear_larpmanager_home_cache,
    clear_larpmanager_texts_cache,
    clear_multi_organization_home_cache,
)
from larpmanager.cache.links import (
    clear_run_event_links_cache,
    reset_event_links,
)
from larpmanager.cache.permission import (
    clear_association_permission_cache,
    clear_event_permission_cache,
    clear_index_permission_cache,
)
from larpmanager.cache.question import clear_registration_questions_cache, clear_writing_questions_cache
from larpmanager.cache.registration import character_registration_updated, on_character_update_registration_cache
from larpmanager.cache.registration_counts import clear_registration_counts_cache
from larpmanager.cache.registration_lookup import clear_registration_tickets_cache
from larpmanager.cache.rels import (
    EVENT_RELATIONSHIPS,
    clear_event_relationships_cache,
    collect_relationship_tag_characters,
    mark_plot_character_rel_dirty,
    on_relationship_tags_m2m_changed,
    refresh_character_related_caches,
    refresh_character_relationships,
    refresh_character_relationships_background,
    refresh_characters_relationships,
    refresh_event_faction_relationships_background,
    refresh_event_plot_relationships_background,
    refresh_event_prologue_relationships_background,
    refresh_event_quest_relationships_background,
    refresh_event_questtype_relationships_background,
    refresh_event_speedlarp_relationships_background,
    remove_item_from_cache_section,
)
from larpmanager.cache.role import remove_association_role_cache, remove_event_role_cache
from larpmanager.cache.run import (
    get_event_run_ids,
    on_event_post_save_reset_config_cache,
    on_event_pre_save_invalidate_cache,
    on_run_post_save_reset_config_cache,
    on_run_pre_save_invalidate_cache,
    reset_cache_config_run,
    reset_cache_config_run_ids,
    reset_event_run_ids_cache,
    update_visible_factions,
)
from larpmanager.cache.skin import clear_skin_cache, on_association_skin_pre_save_clear_old_domain
from larpmanager.cache.text_fields import update_text_fields_cache
from larpmanager.cache.warehouse import on_warehouse_item_assignment_changed, on_warehouse_item_tags_m2m_changed
from larpmanager.cache.widget import (
    clear_widget_cache_association,
    clear_widget_cache_for_event,
    on_association_pre_save_timezone_reset_widgets,
    reset_widgets,
)
from larpmanager.cache.writing import clear_relationship_tags_cache
from larpmanager.cache.wwyltd import reset_features_cache, reset_guides_cache, reset_tutorials_cache
from larpmanager.mail.accounting import (
    send_collection_activation_email,
    send_donation_confirmation_email,
    send_expense_approval_email,
    send_expense_notification_email,
    send_gift_collection_notification_email,
    send_payment_confirmation_email,
    send_token_credit_notification_email,
)
from larpmanager.mail.base import (
    on_association_roles_m2m_changed,
    on_event_roles_m2m_changed,
    send_character_status_update_email,
    send_support_ticket_email,
    send_trait_assignment_email,
)
from larpmanager.mail.member import (
    on_member_badges_m2m_changed,
    send_chat_message_notification_email,
    send_help_question_notification_email,
    send_membership_payment_notification_email,
)
from larpmanager.mail.registration import (
    clear_character_full_options_notified,
    send_character_assignment_email,
    send_pre_registration_confirmation_email,
    send_registration_cancellation_email,
    send_registration_deletion_email,
    send_registration_request_rejected_email,
)
from larpmanager.mail.suppression import reset_suppression_cache
from larpmanager.models.access import AssociationPermission, AssociationRole, EventPermission, EventRole
from larpmanager.models.accounting import (
    AccountingItem,
    AccountingItemCollection,
    AccountingItemDiscount,
    AccountingItemDonation,
    AccountingItemExpense,
    AccountingItemMembership,
    AccountingItemOther,
    AccountingItemPayment,
    Collection,
    Discount,
    PaymentInvoice,
    RefundRequest,
)
from larpmanager.models.association import (
    Association,
    AssociationConfig,
    AssociationSkin,
    AssociationText,
    AssociationTranslation,
)
from larpmanager.models.base import (
    Feature,
    FeatureModule,
    auto_assign_sequential_numbers,
    auto_set_media_token,
    auto_set_uuid,
    debug_set_uuid,
    update_model_search_field,
)
from larpmanager.models.casting import AssignmentTrait, Casting, Quest, QuestType, Trait, refresh_all_instance_traits
from larpmanager.models.event import (
    Event,
    EventButton,
    EventConfig,
    EventText,
    PreRegistration,
    ProgressStep,
    Run,
    RunConfig,
)
from larpmanager.models.experience import (
    AbilityExp,
    AbilityTypeExp,
    CallExp,
    CriterionExp,
    DeliveryExp,
    ExclusiveExp,
    ModifierExp,
    RuleExp,
    SystemExp,
)
from larpmanager.models.form import (
    RegistrationOption,
    RegistrationQuestion,
    WritingAnswer,
    WritingOption,
    WritingQuestion,
)
from larpmanager.models.inventory import Inventory, PoolBalance, PoolType
from larpmanager.models.larpmanager import (
    LarpManagerBlog,
    LarpManagerCollaborator,
    LarpManagerDemoType,
    LarpManagerFaq,
    LarpManagerGuide,
    LarpManagerHighlight,
    LarpManagerNewsletter,
    LarpManagerPartner,
    LarpManagerText,
    LarpManagerTicket,
    LarpManagerTutorial,
    NewsletterStatus,
)
from larpmanager.models.member import Badge, Member, MemberConfig, Membership
from larpmanager.models.miscellanea import (
    ChatMessage,
    EmailSuppression,
    HelpQuestion,
    Log,
    PlayerRelationship,
    WarehouseItem,
    WarehouseItemAssignment,
)
from larpmanager.models.registration import (
    Registration,
    RegistrationCharacterRel,
    RegistrationInstallment,
    RegistrationQuota,
    RegistrationSection,
    RegistrationTicket,
)
from larpmanager.models.utils import delete_replaced_media_files
from larpmanager.models.writing import (
    Character,
    CharacterConfig,
    Faction,
    Handout,
    HandoutTemplate,
    Plot,
    PlotCharacterRel,
    Prologue,
    Relationship,
    RelationshipTag,
    SpeedLarp,
    get_event_elements,
    replace_character_names,
)
from larpmanager.utils.auth.adapter import MySocialAccountAdapter
from larpmanager.utils.auth.permission import auto_assign_event_permission_number
from larpmanager.utils.auth.second_factor import on_social_login, refresh_otp_device_cache, refuse_social_connect
from larpmanager.utils.core.clone_guard import is_clone_active
from larpmanager.utils.core.guard import is_experience_recalc_deferred
from larpmanager.utils.core.truncate_guard import truncate_char_fields
from larpmanager.utils.io.pdf import (
    cleanup_character_pdfs_on_save,
    cleanup_faction_pdfs_on_save,
    cleanup_handout_pdfs_after_save,
    cleanup_handout_template_pdfs_after_save,
    cleanup_pdfs_on_trait_assignment,
    cleanup_relationship_pdfs_after_save,
    deactivate_castings_and_remove_pdfs,
    delete_character_pdf_files,
)
from larpmanager.utils.larpmanager.tasks import events_detached, notify_admins
from larpmanager.utils.larpmanager.tutorial import auto_assign_faq_sequential_number, generate_tutorial_url_slug
from larpmanager.utils.publication.base import (
    publish_association_radar,
    publish_event,
    publish_event_role,
    publish_registration,
)
from larpmanager.utils.publication.ildb import ILDB_CONFIG_KEY, ILDB_TEAM_CONFIG_KEY
from larpmanager.utils.publication.radar import RADAR_ENABLED_CONFIG, RADAR_RUN_CONFIG
from larpmanager.utils.registrations.signals import (
    apply_registration_post_save_updates,
    process_registration_event_change,
    reset_registration_ticket,
)
from larpmanager.utils.services.association import (
    apply_skin_features_to_association,
    auto_assign_association_permission_number,
    generate_association_encryption_key,
    prepare_association_skin_features,
)
from larpmanager.utils.services.character import (
    auto_assign_character_faction,
    count_distinct_text_links,
    reset_campaign_character_status,
    update_character_referenced_chars_background,
)
from larpmanager.utils.services.easyverein.calendar import queue_event_calendar, queue_run_calendar
from larpmanager.utils.services.easyverein.invoice import queue_registration_invoice
from larpmanager.utils.services.easyverein.login import EASYVEREIN_PROVIDER, get_claim_org
from larpmanager.utils.services.easyverein.member import (
    get_easyverein_claims,
    link_easyverein_member,
    unlink_easyverein_member,
)
from larpmanager.utils.services.event import (
    assign_previous_campaign_character,
    create_default_event_setup,
    inherit_previous_campaign_data,
    on_event_features_m2m_changed,
    prepare_campaign_event_data,
    update_run_plan_on_event_change,
)
from larpmanager.utils.services.experience import (
    _recalcuate_characters_experience_points,
    calculate_character_experience_points,
    on_ability_visible_characters_m2m_changed,
    on_experience_characters_m2m_changed,
    on_modifier_abilities_m2m_changed,
    on_rule_abilities_m2m_changed,
)
from larpmanager.utils.services.inventory import generate_base_inventories
from larpmanager.utils.services.miscellanea import auto_rotate_vertical_photos
from larpmanager.utils.services.writing import replace_character_names_before_save
from larpmanager.utils.users.member import create_member_profile_for_user, process_membership_status_updates

log = logging.getLogger(__name__)

# ruff: noqa: FBT001 (Do not check "Boolean-typed positional argument in function definition", as with created there are too many)
# ruff: noqa: ARG001 Unused function argument

RESET_WIDGETS_TYPES = (
    AccountingItem,
    AbilityExp,
    Casting,
    Character,
    DeliveryExp,
    Log,
    Membership,
    PaymentInvoice,
    Quest,
    QuestType,
    RefundRequest,
    Registration,
    RegistrationInstallment,
    RegistrationQuestion,
    RegistrationQuota,
    RegistrationTicket,
    Trait,
    WritingQuestion,
)


# Generic signal handlers (no specific sender)
@receiver(pre_save)
def pre_save_callback(sender: type, instance: object, *args: Any, **kwargs: Any) -> None:
    """Handle pre-save operations for all models."""
    # Cut over-long text values during bulk uploads, instead of failing on the database
    truncate_char_fields(instance)

    # Auto-assign sequential numbers for models with number/order fields
    # (skipped during bulk clones, which preserve the source numbering)
    if not is_clone_active():
        auto_assign_sequential_numbers(instance)

    # Update search fields for models that implement search functionality
    update_model_search_field(instance)

    # Assign uuid for models that has it
    auto_set_uuid(instance)

    # Assign media_token for models that has it
    auto_set_media_token(instance)

    if isinstance(instance, RESET_WIDGETS_TYPES):
        reset_widgets(instance)


@receiver(post_save)
def post_save_callback(sender: type, instance: object, created: bool, **kwargs: Any) -> None:
    """Handle post-save operations for all models."""
    debug_set_uuid(instance, created=created)

    # Delete files replaced by new uploads, now that the new ones are saved
    delete_replaced_media_files(instance)

    # Update text fields cache after model instance is saved
    update_text_fields_cache(instance)

    # Update cache for accounting items
    reset_accountingitem_cache(instance)

    if isinstance(instance, RESET_WIDGETS_TYPES):
        reset_widgets(instance)


def reset_accountingitem_cache(instance: Any) -> None:
    """Handle reset cache after accounting item saved."""
    if not isinstance(instance, AccountingItem):
        return

    run_id = getattr(instance, "run_id", None)
    if run_id and instance.member_id:
        refresh_member_accounting_cache(run_id, instance.member_id)


@receiver(post_save, sender=AbilityExp)
def post_save_ability_exp(sender: type, instance: AbilityExp, *args: Any, **kwargs: Any) -> None:
    """Update character experience when ability changes."""
    _recalcuate_characters_experience_points(instance)
    on_ability_saved(instance)


@receiver(pre_save, sender=AccountingItemCollection)
def pre_save_collection_gift(sender: type, instance: AccountingItemCollection, **kwargs: Any) -> None:
    """Send gift collection notification email before saving."""
    send_gift_collection_notification_email(instance)


@receiver(post_save, sender=AccountingItemCollection)
def post_save_accounting_item_collection(
    sender: type,
    instance: AccountingItemCollection,
    created: bool,
    **kwargs: Any,
) -> None:
    """Handle post-save signal for accounting item collection."""
    handle_accounting_item_collection_post_save(instance)


@receiver(post_save, sender=AccountingItemDiscount)
def post_save_discount_accounting_cache(
    sender: type, instance: AccountingItemDiscount, created: bool, **kwargs: Any
) -> None:
    """Update accounting caches when a discount is saved."""
    if is_clone_active():
        return

    # Process discount changes in accounting system
    registration = process_accounting_discount_post_save(instance)

    # Refresh member's accounting cache for the registration run
    if registration:
        refresh_member_accounting_cache(registration.run_id, registration.member_id)


@receiver(pre_save, sender=Discount)
def pre_save_discount(sender: type, instance: Discount, **kwargs: Any) -> None:
    """Remember the terms of the discount before save."""
    if is_clone_active():
        return
    store_discount_previous_terms(instance)


@receiver(post_save, sender=Discount)
def post_save_discount(sender: type, instance: Discount, created: bool, **kwargs: Any) -> None:
    """Recompute the registrations affected by the changes of a discount."""
    if is_clone_active():
        return
    process_discount_post_save(instance, created=created)


@receiver(m2m_changed, sender=Discount.runs.through)
def on_discount_runs_m2m_changed(
    sender: type, instance: Discount | Run, action: str, pk_set: set[int] | None, *, reverse: bool, **kwargs: Any
) -> None:
    """Recompute the registrations of the sessions added to, or removed from, an automatic discount."""
    if is_clone_active() or action not in ("post_add", "post_remove") or not pk_set:
        return
    if reverse:
        check_automatic_discounts_runs([instance.id], discounts=pk_set)
    else:
        check_automatic_discounts_runs(pk_set, discounts=[instance.id])


@receiver(pre_save, sender=AccountingItemDonation)
def pre_save_accounting_item_donation(
    sender: type, instance: AccountingItemDonation, *args: Any, **kwargs: Any
) -> None:
    """Send confirmation email to donor."""
    send_donation_confirmation_email(instance)


@receiver(pre_save, sender=AccountingItemExpense)
def pre_save_accounting_item_expense(sender: type, instance: AccountingItemExpense, **kwargs: Any) -> None:
    """Send approval email and remember the previous balance owner when expense is saved."""
    send_expense_approval_email(instance)
    store_previous_balance_owner(instance)


@receiver(post_save, sender=AccountingItemExpense)
def post_save_accounting_item_expense(
    sender: type,
    instance: AccountingItemExpense,
    created: bool,
    **kwargs: Any,
) -> None:
    """Send expense notification and update credit balance."""
    if created:
        send_expense_notification_email(instance)
    recompute_after_item_saved(instance)


@receiver(pre_save, sender=AccountingItemMembership)
def pre_save_accounting_item_membership(sender: type, instance: AccountingItem, *args: Any, **kwargs: Any) -> None:
    """Send payment notification email when membership accounting item is saved."""
    send_membership_payment_notification_email(instance)


@receiver(pre_save, sender=AccountingItemOther)
def pre_save_accounting_item_other(sender: type, instance: AccountingItemOther, **kwargs: Any) -> None:
    """Send token credit notification email when accounting item is saved."""
    if is_clone_active():
        return
    send_token_credit_notification_email(instance)
    store_previous_balance_owner(instance)


@receiver(post_save, sender=AccountingItemOther)
def post_save_other_accounting_cache(
    sender: type,
    instance: AccountingItemOther,
    created: bool,
    **kwargs: Any,
) -> None:
    """Update token credit and member accounting cache after OtherAccounting save."""
    if is_clone_active():
        return

    # Update token credit based on the OtherAccounting instance
    recompute_after_item_saved(instance)


@receiver(pre_save, sender=AccountingItemPayment)
def pre_save_accounting_item_payment(sender: type, instance: AccountingItemPayment, **kwargs: Any) -> None:
    """Send payment confirmation and handle pre-save operations."""
    if is_clone_active():
        return
    handle_accounting_item_payment_pre_save(instance)
    store_previous_balance_owner(instance)


@receiver(post_save, sender=AccountingItemPayment)
def post_save_payment_accounting_cache(
    sender: type, instance: AccountingItemPayment, created: bool, **kwargs: Any
) -> None:
    """Update accounting caches and process payment-related calculations after payment save."""
    if is_clone_active():
        return

    # Send confirmation payment
    send_payment_confirmation_email(instance)

    # Update the balances and the registrations affected
    recompute_after_item_saved(instance)

    # Update member accounting cache if payment has associated registration
    if instance.registration and instance.registration.run_id:
        refresh_member_accounting_cache(instance.registration.run_id, instance.member_id)

    # Calculate and update VAT information for the payment
    calculate_payment_vat(instance)


@receiver(pre_softdelete, sender=AssignmentTrait)
def pre_softdelete_assignment_trait(sender: type, instance: AssignmentTrait, **kwargs: Any) -> None:
    """Deactivate castings and remove PDFs when an assignment trait is soft deleted."""
    deactivate_castings_and_remove_pdfs(instance)


@receiver(post_save, sender=AssignmentTrait)
def post_save_assignment_trait(
    sender: type,
    instance: AssignmentTrait,
    created: bool,
    **kwargs: dict,
) -> None:
    """Handle post-save actions for AssignmentTrait instances.

    Clears caches, sends notification emails, and manages PDF cleanup.
    """
    # Clear cached data and generated media for the run
    clear_run_cache_and_media(instance.run_id)

    # Notify relevant users about trait assignment
    if created and instance.member:
        send_trait_assignment_email(instance)
        # Remove outdated PDF files if necessary
        cleanup_pdfs_on_trait_assignment(instance)

    # Recompute auto relationships for the character of this member
    if instance.member_id and instance.run_id:
        run_cache = get_run_basic_cache(instance.run_id)
        char_id = (
            get_event_elements(run_cache["event_id"], Character)
            .filter(player_id=instance.member_id, deleted__isnull=True)
            .values_list("id", flat=True)
            .first()
        )
        if char_id:
            update_character_referenced_chars_background(char_id)


@receiver(pre_save, sender=AssociationPermission)
def pre_save_association_permission(sender: type, instance: object, **kwargs: Any) -> None:
    """Auto-assign number to association permission before save."""
    auto_assign_association_permission_number(instance)


@receiver(post_save, sender=AssociationPermission)
def post_save_association_permission_index_permission(
    sender: type,
    instance: AssociationPermission,
    **kwargs: Any,
) -> None:
    """Clear caches when association permission is saved."""
    clear_index_permission_cache("association")
    clear_association_permission_cache(instance)


@receiver(post_save, sender=AssociationRole)
def post_save_association_role_reset(sender: type, instance: AssociationRole, **kwargs: Any) -> None:
    """Reset caches when an association role is saved."""
    # Clear association role cache
    remove_association_role_cache(instance.pk)

    # Reset event links for all members with this role
    for member in instance.members.all():
        reset_event_links(member.id, instance.association_id)

    # Refresh the cache to check executive role OTP
    if instance.number == 1:
        clear_widget_cache_association(instance.association_id)


def on_association_role_members_widget_cache_changed(sender: type, instance: Any, **kwargs: Any) -> None:
    """Clear the exe dashboard widget cache when executive-role (number 1) membership changes."""
    action = kwargs.get("action", "")
    if action not in ("post_add", "post_remove", "post_clear"):
        return

    # Forward: instance is the AssociationRole itself
    if isinstance(instance, AssociationRole):
        if instance.number == 1:
            clear_widget_cache_association(instance.association_id)
        return

    # Reverse: instance is a Member; pk_set holds the affected AssociationRole ids
    pk_set = kwargs.get("pk_set") or set()
    if not pk_set:
        return
    association_ids = (
        AssociationRole.objects.filter(pk__in=pk_set, number=1).values_list("association_id", flat=True).distinct()
    )
    for association_id in association_ids:
        clear_widget_cache_association(association_id)


@receiver(post_save, sender=AssociationText)
def post_save_association_text(sender: type, instance: object, created: bool, **kwargs: Any) -> None:
    """Update association text cache after save."""
    update_association_text_cache_on_save(instance)


@receiver(post_save, sender=AssociationTranslation)
def post_save_association_translation(sender: type, instance: object, created: bool, **kwargs: Any) -> None:
    """Clear cache when association translation is saved."""
    clear_association_translation_cache(instance.association_id, instance.language)


@receiver(pre_save, sender=Association)
def pre_save_association_set_skin_features(sender: type, instance: Association, **kwargs: Any) -> None:
    """Prepare association skin features and encryption key, and reset widgets on timezone change."""
    prepare_association_skin_features(instance)
    generate_association_encryption_key(instance)
    on_association_pre_save_timezone_reset_widgets(instance)


@receiver(post_save, sender=Association)
def post_save_association_reset_lm_home(sender: type, instance: object, **kwargs: Any) -> None:
    """Reset caches and apply features when an association is saved."""
    # Clear global home cache
    clear_larpmanager_home_cache()

    # Apply skin features to the association
    apply_skin_features_to_association(instance)

    # Clear association-specific cache
    clear_association_cache(instance.slug)
    reset_association_basic_cache(instance.id)

    # Reset features cache for this association
    on_association_post_save_reset_features_cache(instance)

    # Add main_mail to newsletter if set
    if instance.main_mail:
        LarpManagerNewsletter.objects.get_or_create(
            email=instance.main_mail.lower(),
            defaults={"status": NewsletterStatus.ACTIVE},
        )


@receiver(post_save, sender=AssociationConfig)
def post_save_reset_association_config(sender: type, instance: object, **kwargs: Any) -> None:
    """Clear association config cache after save, refresh dependent dashboard actions, publish on Radar opt-in."""
    reset_association_configs(instance.association_id)

    if instance.name in (ILDB_CONFIG_KEY, ILDB_TEAM_CONFIG_KEY, RADAR_ENABLED_CONFIG):
        clear_widget_cache_association(instance.association_id)

    if instance.name == RADAR_ENABLED_CONFIG and instance.value == "True":
        publish_association_radar(instance.association_id)


@receiver(pre_save, sender=AssociationSkin)
def pre_save_association_skin_clear_old_domain(sender: type, instance: AssociationSkin, **kwargs: Any) -> None:
    """Clear skin cache of the previous domain when it changes."""
    on_association_skin_pre_save_clear_old_domain(instance)


@receiver(post_save, sender=AssociationSkin)
def post_save_association_skin_reset_cache(sender: type, instance: AssociationSkin, **kwargs: Any) -> None:
    """Clear skin cache when association is saved."""
    clear_skin_cache(instance.domain)
    clear_multi_organization_home_cache()
    for association_id in instance.association_set.values_list("id", flat=True):
        reset_association_basic_cache(association_id)


@receiver(post_save, sender=LarpManagerDemoType)
def post_save_demo_type_reset_association_cache(sender: type, instance: LarpManagerDemoType, **kwargs: Any) -> None:
    """Clear cache of every association cloned from this demo type.

    The association cache snapshots demo_type name/allowed lists at clone time
    (see init_cache_association), so editing the demo type here would otherwise
    leave already-cloned demo instances showing stale data until the 1-day TTL expires.
    """
    for association_slug in Association.objects.filter(demo_type=instance).values_list("slug", flat=True):
        clear_association_cache(association_slug)


@receiver(pre_save, sender=Character)
def pre_save_character_update_status(sender: type, instance: Character, **kwargs: Any) -> None:
    """Update character status and cache before saving."""
    if is_clone_active():
        return

    # Send email notification for character status changes
    send_character_status_update_email(instance)

    # Replace character name placeholders in related fields
    replace_character_names_before_save(instance)

    # Update cached character data
    on_character_pre_save_update_cache(instance)


@receiver(post_save, sender=Character, dispatch_uid="post_character_update_px_v1")
def post_character_update_exp(sender: type, instance: Character, *args: Any, **kwargs: Any) -> None:
    """Calculate experience points for character after update."""
    if instance.deleted or is_clone_active() or is_experience_recalc_deferred():
        return
    calculate_character_experience_points(instance)


@receiver(post_save, sender=Character)
def post_save_character(sender: type, instance: Character, created: bool, **kwargs: Any) -> None:
    """Handle post-save operations for Character model instances.

    This signal handler performs several maintenance tasks after a Character
    instance is saved, including PDF cleanup, cache updates, and relationship
    refreshes to maintain data consistency across the application.
    """
    if is_clone_active():
        return

    # Clean up any outdated PDF files associated with this character
    cleanup_character_pdfs_on_save(instance)

    # Update registration-related cache entries for this character
    on_character_update_registration_cache(instance)

    # Refresh the character's own relationship cache
    refresh_character_relationships_background(instance.id)

    # Update relationship caches for all characters that have this character as a target
    for rel in Relationship.objects.filter(target=instance):
        refresh_character_relationships_background(rel.source_id)

    # Update all other character-related caches (experience, abilities, etc.)
    refresh_character_related_caches(instance)

    # Save count of distinct #number references in text as CharacterConfig
    text_links_count = count_distinct_text_links(instance.text or "")
    CharacterConfig.objects.update_or_create(
        character=instance,
        name="text_links",
        defaults={"value": str(text_links_count)},
    )

    # Update visible factions
    update_visible_factions(instance.event_id)

    # Auto-assign character to a matching faction if it has no primary faction yet
    auto_assign_character_faction(instance)

    # Create a personal inventory for newly created characters
    generate_base_inventories(instance)

    # Refresh ability caches that show this character in their character_rels
    on_character_saved(instance.id, instance.event_id)

    # Recompute auto relationships (referenced characters) for this character
    update_character_referenced_chars_background(instance.id)


@receiver(post_softdelete, sender=Character)
def post_softdelete_character_reset_rels(sender: type, instance: Character, **kwargs: Any) -> None:
    """Clear event and relationship caches when a character is soft deleted."""
    if is_clone_active():
        return
    clear_event_cache_all_runs(instance.event_id)
    clear_event_relationships_cache(instance.event_id)


@receiver(post_save, sender=CharacterConfig)
def post_save_reset_character_config(sender: type, instance: Any, **kwargs: Any) -> None:
    """Reset character configuration cache after save."""
    reset_character_configs(instance.character_id)


@receiver(pre_save, sender=ChatMessage)
def pre_save_notify_chat_message(sender: type[ChatMessage], instance: ChatMessage, **kwargs: Any) -> None:
    """Notify users via email when a new chat message is created."""
    send_chat_message_notification_email(instance)


@receiver(pre_save, sender=Collection)
def pre_save_collection(sender: type, instance: Any, **kwargs: Any) -> None:
    """Pre-save signal handler for collection instances."""
    handle_collection_pre_save(instance)
    process_collection_status_change(instance)


@receiver(post_save, sender=Collection)
def post_save_collection_activation_email(
    sender: type,
    instance: Collection,
    created: bool,
    **kwargs: Any,
) -> None:
    """Send collection activation email after save signal."""
    if created:
        send_collection_activation_email(instance)


@receiver(post_save, sender=DeliveryExp)
def post_save_delivery_exp(
    sender: type,
    instance: DeliveryExp,
    *args: Any,
    **kwargs: Any,
) -> None:
    """Refresh delivery characters after save signal."""
    _recalcuate_characters_experience_points(instance)
    refresh_delivery_relationships(instance)


@receiver(post_save, sender=Inventory)
def create_pools_for_inventory(sender: type, instance: Inventory, created: bool, **kwargs: Any) -> None:
    """Create pool balances for newly created character inventories based on event pool types."""
    if created:
        for pool_type in PoolType.objects.filter(event_id=instance.event_id):
            PoolBalance.objects.create(
                inventory=instance,
                event_id=instance.event_id,
                number=1,
                name=pool_type.name,
                pool_type=pool_type,
                amount=0,
            )


def _is_field_changing(instance: Any, field_name: str, update_fields: Any) -> bool:
    """Check if saving the instance changes the stored value of a field; never true for new instances."""
    if not instance.pk or (update_fields is not None and field_name not in update_fields):
        return False
    stored = type(instance).objects.filter(pk=instance.pk).values_list(field_name, flat=True)
    return any(value != getattr(instance, field_name) for value in stored)


@receiver(pre_save, sender=Event)
def pre_save_event(sender: type, instance: Event, **kwargs: Any) -> None:
    """Invalidate cache and prepare campaign data before saving an Event."""
    if is_clone_active():
        return
    on_event_pre_save_invalidate_cache(instance)
    prepare_campaign_event_data(instance)


@receiver(post_save, sender=Event)
def post_save_event_update(sender: type, instance: Event, **kwargs: Any) -> None:
    """Handle post-save operations for Event model instances.

    This function is triggered after an Event instance is saved and performs
    various cache invalidation and setup operations to maintain data consistency.

    Args:
        sender: The model class that sent the signal
        instance: The Event instance that was saved
        **kwargs: Additional keyword arguments from the signal

    Returns:
        None

    """
    # Skip auto setup and cache churn during bulk clones (runs/tickets are cloned explicitly)
    if is_clone_active():
        return

    # Clear event-related caches to ensure fresh data
    reset_event_basic_cache(instance.id)
    clear_multi_organization_home_cache()
    clear_event_cache_all_runs(instance.id)
    clear_event_features_cache(instance.id)

    # Clear run and registration related caches
    clear_run_event_links_cache(instance.id)

    # Clear registration counts and basic-info for all associated runs
    for run_id in get_event_run_ids(instance.id):
        clear_registration_counts_cache(run_id)
        reset_run_basic_cache(run_id)

    # Name and visibility of the sessions in the EasyVerein calendar follow the event
    queue_event_calendar(instance)

    # Reset configuration cache and create default setup
    on_event_post_save_reset_config_cache(instance)

    # Default event setup
    create_default_event_setup(instance)

    # Campaign events may inherit roles and appearance of the previous event
    inherit_previous_campaign_data(instance)

    # The dashboard actions depend on the event visibility
    clear_widget_cache_association(instance.association_id)

    # Schedule event publication (skip if being soft-deleted)
    if instance.deleted is None:
        publish_event(instance.id)


@receiver(events_detached, sender=Event)
def on_events_detached(sender: type, event_ids: list[int], **kwargs: Any) -> None:
    """Clear caches of events detached from a deleted parent."""
    for event_id in event_ids:
        reset_event_basic_cache(event_id)
        clear_event_cache_all_runs(event_id)


@receiver(post_save, sender=EmailSuppression)
def post_save_email_suppression(sender: type, instance: EmailSuppression, **kwargs: Any) -> None:
    """Drop the cached suppression flag when a row is edited, added or soft deleted.

    A soft delete goes through save(), so this also covers the deletion done
    from the admin; a hard delete is caught by the post_delete receiver.
    """
    reset_suppression_cache(instance.email)


@receiver(post_delete, sender=EmailSuppression)
def post_delete_email_suppression(sender: type, instance: EmailSuppression, **kwargs: Any) -> None:
    """Drop the cached suppression flag when a row is deleted for good."""
    reset_suppression_cache(instance.email)


@receiver(post_save, sender=SystemExp)
def post_save_system_exp(sender: type, instance: Any, **kwargs: Any) -> None:
    """Clear experience systems cache after save."""
    clear_event_exp_systems_cache(instance.event_id)


@receiver(post_save, sender=CallExp)
def post_save_call_exp(sender: type, instance: Any, **kwargs: Any) -> None:
    """Clear experience calls cache after save."""
    clear_event_exp_calls_cache(instance.event_id)


@receiver(post_save, sender=ExclusiveExp)
def post_save_exclusive_exp(sender: type, instance: Any, **kwargs: Any) -> None:
    """Clear experience exclusive groups cache after save."""
    clear_event_exp_exclusives_cache(instance.event_id)


@receiver(post_save, sender=EventButton)
def post_save_event_button(sender: type, instance: object, created: bool, **kwargs: Any) -> None:
    """Clear event button cache after save."""
    clear_event_button_cache(instance.event_id)
    reset_cache_config_run_ids(get_event_run_ids(instance.event_id))


@receiver(post_save, sender=EventConfig)
def post_save_reset_event_config(sender: type, instance: Any, **kwargs: Any) -> None:
    """Reset event configuration cache after model save, including child events of a campaign."""
    reset_event_configs(instance.event_id)
    # some features are derived from configs, so the features cache must be rebuilt too
    clear_event_features_cache(instance.event_id)
    reset_cache_config_run_ids(get_event_run_ids(instance.event_id))

    # child events inherit the parent configs, so their caches must be reset too
    for child in Event.objects.filter(parent_id=instance.event_id):
        reset_event_configs(child.id)
        clear_event_features_cache(child.id)
        reset_cache_config_run_ids(get_event_run_ids(child.id))

    # If a publication config has been changed, trigger event publication
    if instance.name.startswith("pub_"):
        publish_event(instance.event_id)

    # The per-tag relationship stats are only built while the config is on, so they must be rebuilt
    if instance.name == "writing_relationship_tags":
        clear_event_relationships_cache(instance.event_id)

    # The amounts deducted depend on what the percentage discounts apply to
    if instance.name == "discount_percentage_options" and not is_clone_active():
        for event_id in [
            instance.event_id,
            *Event.objects.filter(parent_id=instance.event_id).values_list("id", flat=True),
        ]:
            check_registration_events(event_id)


@receiver(pre_save, sender=EventPermission)
def pre_save_event_permission(sender: type, instance: EventPermission, **kwargs: Any) -> None:
    """Auto-assign permission number before saving EventPermission."""
    auto_assign_event_permission_number(instance)


@receiver(post_save, sender=EventPermission)
def post_save_event_permission_reset(sender: type, instance: EventPermission, **kwargs: Any) -> None:
    """Reset caches when EventPermission is saved."""
    clear_event_permission_cache(instance)
    clear_index_permission_cache("event")


@receiver(post_save, sender=EventRole)
def post_save_event_role_reset(sender: type, instance: EventRole, **kwargs: Any) -> None:
    """Reset caches when an EventRole is saved."""
    # Clear the event role cache for this specific instance
    remove_event_role_cache(instance.pk)

    # Reset event links cache for all members assigned to this role
    association_id = get_event_association_id(instance.event_id)
    for member in instance.members.all():
        reset_event_links(member.id, association_id)

    # Schedule publication crew sync (soft deletes are handled by post_softdelete)
    if instance.deleted is None:
        publish_event_role(instance.id)

    # Refresh the cache to check organizer's role OTP
    if instance.number == 1:
        clear_widget_cache_for_event(instance.event_id)
        clear_widget_cache_association(association_id)


@receiver(post_softdelete, sender=EventRole)
def post_softdelete_event_role_reset(sender: type, instance: EventRole, **kwargs: Any) -> None:
    """Rebuild the published crew list after an event role is soft deleted."""
    publish_event_role(instance.id)


def on_event_role_members_widget_cache_changed(sender: type, instance: Any, **kwargs: Any) -> None:
    """Clear the orga/exe dashboard widget caches when organizer-role (number 1) membership changes."""
    action = kwargs.get("action", "")
    if action not in ("post_add", "post_remove", "post_clear"):
        return

    # Forward: instance is the EventRole itself
    if isinstance(instance, EventRole):
        if instance.number == 1:
            clear_widget_cache_for_event(instance.event_id)
            clear_widget_cache_association(get_event_association_id(instance.event_id))
        return

    # Reverse: instance is a Member; pk_set holds the affected EventRole ids
    pk_set = kwargs.get("pk_set") or set()
    if not pk_set:
        return
    event_ids = EventRole.objects.filter(pk__in=pk_set, number=1).values_list("event_id", flat=True).distinct()
    for event_id in event_ids:
        clear_widget_cache_for_event(event_id)
        clear_widget_cache_association(get_event_association_id(event_id))


def _clear_otp_widget_cache_for_user(user_id: int) -> None:
    """Clear exe/orga widget caches for every association/event where this user holds a number=1 role."""
    association_ids = (
        AssociationRole.objects.filter(members__user_id=user_id, number=1)
        .values_list("association_id", flat=True)
        .distinct()
    )
    for association_id in association_ids:
        clear_widget_cache_association(association_id)

    event_ids = (
        EventRole.objects.filter(members__user_id=user_id, number=1).values_list("event_id", flat=True).distinct()
    )
    for event_id in event_ids:
        clear_widget_cache_for_event(event_id)
        clear_widget_cache_association(get_event_association_id(event_id))


@receiver([post_save, post_delete], sender=TOTPDevice)
@receiver([post_save, post_delete], sender=StaticDevice)
def otp_device_presence_cache(sender: type, instance: TOTPDevice | StaticDevice, **kwargs: Any) -> None:
    """Update the cached OTP device presence of the device's user, once the change is visible to other requests."""
    user_id = instance.user_id
    transaction.on_commit(lambda: refresh_otp_device_cache(user_id))


allauth_user_logged_in.connect(on_social_login, dispatch_uid="second_factor_social_login")
pre_social_login.connect(refuse_social_connect, dispatch_uid="second_factor_social_connect")


@receiver(social_account_added)
def sync_connected_easyverein(sender: type, request: Any, sociallogin: Any, **kwargs: Any) -> None:
    """Synchronize the member as soon as an EasyVerein account is connected to their user."""
    MySocialAccountAdapter.sync_easyverein(request, sociallogin.user, sociallogin)


@receiver(post_delete, sender=SocialAccount)
def unlink_removed_easyverein(sender: type, instance: SocialAccount, **kwargs: Any) -> None:
    """Forget the EasyVerein data of the member when its account is removed, by the user or by an administrator.

    If the user has another EasyVerein account, the member is linked to that one.
    """
    if instance.provider != EASYVEREIN_PROVIDER:
        return
    member_id = Member.objects.filter(user_id=instance.user_id).values_list("id", flat=True).first()
    if not member_id or not unlink_easyverein_member(member_id, instance.uid):
        return
    other = (
        SocialAccount.objects.filter(user_id=instance.user_id, provider=EASYVEREIN_PROVIDER)
        .order_by("-last_login")
        .first()
    )
    org = get_claim_org(get_easyverein_claims(other.extra_data)) if other else ""
    if org:
        link_easyverein_member(member_id, other.uid, org)


@receiver(post_save, sender=TOTPDevice)
def post_save_totp_device_widget_cache(sender: type, instance: TOTPDevice, **kwargs: Any) -> None:
    """Clear OTP-status widget caches for the roles the device's user holds."""
    _clear_otp_widget_cache_for_user(instance.user_id)


@receiver(post_delete, sender=TOTPDevice)
def post_delete_totp_device_widget_cache(sender: type, instance: TOTPDevice, **kwargs: Any) -> None:
    """Clear OTP-status widget caches for the roles the device's user held."""
    _clear_otp_widget_cache_for_user(instance.user_id)


@receiver(post_save, sender=EventText)
def post_save_event_text(sender: type, instance: EventText, created: bool, **kwargs: Any) -> None:
    """Update cache when EventText is saved."""
    update_event_text_cache_on_save(instance)


@receiver(pre_save, sender=Faction)
def pre_save_faction(sender: type, instance: Faction, *args: Any, **kwargs: Any) -> None:
    """Signal handler that updates faction before saving."""
    if is_clone_active():
        return
    replace_character_names(instance)
    on_faction_pre_save_update_cache(instance)
    if instance.pk:
        try:
            instance.pre_save_faction_text = Faction.objects.values_list("text", flat=True).get(pk=instance.pk)
        except Faction.DoesNotExist:
            instance.pre_save_faction_text = None
    else:
        instance.pre_save_faction_text = None


@receiver(post_save, sender=Faction)
def post_save_faction_reset_rels(sender: type, instance: Faction, **kwargs: Any) -> None:
    """Reset faction relationships and update character caches after faction save.

    Args:
        sender: The model class that sent the signal
        instance: The faction instance that was saved
        **kwargs: Additional keyword arguments from the signal

    """
    if is_clone_active():
        return

    # Update faction cache for event relationships
    refresh_event_faction_relationships_background(instance.id)

    # Update cache for all characters belonging to this faction;
    # only recompute auto-rels if faction text changed (it feeds _collect_sources_map)
    text_changed = getattr(instance, "pre_save_faction_text", None) != instance.text
    for char in instance.characters.all():
        refresh_character_relationships_background(char.id)
        if text_changed:
            update_character_referenced_chars_background(char.id)

    # Clean up faction PDFs after save operation
    cleanup_faction_pdfs_on_save(instance)

    # Update visible factions config
    update_visible_factions(instance.event_id)


@receiver(post_softdelete, sender=Faction)
def post_softdelete_faction_reset_rels(sender: type, instance: Faction, **kwargs: Any) -> None:
    """Clear event cache and drop a soft deleted faction from the relationship cache."""
    if is_clone_active():
        return
    clear_event_cache_all_runs(instance.event_id)
    remove_item_from_cache_section(instance.event_id, "factions", instance.id)


@receiver(post_save, sender=Feature)
def post_save_feature_index_permission(sender: type, instance: object, **kwargs: dict) -> None:
    """Clear permission and feature caches after feature/permission save."""
    clear_index_permission_cache("event")
    clear_index_permission_cache("association")
    reset_features_cache()


@receiver(post_save, sender=FeatureModule)
def post_save_feature_module_index_permission(sender: type, instance: object, **kwargs: object) -> None:
    """Clear cached permissions and features after feature/module/permission changes."""
    # Clear cached index permissions for event and organization contexts
    clear_index_permission_cache("event")
    clear_index_permission_cache("association")

    # Invalidate the global features cache
    reset_features_cache()


@receiver(post_save, sender=Handout)
def post_save_handout(sender: type, instance: Any, **kwargs: Any) -> None:
    """Clean up handout PDFs after save."""
    cleanup_handout_pdfs_after_save(instance)


@receiver(post_save, sender=HandoutTemplate)
def post_save_handout_template(sender: type, instance: Any, **kwargs: Any) -> None:
    """Clean up handout template PDFs after save."""
    cleanup_handout_template_pdfs_after_save(instance)


@receiver(pre_save, sender=HelpQuestion)
def pre_save_notify_help_question(sender: type, instance: Any, **kwargs: Any) -> None:
    """Notify about help question before saving."""
    send_help_question_notification_email(instance)


@receiver(pre_save, sender=LarpManagerFaq)
def pre_save_larp_manager_faq(sender: type, instance: LarpManagerFaq, *args: Any, **kwargs: Any) -> None:
    """Signal handler that auto-assigns sequential FAQ numbers before saving."""
    auto_assign_faq_sequential_number(instance)


@receiver(post_save, sender=LarpManagerGuide)
def post_save_reset_guides_cache(sender: type, instance: object, **kwargs: dict) -> None:
    """Signal handler to reset guides cache when guide content changes."""
    reset_guides_cache()


@receiver(post_save, sender=LarpManagerBlog)
def post_save_clear_blog_cache(sender: type, instance: LarpManagerBlog, **kwargs: dict) -> None:
    """Clear blog content cache when blog is updated."""
    clear_blog_cache(instance.id)


@receiver(post_save, sender=LarpManagerTicket)
def save_larpmanager_ticket(sender: type, instance: LarpManagerTicket, created: bool, **kwargs: Any) -> None:
    """Send email notification when a support ticket is saved."""
    send_support_ticket_email(instance)


@receiver(pre_save, sender=LarpManagerTutorial)
def pre_save_larp_manager_tutorial(sender: type, instance: object, *args: Any, **kwargs: Any) -> None:
    """Generate URL slug for tutorial instance before saving."""
    generate_tutorial_url_slug(instance)


@receiver(post_save, sender=LarpManagerTutorial)
def post_save_reset_tutorials_cache(sender: type, instance: Any, **kwargs: Any) -> None:
    """Django signal handler that clears the tutorials cache when a related model is saved."""
    reset_tutorials_cache()


@receiver(post_save, sender=LarpManagerHighlight)
def post_save_reset_lm_home_cache_highlight(sender: type, instance: object, **kwargs: dict) -> None:
    """Signal handler to reset home cache when highlight content changes."""
    clear_larpmanager_home_cache()


@receiver(post_save, sender=LarpManagerFaq)
def post_save_reset_lm_home_cache_faq(sender: type, instance: object, **kwargs: dict) -> None:
    """Signal handler to reset home cache when FAQ content changes."""
    clear_larpmanager_home_cache()


@receiver(post_save, sender=LarpManagerPartner)
def post_save_reset_lm_home_cache_partner(sender: type, instance: object, **kwargs: dict) -> None:
    """Signal handler to reset home cache when partner content changes."""
    clear_larpmanager_home_cache()


@receiver(post_save, sender=LarpManagerCollaborator)
def post_save_reset_lm_collaborators_cache(sender: type, instance: object, **kwargs: dict) -> None:
    """Signal handler to reset collaborators cache when collaborator content changes."""
    clear_larpmanager_collaborators_cache()


@receiver(post_save, sender=LarpManagerText)
def post_save_reset_lm_texts_cache(sender: type, instance: LarpManagerText, **kwargs: dict) -> None:
    """Signal handler to reset texts cache when text content changes."""
    clear_larpmanager_texts_cache()


@receiver(pre_save, sender=Member)
def pre_save_member(sender: type, instance: Member, **kwargs: Any) -> None:
    """Remember if the birth date is changing, as the age discounts depend on it."""
    instance._birth_date_changed = _is_field_changing(instance, "birth_date", kwargs.get("update_fields"))  # noqa: SLF001


@receiver(post_save, sender=Member)
def post_save_member_reset(sender: type, instance: Member, **kwargs: dict) -> None:
    """Update cached event character data, and the age discounts, when member changes."""
    update_member_event_character_cache(instance)
    if getattr(instance, "_birth_date_changed", False) and not is_clone_active():
        check_automatic_discounts_member(instance.id)


@receiver(post_save, sender=MemberConfig)
def post_save_reset_member_config(sender: type, instance: Any, **kwargs: Any) -> None:
    """Reset member configuration cache after save."""
    reset_member_configs(instance.member_id)


@receiver(pre_save, sender=Membership)
def pre_save_membership(sender: type, instance: Membership, **kwargs: Any) -> None:
    """Process membership status updates before save."""
    if is_clone_active():
        return
    process_membership_status_updates(instance)


@receiver(post_save, sender=ModifierExp)
def post_save_modifier_exp(sender: type, instance: object, *args: Any, **kwargs: Any) -> None:
    """Update character experience when a modifier is saved."""
    _recalcuate_characters_experience_points(instance)
    refresh_modifier_relationships(instance)


@receiver(pre_save, sender=PaymentInvoice)
def pre_save_payment_invoice(sender: type[PaymentInvoice], instance: PaymentInvoice, **kwargs: Any) -> None:
    """Process payment invoice status changes before saving."""
    if is_clone_active():
        return
    process_payment_invoice_status_change(instance)


@receiver(pre_softdelete, sender=PaymentInvoice)
def pre_softdelete_payment_invoice_membership_config(
    sender: type[PaymentInvoice], instance: PaymentInvoice, **kwargs: Any
) -> None:
    """Release the membership fee reservation when an invoice is soft deleted."""
    cleanup_membership_fee_reservation(instance)


@receiver(post_save, sender=PlayerRelationship)
def post_save_player_relationship(sender: type, instance: Any, **kwargs: Any) -> None:
    """Clean up relationship PDFs after save."""
    cleanup_relationship_pdfs_after_save(instance)


@receiver(pre_save, sender=Plot)
def pre_save_plot(sender: type, instance: object, *args: Any, **kwargs: Any) -> None:
    """Replace character names in plot instance before saving."""
    replace_character_names(instance)


@receiver(post_save, sender=Plot)
def post_save_plot_reset_rels(sender: type, instance: Plot, **kwargs: Any) -> None:
    """Update plot and character relationship caches after plot save."""
    if is_clone_active():
        return

    # Update plot cache
    refresh_event_plot_relationships_background(instance.id)

    # Update cache for all characters in this plot
    for char_rel in instance.get_plot_characters():
        refresh_character_relationships_background(char_rel.character_id)


@receiver(post_softdelete, sender=Plot)
def post_softdelete_plot_reset_rels(sender: type, instance: Plot, **kwargs: Any) -> None:
    """Clear caches and drop a soft deleted plot from the event relationship cache."""
    if is_clone_active():
        return
    remove_item_from_cache_section(instance.event_id, "plots", instance.id)


@receiver(post_save, sender=PlotCharacterRel)
def post_save_plot_character_rel_refs(sender: type, instance: PlotCharacterRel, **kwargs: Any) -> None:
    """Recompute auto relationships when a plot-character relation changes."""
    if is_clone_active():
        return
    if instance.plot_id:
        refresh_event_plot_relationships_background(instance.plot_id)
        mark_plot_character_rel_dirty(instance.plot_id, instance.character_id)
    if instance.character_id:
        update_character_referenced_chars_background(instance.character_id)


@receiver(pre_save, sender=PreRegistration)
def pre_save_pre_registration(sender: type, instance: Any, **kwargs: Any) -> None:
    """Send confirmation email for the pre-registration."""
    send_pre_registration_confirmation_email(instance)


@receiver(pre_save, sender=Prologue)
def pre_save_prologue(sender: type, instance: object, *args: Any, **kwargs: Any) -> None:
    """Replace character names in prologue before saving."""
    replace_character_names(instance)


@receiver(post_save, sender=Prologue)
def post_save_prologue_reset_rels(sender: type, instance: Prologue, **kwargs: Any) -> None:
    """Reset relationship cache for prologue and associated characters."""
    if is_clone_active():
        return

    # Update prologue cache
    refresh_event_prologue_relationships_background(instance.id)

    # Update cache for all characters in this prologue
    for char in instance.characters.all():
        refresh_character_relationships_background(char.id)


@receiver(post_softdelete, sender=Prologue)
def post_softdelete_prologue_reset_rels(sender: type, instance: Prologue, **kwargs: Any) -> None:
    """Clear caches and drop a soft deleted prologue from the event relationship cache."""
    if is_clone_active():
        return
    remove_item_from_cache_section(instance.event_id, "prologues", instance.id)


@receiver(pre_save, sender=Quest)
def pre_save_quest_reset(sender: type, instance: Any, **kwargs: Any) -> None:
    """Update cache before saving quest instance."""
    on_quest_pre_save_update_cache(instance)


@receiver(post_save, sender=Quest)
def post_save_quest_reset_rels(sender: type, instance: Quest, **kwargs: Any) -> None:
    """Update quest and questtype cache relationships after quest save."""
    # Update quest cache
    refresh_event_quest_relationships_background(instance.id)

    # Update questtype cache if quest has a type
    if instance.typ:
        refresh_event_questtype_relationships_background(instance.typ_id)


@receiver(post_softdelete, sender=Quest)
def post_softdelete_quest_reset_rels(sender: type, instance: Quest, **kwargs: Any) -> None:
    """Clear caches and drop a soft deleted quest from the event relationship cache."""
    if is_clone_active():
        return
    clear_event_cache_all_runs(instance.event_id)
    remove_item_from_cache_section(instance.event_id, "quests", instance.id)


@receiver(pre_save, sender=QuestType)
def pre_save_questtype_reset(sender: type, instance: QuestType, **kwargs: dict) -> None:
    """Signal handler that updates cache when a quest type is modified."""
    on_quest_type_pre_save_update_cache(instance)


@receiver(post_save, sender=QuestType)
def post_save_questtype_reset_rels(
    sender: type,
    instance: QuestType,
    **kwargs: Any,
) -> None:
    """Reset quest type and related quest caches after save."""
    # Update questtype cache
    refresh_event_questtype_relationships_background(instance.id)

    # Update cache for all quests of this type
    for quest in instance.quests.all():
        refresh_event_quest_relationships_background(quest.id)


@receiver(post_softdelete, sender=QuestType)
def post_softdelete_questtype_reset_rels(sender: type, instance: QuestType, **kwargs: Any) -> None:
    """Clear caches and drop a soft deleted quest type from the event relationship cache."""
    if is_clone_active():
        return
    clear_event_cache_all_runs(instance.event_id)
    remove_item_from_cache_section(instance.event_id, "questtypes", instance.id)


@receiver(pre_save, sender=RefundRequest)
def pre_save_refund_request(sender: type, instance: Any, **kwargs: Any) -> None:
    """Process refund request status changes before saving."""
    process_refund_request_status_change(instance)


@receiver(pre_save, sender=Registration)
def pre_save_registration_switch_event(sender: type, instance: Registration, **kwargs: Any) -> None:
    """Handle registration updates when switching events."""
    if is_clone_active():
        return

    # Process event change logic
    process_registration_event_change(instance)

    # Send cancellation notification if needed
    send_registration_cancellation_email(instance)

    # Execute pre-save registration processing
    process_registration_pre_save(instance)


@receiver(post_save, sender=Registration)
def post_save_registration_cache(sender: type, instance: Registration, created: bool, **kwargs: Any) -> None:
    """Handle post-save operations for Registration instances.

    This signal handler performs various cache updates and business logic
    operations after a Registration instance is saved to the database.

    Args:
        sender: The model class that sent the signal
        instance: The Registration instance that was saved
        created: True if this is a new instance, False if updated
        **kwargs: Additional keyword arguments from the signal

    Returns:
        None

    """
    # Skip emails and accounting recompute during bulk clones (values are copied verbatim)
    if is_clone_active():
        return

    # Signup requests awaiting approval have no ticket/characters yet: skip
    if instance.pending:
        return

    # Assign character from previous campaign if applicable
    if not instance.deleted:
        assign_previous_campaign_character(instance)

    # Process ticket options, accounting, and caches shared with other registration-save paths
    apply_registration_post_save_updates(instance)


@receiver(character_registration_updated)
def on_character_registration_updated(sender: type, registration: Registration, **kwargs: Any) -> None:
    """Apply registration post-save updates triggered by a related character change."""
    apply_registration_post_save_updates(registration)


@receiver(pre_softdelete, sender=Registration)
def pre_softdelete_registration(sender: type, instance: Registration, **kwargs: Any) -> None:
    """Send email notification before a registration is soft deleted."""
    if is_clone_active():
        return
    if getattr(instance, "skip_deletion_email", False):
        return
    if instance.pending:
        send_registration_request_rejected_email(instance)
        return
    send_registration_deletion_email(instance)


@receiver(post_softdelete, sender=Registration)
def post_softdelete_registration_publication(sender: type, instance: Registration, **kwargs: Any) -> None:
    """Sync published data after a registration is soft deleted (run needed, the row is gone from queries)."""
    if is_clone_active():
        return

    publish_registration(instance.id, instance.run_id)

    # Cancel the EasyVerein invoice
    queue_registration_invoice(instance)


@receiver(post_softdelete, sender=Registration)
def post_softdelete_registration_discounts(sender: type, instance: Registration, **kwargs: Any) -> None:
    """Remove the automatic discounts of a registration after it is soft deleted."""
    if is_clone_active():
        return

    process_registration_deleted_discounts(instance)


@receiver(post_save, sender=RegistrationCharacterRel)
def post_save_registration_character_rel_savereg(
    sender: type,
    instance: RegistrationCharacterRel,
    created: bool,
    **kwargs: Any,
) -> None:
    """Reset character cache and send assignment email notification."""
    if is_clone_active():
        return

    reset_character_registration_cache(instance)

    # Clear deadline widget cache (casting requirements)
    reset_widgets(instance.registration)

    # Auto-assign player if character creation is active and character has no player
    features = get_event_features(instance.character.event_id)
    character_changed = False
    if "user_character" in features and not instance.character.player:
        instance.character.player = instance.registration.member
        character_changed = True

    # Send approved campaign characters back to revision, if configured
    if created and reset_campaign_character_status(instance):
        character_changed = True

    if character_changed:
        instance.character.save()

    if created:
        send_character_assignment_email(instance)

    # The character got a spot: notify again if it is blocked in the future
    if not instance.deleted:
        clear_character_full_options_notified(instance.character_id, instance.registration.run_id)

    # Schedule publication cast sync
    publish_registration(instance.registration_id)


@receiver(post_save, sender=RegistrationSection)
def post_save_registration_section(sender: type, instance: RegistrationSection, **kwargs: dict) -> None:
    """Process registration section post-save signal."""
    clear_registration_questions_cache(instance.event_id)


@receiver(pre_save, sender=RegistrationQuestion)
def pre_save_registration_question(sender: type, instance: RegistrationQuestion, **kwargs: dict) -> None:
    """Remember the unit price and maximum quantity charged by the question before save."""
    if is_clone_active():
        return
    store_registration_question_previous_charge(instance)


@receiver(post_save, sender=RegistrationQuestion)
def post_save_registration_question(sender: type, instance: RegistrationQuestion, **kwargs: dict) -> None:
    """Process registration question post-save signal."""
    clear_registration_questions_cache(instance.event_id)
    if is_clone_active():
        return
    process_registration_question_post_save(instance, created=kwargs.get("created", False))


@receiver(post_save, sender=RegistrationOption)
def post_save_registration_option(sender: type, instance: RegistrationOption, **kwargs: dict) -> None:
    """Process registration option post-save signal."""
    if is_clone_active():
        return

    process_registration_option_post_save(instance)
    clear_registration_questions_cache(instance.question.event_id)


@receiver(post_save, sender=RegistrationTicket)
def post_save_ticket_accounting_cache(
    sender: type,
    instance: RegistrationTicket,
    created: bool,
    **kwargs: Any,
) -> None:
    """Clear cache for all runs when a ticket is saved."""
    if is_clone_active():
        return

    log_registration_ticket_saved(instance)
    reset_registration_ticket(instance)
    clear_registration_tickets_cache(instance.event_id)


@receiver(pre_save, sender=Relationship)
def pre_save_relationship_replace_names(sender: type, instance: Relationship, **kwargs: Any) -> None:
    """Replace character name placeholders in relationship text before saving."""
    if is_clone_active():
        return
    replace_character_names(instance)


@receiver(post_save, sender=Relationship)
def post_save_relationship_reset_rels(sender: type, instance: Any, **kwargs: Any) -> None:
    """Update cached relationships and delete PDF files after saving a relationship."""
    if is_clone_active():
        return

    refresh_character_relationships(instance.source)
    delete_character_pdf_files(instance.source)

    # When a manual relationship is saved, remove any auto relationship for the same pair
    if not instance.auto:
        Relationship.objects.filter(
            source=instance.source,
            target=instance.target,
            auto=True,
            deleted__isnull=True,
        ).delete()


@receiver(post_save, sender=RelationshipTag)
def post_save_relationship_tag(sender: type, instance: RelationshipTag, **kwargs: Any) -> None:
    """Clear relationship tags cache when a tag is saved."""
    clear_relationship_tags_cache(instance.event_id)

    if instance.deleted:
        refresh_characters_relationships(collect_relationship_tag_characters(instance))


@receiver(post_save, sender=RuleExp)
def post_save_rule_exp(sender: type, instance: object, *args: Any, **kwargs: Any) -> None:
    """Update characters experience when rule changes."""
    _recalcuate_characters_experience_points(instance)
    refresh_rule_relationships(instance)


@receiver(post_save, sender=CriterionExp)
def post_save_criterion_exp(sender: type, instance: object, *args: Any, **kwargs: Any) -> None:
    """Update character experience when a criterion is saved."""
    _recalcuate_characters_experience_points(instance)
    refresh_criterion_relationships(instance)


@receiver(pre_save, sender=Run)
def pre_save_run(sender: type, instance: Any, **kwargs: Any) -> None:
    """Invalidate cache on run pre-save signal, and remember if the start date is changing."""
    if is_clone_active():
        return
    on_run_pre_save_invalidate_cache(instance)
    instance._start_changed = _is_field_changing(instance, "start", kwargs.get("update_fields"))  # noqa: SLF001


@receiver(post_save, sender=Run)
def post_save_run_links(sender: type, instance: Run, **kwargs: Any) -> None:
    """Handle post-save actions for Run model instances.

    This signal handler performs cache clearing and configuration updates
    when a Run instance is saved. It handles both new runs and updates
    to existing runs, with special handling for development status changes.

    Args:
        sender: The model class that sent the signal
        instance: The Run instance that was saved
        **kwargs: Additional keyword arguments from the signal

    """
    if is_clone_active():
        return

    # Invalidate cached run ids for the event (covers run creation/soft-deletion)
    reset_event_run_ids_cache(instance.event_id)
    reset_run_basic_cache(instance.id)
    clear_multi_organization_home_cache()

    # Clear registration-related caches for this run
    clear_registration_counts_cache(instance.id)

    # Reset configuration cache when run changes
    on_run_post_save_reset_config_cache(instance)

    # Update run plan based on event changes
    update_run_plan_on_event_change(instance)

    # Clear run-specific cache and media files
    clear_run_cache_and_media(instance.id)

    clear_run_event_links_cache(instance.event_id)

    # Clear association cache to update onboarding status
    clear_association_cache(get_run_basic_cache(instance.id)["association_slug"])

    # The dashboard actions depend on the run status and dates
    clear_widget_cache_association(get_run_basic_cache(instance.id)["association_id"])

    # Schedule publication for this run's event
    publish_event(instance.event_id)

    # The age discounts depend on the age on the first day
    if getattr(instance, "_start_changed", False):
        check_automatic_discounts_runs([instance.id])

    # Store the final balance once the run is concluded
    if not kwargs.get("raw"):
        refresh_concluded_run_balance(instance)

    # Publish the session in the EasyVerein calendar (soft deletion included)
    queue_run_calendar(instance)


@receiver(post_save, sender=RunConfig)
def post_save_reset_run_config(sender: type, instance: Any, **kwargs: Any) -> None:
    """Reset run config cache when related instance is saved."""
    reset_run_configs(instance.run_id)
    reset_cache_config_run(instance.run_id)

    # The dashboard actions list the runs not yet published
    if instance.name == RADAR_RUN_CONFIG:
        reset_widgets(instance)


@receiver(pre_save, sender=SpeedLarp)
def pre_save_speed_larp(sender: type, instance: object, *args: Any, **kwargs: Any) -> None:
    """Pre-save signal handler that replaces character names in the instance."""
    replace_character_names(instance)


@receiver(post_save, sender=SpeedLarp)
def post_save_speedlarp_reset_rels(sender: type, instance: Any, **kwargs: Any) -> None:
    """Reset speedlarp and character relationship caches after speedlarp save."""
    # Update speedlarp cache
    refresh_event_speedlarp_relationships_background(instance.id)

    # Update cache for all characters in this speedlarp
    for char in instance.characters.all():
        refresh_character_relationships_background(char.id)


@receiver(post_softdelete, sender=SpeedLarp)
def post_softdelete_speedlarp_reset_rels(sender: type, instance: SpeedLarp, **kwargs: Any) -> None:
    """Clear caches and drop a soft deleted speedlarp from the event relationship cache."""
    if is_clone_active():
        return
    remove_item_from_cache_section(instance.event_id, "speedlarps", instance.id)


@receiver(pre_save, sender=Trait)
def pre_save_trait_reset(sender: type, instance: Trait, **kwargs: dict) -> None:
    """Update cache before saving trait."""
    on_trait_pre_save_update_cache(instance)


@receiver(post_save, sender=Trait)
def post_save_trait_reset_rels(sender: type, instance: Trait, **kwargs: Any) -> None:
    """Update quest relationships and trait cache when a trait is saved."""
    # Update quest cache if trait has a quest
    if instance.quest:
        refresh_event_quest_relationships_background(instance.quest_id)

    # Refresh all trait relationships for this instance
    refresh_all_instance_traits(instance)


@receiver(post_softdelete, sender=Trait)
def post_softdelete_trait_reset(sender: type, instance: Trait, **kwargs: Any) -> None:
    """Clear event cache when a trait is soft deleted."""
    if is_clone_active():
        return
    clear_event_cache_all_runs(instance.event_id)


@receiver(post_save, sender=User)
def post_save_user_profile(sender: type, instance: User, created: bool, **kwargs: Any) -> None:
    """Create member profile when user is created."""
    create_member_profile_for_user(instance, is_newly_created=created)


@receiver(pre_save, sender=WarehouseItem, dispatch_uid="warehouseitem_rotate_vertical_photo")
def pre_save_warehouse_item(sender: type[WarehouseItem], instance: WarehouseItem, **kwargs: Any) -> None:
    """Rotate vertical photos before saving warehouse item."""
    auto_rotate_vertical_photos(instance, sender)


@receiver(post_save, sender=WritingAnswer)
def post_save_writing_answer_refs(sender: type, instance: WritingAnswer, **kwargs: Any) -> None:
    """Recompute auto relationships when a character writing answer changes."""
    if is_clone_active():
        return
    update_character_referenced_chars_background(instance.element_id)


@receiver(post_save, sender=WritingOption)
def post_save_writing_option_reset(sender: type, instance: Any, **kwargs: Any) -> None:
    """Clear caches when WritingOption is saved."""
    clear_event_fields_cache(instance.question.event_id)
    clear_event_cache_all_runs(instance.question.event_id)
    clear_writing_questions_cache(instance.event_id)

    # Refresh ability caches that show this option in their requirement_rels
    on_writing_option_saved(instance, instance.question.event_id)


def on_requirements_m2m_changed(
    sender: type,
    instance: Any,
    action: str,
    **kwargs: Any,
) -> None:
    """Clear the requirements cache when the prerequisites of an option or question change."""
    if action not in ("post_add", "post_remove", "post_clear"):
        return
    clear_writing_questions_cache(instance.event_id)


@receiver(post_save, sender=WritingQuestion)
def post_save_writing_question_reset(sender: type, instance: Any, **kwargs: Any) -> None:
    """Clear cache for event fields and all runs when writing question changes."""
    clear_event_fields_cache(instance.event_id)
    clear_event_cache_all_runs(instance.event_id)
    clear_writing_questions_cache(instance.event_id)
    modifier_ids = list(
        ModifierExp.objects.filter(requirements__question=instance).values_list("id", flat=True).distinct()
    )
    if modifier_ids:
        refresh_modifier_rels_dirty_background(modifier_ids)


@receiver(post_softdelete, sender=WritingQuestion)
def post_softdelete_writing_question_per_unit(sender: type, instance: WritingQuestion, **kwargs: Any) -> None:
    """Remove the deleted quantity field from the rules and criteria counting per unit of it."""
    for element in [*instance.rules_per_unit.all(), *instance.criterions_per_unit.all()]:
        element.per_unit = None
        element.save()


def on_faction_characters_refs_changed(
    sender: type, instance: Any, action: str, pk_set: set | None, **kwargs: Any
) -> None:
    """Recompute auto relationships for characters added/removed from a faction."""
    if action not in ("post_add", "post_remove") or not pk_set:
        return
    if kwargs.get("reverse"):
        # instance is Character, pk_set is faction IDs
        update_character_referenced_chars_background(instance.id)
    else:
        # instance is Faction, pk_set is character IDs: only update chars whose membership changed
        for char_id in pk_set:
            update_character_referenced_chars_background(char_id)


def on_plot_characters_refs_changed(
    sender: type, instance: Any, action: str, pk_set: set | None, **kwargs: Any
) -> None:
    """Recompute auto relationships for characters added/removed from a plot."""
    if action not in ("post_add", "post_remove") or not pk_set:
        return
    if kwargs.get("reverse"):
        # instance is Character, pk_set is plot IDs
        update_character_referenced_chars_background(instance.id)
    else:
        # instance is Plot, pk_set is character IDs
        for char_id in pk_set:
            update_character_referenced_chars_background(char_id)


m2m_changed.connect(on_experience_characters_m2m_changed, sender=DeliveryExp.characters.through)
m2m_changed.connect(on_experience_characters_m2m_changed, sender=AbilityExp.characters.through)
m2m_changed.connect(on_ability_visible_characters_m2m_changed, sender=AbilityExp.visible_characters.through)
m2m_changed.connect(on_modifier_abilities_m2m_changed, sender=ModifierExp.abilities.through)
m2m_changed.connect(on_rule_abilities_m2m_changed, sender=RuleExp.abilities.through)

EVENT_RELATIONSHIPS.connect()
m2m_changed.connect(on_character_factions_m2m_changed, sender=Faction.characters.through)
m2m_changed.connect(on_faction_characters_refs_changed, sender=Faction.characters.through)
m2m_changed.connect(on_plot_characters_refs_changed, sender=Plot.characters.through)
m2m_changed.connect(on_relationship_tags_m2m_changed, sender=Relationship.tags.through)

m2m_changed.connect(on_association_roles_m2m_changed, sender=AssociationRole.members.through)
m2m_changed.connect(on_event_roles_m2m_changed, sender=EventRole.members.through)


def _on_event_role_members_pub(sender: type, instance: Any, action: str, pk_set: Any, **kwargs: Any) -> None:
    """Sync crew list on event update."""
    publish_event_role(instance.id)


m2m_changed.connect(_on_event_role_members_pub, sender=EventRole.members.through)

m2m_changed.connect(on_member_badges_m2m_changed, sender=Badge.members.through)

m2m_changed.connect(on_warehouse_item_tags_m2m_changed, sender=WarehouseItem.tags.through)

post_save.connect(on_warehouse_item_assignment_changed, sender=WarehouseItemAssignment)


EXP_RELATIONSHIPS.connect()
m2m_changed.connect(on_exclusive_abilities_m2m_changed, sender=ExclusiveExp.abilities.through)

m2m_changed.connect(on_event_features_m2m_changed, sender=Event.features.through)

# The requirements are written after the element is saved, so post_save alone would leave a stale cache
m2m_changed.connect(on_requirements_m2m_changed, sender=WritingOption.requirements.through)
m2m_changed.connect(on_requirements_m2m_changed, sender=WritingQuestion.requirements.through)


# Bulk options cache invalidation: one receiver per model, one for EventRole m2m
_BULK_MODELS = [Character, Plot, Faction, Prologue, ProgressStep, DeliveryExp, QuestType, Quest, AbilityTypeExp]
for _bulk_model in _BULK_MODELS:
    post_save.connect(on_bulk_model_changed, sender=_bulk_model)

m2m_changed.connect(on_event_role_members_changed, sender=EventRole.members.through)
post_softdelete.connect(on_event_role_deleted, sender=EventRole)

m2m_changed.connect(on_association_role_members_widget_cache_changed, sender=AssociationRole.members.through)
m2m_changed.connect(on_event_role_members_widget_cache_changed, sender=EventRole.members.through)


@receiver(user_locked_out)
def on_user_locked_out(sender: type, request: Any, username: str, ip_address: str, **kwargs: Any) -> None:
    """Notify admins when an account is locked out by axes."""
    notify_admins(f"Account locked: {username} from {ip_address}")


@receiver(valid_ipn_received)
def paypal_webhook(sender: type, **kwargs: Any) -> Any:
    """Handle valid PayPal IPN notifications."""
    return handle_valid_paypal_ipn(sender)


@receiver(invalid_ipn_received)
def paypal_ko_webhook(sender: type, **kwargs: Any) -> None:
    """Handle invalid PayPal IPN notifications."""
    handle_invalid_paypal_ipn(sender)
