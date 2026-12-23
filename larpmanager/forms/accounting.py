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

from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar

from django import forms
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from larpmanager.accounting.base import get_payment_details
from larpmanager.accounting.gateway.registry import PAYMENT_GATEWAYS
from larpmanager.cache.config import get_association_config
from larpmanager.forms.base import BaseAccForm, BaseForm, BaseModelForm, BaseModelFormRun
from larpmanager.forms.member import MembershipForm
from larpmanager.forms.utils import (
    AssociationMemberS2Widget,
    AssocRegS2Widget,
    DatePickerInput,
    RunMemberS2Widget,
    RunRegS2Widget,
    RunS2Widget,
)
from larpmanager.models.accounting import (
    AccountingItemDonation,
    AccountingItemExpense,
    AccountingItemInflow,
    AccountingItemOther,
    AccountingItemOutflow,
    AccountingItemPayment,
    Collection,
    CollectionStatus,
    Discount,
    DiscountType,
    OtherChoices,
    PaymentChoices,
    PaymentInvoice,
    RefundRequest,
)
from larpmanager.models.association import Association
from larpmanager.models.base import PaymentMethod
from larpmanager.models.event import Run
from larpmanager.models.utils import save_payment_details
from larpmanager.utils.core.validators import FileTypeValidator
from larpmanager.utils.services.easyverein.discount import EASYVEREIN_DISCOUNT_TYPES
from larpmanager.utils.services.easyverein.invoice import (
    BOOKING_INFO_PREFIX,
    is_easyverein_booking,
    is_easyverein_invoicing,
)


class ExpenseReapprovalMixin:
    """Reset expense approval when its value changes, unless approval is set in the same edit."""

    def save(self, commit: bool = True) -> AccountingItemExpense:  # noqa: FBT001, FBT002
        """Save the expense, sending it back to approval if the value changed."""
        if (
            self.instance.pk
            and self.initial.get("is_approved")
            and "value" in self.changed_data
            and "is_approved" not in self.changed_data
        ):
            self.instance.is_approved = False
            self.save_warning = _("The value has changed: the expense must be approved again")
        return super().save(commit=commit)


class OrgaPersonalExpenseForm(BaseModelFormRun):
    """Form for contributors to add/edit their personal expenses.

    Allows expense tracking with optional balance integration
    based on enabled features.
    """

    page_info = _("Track your personal expense reimbursement requests submitted for this event")

    page_title = _("Expenses")

    class Meta:
        model = AccountingItemExpense
        exclude = ("member", "is_approved", "inv")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and conditionally remove balance field based on feature flag."""
        # Initialize parent form with all provided arguments
        super().__init__(*args, **kwargs)

        # Remove balance field if Italian balance feature is not enabled
        if "ita_balance" not in self.params.get("features"):
            self.delete_field("balance")


class OrgaExpenseForm(ExpenseReapprovalMixin, BaseModelFormRun):
    """Form for organizers to manage contributor expenses.

    Full expense management including approval workflow
    and member assignment capabilities.
    """

    page_title = _("Expenses collaborators")

    page_info = _("Review and approve expense reimbursement requests submitted by collaborators for this event")

    class Meta:
        model = AccountingItemExpense
        exclude = ("inv",)
        widgets: ClassVar[dict] = {"member": RunMemberS2Widget}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and configure fields based on run features and association config."""
        super().__init__(*args, **kwargs)

        # Configure member widget with run context
        self.configure_field_run("member", self.params.get("run"))
        self.fields["member"].required = True

        # Remove balance field if Italian balance feature is disabled
        if "ita_balance" not in self.params.get("features"):
            self.delete_field("balance")

        # Remove approval field if organization has disabled expense approval
        if get_association_config(self.params.get("event").association_id, "expense_disable_orga", context=self.params):
            self.delete_field("is_approved")


class OrgaTokenForm(BaseModelFormRun):
    """Form for managing token accounting items.

    Handles token-based payments and transactions
    within the event accounting system.
    """

    page_info = _("Manage token assignments issued to participants for this event")

    class Meta:
        model = AccountingItemOther
        exclude = ("inv", "registration", "cancellation", "ref_addit", "oth")
        widgets: ClassVar[dict] = {"member": RunMemberS2Widget}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with token-specific page information and field configuration."""
        super().__init__(*args, **kwargs)

        # Set page metadata with token name
        self.page_info = _("Manage token assignments issued to participants for this event")
        self.page_title = self.params.get("tokens_name")

        # Configure field widget
        self.configure_field_run("member", self.params.get("run"))
        self.fields["member"].required = True

    def save(self, commit: bool = True) -> AccountingItemOther:  # noqa: FBT001, FBT002
        """Save form with TOKEN type."""
        instance = super().save(commit=False)
        instance.oth = OtherChoices.TOKEN
        if commit:
            instance.save()
        return instance


class OrgaCreditForm(BaseModelFormRun):
    """Form for OrgaCredit."""

    page_info = _("Manage credit assignments issued to participants for this event")

    class Meta:
        model = AccountingItemOther
        exclude = ("inv", "registration", "cancellation", "ref_addit", "oth")
        widgets: ClassVar[dict] = {"member": RunMemberS2Widget}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize credit form with page title and run-specific member field."""
        super().__init__(*args, **kwargs)
        # Set page title from credit name parameter
        self.page_title = self.params.get("credits_name")

        # Configure field widget
        self.configure_field_run("member", self.params.get("run"))
        self.fields["member"].required = True

    def save(self, commit: bool = True) -> AccountingItemOther:  # noqa: FBT001, FBT002
        """Save form with CREDIT type."""
        instance = super().save(commit=False)
        instance.oth = OtherChoices.CREDIT
        if commit:
            instance.save()
        return instance


class ExePaymentForm(BaseModelForm):
    """Form for managing payment accounting records.

    Handles payment processing, validation, and
    integration with accounting workflows.
    """

    page_title = _("Payments")

    page_info = _("Track and review event payments, and confirm pending ones")

    class Meta:
        model = AccountingItemPayment
        exclude = ("inv", "member", "vat_ticket", "vat_options")
        widgets: ClassVar[dict] = {"registration": AssocRegS2Widget}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with field configuration."""
        super().__init__(*args, **kwargs)

        self._configure_registration()

        # Remove VAT field if feature is not enabled
        if "vat" not in self.params.get("features"):
            self.delete_field("vat_ticket")
            self.delete_field("vat_options")

        # Filter pay choices based on active features
        features = self.params.get("features", [])
        available = [PaymentChoices.MONEY]
        if "tokens" in features:
            available.append(PaymentChoices.TOKEN)
        if "credits" in features:
            available.append(PaymentChoices.CREDIT)
        self.fields["pay"].choices = [(c.value, c.label) for c in PaymentChoices if c in available]
        if len(available) == 1:
            self.fields["pay"].widget = forms.HiddenInput()
            self.initial["pay"] = PaymentChoices.MONEY

        # The payments booked from EasyVerein are recognized by their description
        self.is_easyverein_booking = bool(self.instance.pk) and is_easyverein_booking(self.instance)
        if self.is_easyverein_booking:
            self.fields["info"].disabled = True

    def clean_info(self) -> str | None:
        """Refuse on other payments the description that marks those booked from EasyVerein."""
        info = self.cleaned_data.get("info")
        if (
            info
            and not self.is_easyverein_booking
            and info.startswith(BOOKING_INFO_PREFIX)
            and is_easyverein_invoicing(self.params.get("association_id"))
        ):
            raise forms.ValidationError(
                _("Descriptions starting with '%(prefix)s' are reserved to the payments booked from EasyVerein"),
                params={"prefix": BOOKING_INFO_PREFIX.strip()},
            )
        return info

    def _configure_registration(self) -> None:
        """Configure registration field for association context."""
        self.configure_field_association("registration", self.params.get("association_id"))
        self.fields["registration"].required = True


class ExeOutflowForm(BaseModelForm):
    """Form for ExeOutflow."""

    page_title = _("Outflows")

    page_info = _("Manage outgoing payments linked to events")

    class Meta:
        model = AccountingItemOutflow
        exclude = ("member", "inv")

        widgets: ClassVar[dict] = {"payment_date": DatePickerInput, "run": RunS2Widget}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with association-specific run widget, default payment date, and conditional fields."""
        super().__init__(*args, **kwargs)

        # Configure run widget with association context if not auto-populated
        if not hasattr(self, "auto_run"):
            self.configure_field_association("run", self.params.get("association_id"))

        # Set default payment date to today if not already provided
        if "payment_date" not in self.initial or not self.initial["payment_date"]:
            self.initial["payment_date"] = timezone.localdate().isoformat()
            # ~ else:
            # ~ self.initial['payment_date'] = self.instance.payment_date.isoformat()

        # Mark invoice field as required
        self.fields["invoice"].required = True

        # Remove balance field if Italian balance feature is disabled
        if "ita_balance" not in self.params.get("features"):
            self.delete_field("balance")


class OrgaOutflowForm(ExeOutflowForm):
    """Form for OrgaOutflow."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the form with auto_run enabled by default."""
        self.auto_run = True
        super().__init__(*args, **kwargs)


class ExeInflowForm(BaseModelForm):
    """Form for ExeInflow."""

    page_title = _("Inflows")

    page_info = _("Manage incoming revenue linked to events")

    class Meta:
        model = AccountingItemInflow
        exclude = ("member", "inv")

        widgets: ClassVar[dict] = {"payment_date": DatePickerInput, "run": RunS2Widget}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with auto-populated run and payment date fields."""
        super().__init__(*args, **kwargs)

        # Set association for run field if not auto-run mode
        if not hasattr(self, "auto_run"):
            self.configure_field_association("run", self.params.get("association_id"))

        # Set default payment date to today if not provided
        if "payment_date" not in self.initial or not self.initial["payment_date"]:
            self.initial["payment_date"] = timezone.localdate().isoformat()

        # Invoice field is always required
        self.fields["invoice"].required = True


class OrgaInflowForm(ExeInflowForm):
    """Form for OrgaInflow."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with automatic run flag enabled."""
        self.auto_run = True
        super().__init__(*args, **kwargs)


class ExeDonationForm(BaseModelForm):
    """Form for ExeDonation."""

    page_title = _("Donations")

    class Meta:
        model = AccountingItemDonation
        exclude = ("inv",)
        widgets: ClassVar[dict] = {"member": AssociationMemberS2Widget}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and set association for member field widget."""
        super().__init__(*args, **kwargs)

        self.configure_field_association("member", self.params.get("association_id"))
        self.fields["member"].required = True


class OrgaPaymentForm(ExePaymentForm):
    """Form for managing payment accounting records in event context."""

    class Meta(ExePaymentForm.Meta):
        widgets: ClassVar[dict] = {"registration": RunRegS2Widget}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with run-specific field configuration."""
        self.auto_run = True
        super().__init__(*args, **kwargs)
        self.fields["registration"].required = True

    def _configure_registration(self) -> None:
        """Configure registration field filtered by current run."""
        self.configure_field_run("registration", self.params.get("run"))


class ExeInvoiceForm(BaseModelForm):
    """Form for ExeInvoice."""

    page_title = _("Payments")

    page_info = _("Browse all payment invoices and confirm submitted ones to update their status")

    class Meta:
        model = PaymentInvoice
        fields = ("invoice",)


class ExeCreditForm(BaseModelForm):
    """Form for ExeCredit."""

    page_info = _("Manage all credit assignments issued to users across events")

    class Meta:
        model = AccountingItemOther
        exclude = ("inv", "registration", "cancellation", "ref_addit", "oth")
        widgets: ClassVar[dict] = {"member": AssociationMemberS2Widget, "run": RunS2Widget}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with credit assignment configuration."""
        super().__init__(*args, **kwargs)

        # Set page title with credit name
        self.page_title = _("Assignment") + f" {self.params['credits_name']}"

        # Configure run and member widgets with association context
        self.configure_field_association("member", self.params.get("association_id"))
        self.configure_field_association("run", self.params.get("association_id"))
        self.fields["member"].required = True

    def save(self, commit: bool = True) -> AccountingItemOther:  # noqa: FBT001, FBT002
        """Save form with CREDIT type."""
        instance = super().save(commit=False)
        instance.oth = OtherChoices.CREDIT
        if commit:
            instance.save()
        return instance


class ExeTokenForm(BaseModelForm):
    """Form for ExeToken."""

    page_info = _("Manage all token assignments issued to users across events")

    class Meta:
        model = AccountingItemOther
        exclude = ("inv", "registration", "cancellation", "ref_addit", "oth")
        widgets: ClassVar[dict] = {"member": AssociationMemberS2Widget, "run": RunS2Widget}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with page title, info, and field configurations."""
        super().__init__(*args, **kwargs)

        # Set page title and info with token name
        self.page_title = _("Assignment") + f" {self.params['tokens_name']}"

        # Configure run and member widgets with association context
        self.configure_field_association("member", self.params.get("association_id"))
        self.configure_field_association("run", self.params.get("association_id"))
        self.fields["member"].required = True

    def save(self, commit: bool = True) -> AccountingItemOther:  # noqa: FBT001, FBT002
        """Save form with TOKEN type."""
        instance = super().save(commit=False)
        instance.oth = OtherChoices.TOKEN
        if commit:
            instance.save()
        return instance


class ExeExpenseForm(ExpenseReapprovalMixin, BaseModelForm):
    """Form for ExeExpense."""

    page_title = _("Expenses")

    page_info = _("Review and approve expense claims submitted by collaborators")

    class Meta:
        model = AccountingItemExpense
        exclude = ("inv",)
        widgets: ClassVar[dict] = {"member": AssociationMemberS2Widget, "run": RunS2Widget}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with run choices and association-specific widget configuration."""
        super().__init__(*args, **kwargs)

        # Configure run and member widgets with association context
        self.configure_field_association("member", self.params.get("association_id"))
        self.configure_field_association("run", self.params["association_id"])

        # Remove balance field if feature not enabled
        if "ita_balance" not in self.params["features"]:
            self.delete_field("balance")


class DonateForm(MembershipForm):
    """Form for Donate."""

    amount = forms.DecimalField(min_value=0.01, max_value=1000, decimal_places=2)
    descr = forms.CharField(max_length=1000, widget=forms.Textarea(attrs={"rows": 2}), label=_("Description"))


class CollectionForm(BaseAccForm):
    """Form for Collection."""

    amount = forms.DecimalField(min_value=0.01, max_value=1000, decimal_places=2)


class PaymentForm(BaseAccForm):
    """Form for Payment."""

    amount = forms.DecimalField()

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with registration-specific amount field."""
        # Extract registration instance from kwargs
        self.registration = kwargs.pop("registration")
        super().__init__(*args, **kwargs)

        # Configure amount field with dynamic validation based on registration balance.
        # Optionally increase it with membership bundled fee.
        membership_fee = self.context.get("membership_fee_bundled", 0) or 0
        self.fields["amount"] = forms.DecimalField(
            min_value=0.01,
            max_value=self.registration.tot_iscr - self.registration.tot_payed + membership_fee,
            decimal_places=2,
            initial=self.context["quota"],
        )


class CollectionNewForm(BaseModelForm):
    """Form for CollectionNew."""

    class Meta:
        model = Collection
        fields = ("name",)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize collection new form."""
        super().__init__(*args, **kwargs)


class ExeCollectionForm(CollectionNewForm):
    """Form for ExeCollection."""

    page_title = _("Collections")

    class Meta:
        model = Collection
        fields = ("name", "member", "status", "contribute_code", "redeem_code")
        widgets: ClassVar[dict] = {"member": AssociationMemberS2Widget}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and configure member field widget with association."""
        super().__init__(*args, **kwargs)

        # Set association for member widget filtering
        self.configure_field_association("member", self.params["association_id"])

    def clean(self) -> dict:
        """Validate that a member is selected when status is set to PAYED."""
        cleaned_data = super().clean()
        if cleaned_data.get("status") == CollectionStatus.PAYED and not cleaned_data.get("member"):
            self.add_error("member", _("A member must be selected to mark the collection as paid"))
        return cleaned_data


class OrgaDiscountForm(BaseModelForm):
    """Form for OrgaDiscount."""

    AGE_FIELDS = ("min_age", "max_age")

    page_info = _("Configure event discounts, discount types, values, and promo codes.")

    page_title = _("Discount")

    min_age = forms.IntegerField(
        required=False,
        min_value=0,
        label=_("Minimum age"),
        help_text=_("Age discounts only: minimum age of the participant on the first day of the event"),
    )

    max_age = forms.IntegerField(
        required=False,
        min_value=0,
        label=_("Maximum age"),
        help_text=_("Age discounts only: maximum age of the participant on the first day of the event"),
    )

    class Meta:
        model = Discount
        fields = "__all__"
        exclude = ("number",)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with dynamically generated run selection field.

        Creates a multiple choice field with checkboxes for all runs in the same event
        as the provided run parameter. Pre-selects the instance runs, or the current run when new.
        """
        super().__init__(*args, **kwargs)

        # Build choices from all runs in the same event
        choices = [(m.id, str(m)) for m in Run.objects.filter(event_id=self.params["run"].event_id)]

        # Create multiple choice field with checkbox widgets
        widget = forms.CheckboxSelectMultiple(attrs={"class": "my-checkbox-class"})
        self.fields["runs"] = forms.MultipleChoiceField(
            choices=choices,
            widget=widget,
            required=False,
            label=_("Sessions"),
            help_text=_("The sessions for which the discount is available"),
        )

        # Pre-populate field with existing runs, or the current run for new discounts
        if self.instance and self.instance.pk:
            self.initial["runs"] = [r.id for r in self.instance.runs.all()]
        else:
            self.initial["runs"] = [self.params["run"].id]

        # EasyVerein member discounts are offered only with the integration active
        if "easyverein" not in self.params.get("features", {}):
            self.fields["typ"].choices = [
                choice for choice in self.fields["typ"].choices if choice[0] not in EASYVEREIN_DISCOUNT_TYPES
            ]
        else:
            easyverein_help = _(
                "Association member and department member discounts are applied automatically to the "
                "members of the EasyVerein groups set in the organization configuration"
            )
            self.fields["typ"].help_text = f"{self.fields['typ'].help_text}. {easyverein_help}"

        for field_name in self.AGE_FIELDS:
            self.initial[field_name] = self.instance.additionals.get(field_name)

        # Show the age range right after the type
        field_names = [name for name in self.fields if name not in self.AGE_FIELDS]
        type_position = field_names.index("typ") + 1
        self.order_fields([*field_names[:type_position], *self.AGE_FIELDS, *field_names[type_position:]])

        age_help = _(
            "Age discounts are applied automatically by the age of the participant on the first day of the "
            "event; participants without birth date get none"
        )
        self.fields["typ"].help_text = f"{self.fields['typ'].help_text}. {age_help}"

    def clean(self) -> dict:
        """Check that the age range is consistent."""
        cleaned_data = super().clean()
        if cleaned_data.get("typ") == DiscountType.AGE:
            min_age, max_age = cleaned_data.get("min_age"), cleaned_data.get("max_age")
            if min_age is not None and max_age is not None and min_age > max_age:
                self.add_error("max_age", _("The maximum age must not be lower than the minimum age"))
        return cleaned_data

    def save(self, commit: bool = True) -> Discount:  # noqa: FBT001, FBT002
        """Store the age range among the additional values, for age discounts only."""
        additionals = {key: value for key, value in self.instance.additionals.items() if key not in self.AGE_FIELDS}
        if self.cleaned_data.get("typ") == DiscountType.AGE:
            for field_name in self.AGE_FIELDS:
                if self.cleaned_data.get(field_name) is not None:
                    additionals[field_name] = self.cleaned_data[field_name]
        self.instance.additionals = additionals
        return super().save(commit=commit)


class InvoiceSubmitForm(BaseForm):
    """Form for InvoiceSubmit."""

    class Meta:
        abstract = True

    def set_initial(self, field_name: str, initial_value: Any) -> None:
        """Set the initial value for a form field."""
        self.fields[field_name].initial = initial_value


class WireInvoiceSubmitForm(InvoiceSubmitForm):
    """Form for WireInvoiceSubmit."""

    # noinspection PyUnresolvedReferences, PyProtectedMember
    invoice = forms.FileField(
        validators=[
            FileTypeValidator(
                allowed_types=[
                    "image/jpeg",
                    "image/jpg",
                    "image/png",
                    "image/gif",
                    "image/bmp",
                    "image/tiff",
                    "image/webp",
                    "application/pdf",
                ],
            ),
        ],
        label=PaymentInvoice._meta.get_field("invoice").verbose_name,  # noqa: SLF001  # Django model metadata
        help_text=_("Upload a PDF file or image (JPG, PNG, etc.)"),
    )

    payment_confirmed = forms.BooleanField(
        required=True,
        label=_("Payment confirmation"),
        help_text=_("I confirm that I have made the payment"),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form, optionally removing invoice field based on receipt requirement."""
        require_receipt = kwargs.pop("require_receipt", True)
        super().__init__(*args, **kwargs)

        # Remove invoice field when receipt is not required
        if not require_receipt and "invoice" in self.fields:
            del self.fields["invoice"]


class AnyInvoiceSubmitForm(InvoiceSubmitForm):
    """Form for AnyInvoiceSubmit."""

    text = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 5, "cols": 20}),
        label=_("Info"),
        help_text=_("Enter any useful information for the organizers to verify the payment"),
    )

    payment_confirmed = forms.BooleanField(
        required=True,
        label=_("Payment confirmation"),
        help_text=_("I confirm that I have made the payment"),
    )


class RefundRequestForm(BaseModelForm):
    """Form for RefundRequest."""

    class Meta:
        model = RefundRequest
        fields = ("details", "value")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form with member-specific credit validation."""
        # Extract member from kwargs and initialize parent form
        super().__init__(*args, **kwargs)

        # Set value field with min/max constraints from member's credit
        self.fields["value"] = forms.DecimalField(
            min_value=Decimal("0.01"),
            max_value=self.params["membership"].credit,
            max_digits=10,
            decimal_places=2,
            initial=self.params["membership"].credit,
            help_text=_("The amount of reimbursement desired (can't be higher than your current credits)"),
        )


class ExeRefundRequestForm(BaseModelForm):
    """Form for ExeRefundRequest."""

    page_title = _("Request refund")

    class Meta:
        model = RefundRequest
        exclude = ("status",)
        widgets: ClassVar[dict] = {"member": AssociationMemberS2Widget}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form and configure member widget with association."""
        super().__init__(*args, **kwargs)

        self.configure_field_association("member", self.params["association_id"])


class ExePaymentSettingsForm(BaseModelForm):
    """Form for ExePaymentSettings."""

    page_title = _("Payment Methods")

    page_info = _(
        "Enable or disable payment methods available at checkout, and configure credentials for each active payment gateway"
    )

    load_templates: ClassVar[list] = ["payment-details"]

    load_js: ClassVar[list] = ["payment-details"]

    class Meta:
        model = Association
        fields = ("payment_methods",)

        widgets: ClassVar[dict] = {
            "payment_methods": forms.CheckboxSelectMultiple,
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize PaymentMethodForm with dynamic payment method configuration.

        Args:
            *args: Variable length argument list passed to parent
            **kwargs: Arbitrary keyword arguments passed to parent

        """
        super().__init__(*args, **kwargs)

        self.prevent_canc = True

        assoc_nationality = getattr(self.instance, "nationality", None) or ""
        nationality_filter = (
            models.Q(nationality__isnull=True) | models.Q(nationality="") | models.Q(nationality=assoc_nationality)
        )

        # Legacy methods are offered only to associations that still have them enabled
        enabled_slugs = set(self.instance.payment_methods.values_list("slug", flat=True)) if self.instance.pk else set()
        unavailable_slugs = [
            slug for slug, gateway in PAYMENT_GATEWAYS.items() if gateway.legacy and slug not in enabled_slugs
        ]
        available_methods = (
            PaymentMethod.objects.filter(nationality_filter).exclude(slug__in=unavailable_slugs).order_by("id")
        )

        self.fields["payment_methods"].queryset = available_methods

        self.methods = available_methods
        self.section_descriptions = {}
        for el in self.methods:
            self.section_descriptions[el.name] = el.instructions

        self.all_methods = self.methods

        self.sections = {}
        self.fee_fields = set()
        self.payment_details = self.get_payment_details_fields()
        for method in self.methods:
            for el in self.payment_details[method.slug]:
                self.fields[el] = forms.CharField()
                self.fields[el].required = False
                self.sections["id_" + el] = method.name
                label = el.replace(f"{method.slug}_", "")

                help_dict = {
                    "descr": _("Description of this payment method shown to the user."),
                    "fee": _(
                        "Percentage retained by the payment system. Enter the value as a number without the percentage symbol.",
                    ),
                }
                if label in help_dict:
                    self.fields[el].help_text = help_dict[label]

                repl_dict = {
                    "descr": _("Description"),
                    "fee": _("Fee"),
                    "payee": _("Beneficiary"),
                }
                if label in repl_dict:
                    label = repl_dict[label]
                self.fields[el].label = label

                if el.endswith("_fee"):
                    self.fee_fields.add(el)

        res = get_payment_details(self.instance)
        # No payment method was ever configured: the page suggests wire transfer
        self.first_setup = not res and not enabled_slugs
        for el in res:
            if el.startswith("old"):
                continue
            data_string = res[el]
            if not el.endswith(("_descr", "_fee")):
                data_string = self.mask_string(data_string)
            self.initial[el] = data_string

    def save(self, commit: bool = True) -> Association:  # noqa: FBT001, FBT002
        """Save payment form with details masking and change tracking.

        This method saves the payment form instance, processes payment details
        by masking sensitive information, tracks changes with timestamps,
        and maintains a history of modifications.

        Args:
            commit: Whether to commit changes to database. Defaults to True.

        Returns:
            Payment instance with updated details and change history.

        Note:
            Changes are tracked by storing old values with timestamped keys.
            Description and fee fields are not masked for readability.

        """
        instance = super().save(commit=commit)

        # Get current payment details from the instance
        res = get_payment_details(self.instance)

        # Iterate through payment detail fields by category
        for lst in self.get_payment_details_fields().values():
            for el in lst:
                # Process only fields present in cleaned form data
                if el in self.cleaned_data:
                    # Extract input value from cleaned form data
                    input_value = self.cleaned_data[el]

                    # Get original value or default to empty string
                    orig_value = res.get(el, "")

                    # Apply masking based on field type
                    # Description and fee fields remain unmasked for clarity
                    data_string = orig_value if el.endswith(("_descr", "_fee")) else self.mask_string(orig_value)

                    # Track changes only when values actually differ
                    # Ensure we don't track trivial empty-to-empty changes
                    if input_value != data_string and (input_value not in [None, ""] or orig_value not in [None, ""]):
                        # Update with new value
                        res[el] = input_value

                        # Create timestamped backup of old value
                        now = timezone.now()
                        old_key = f"old-{el}-{now.strftime('%Y%m%d%H%M%S')}"
                        res[old_key] = orig_value

        # Persist updated payment details to storage
        save_payment_details(self.instance, res)

        return instance

    def get_payment_details_fields(self) -> dict[str, list[str]]:
        """Get payment method fields mapping.

        Returns a dictionary mapping payment method slugs to their required field names.
        Each payment method includes description and fee fields, plus any custom fields
        defined in the method's fields configuration.

        Returns:
            dict[str, list[str]]: Mapping of payment method slugs to field name lists.
                Each list contains field names in format: {slug}_{field_type}.

        """
        payment_method_fields: dict[str, list[str]] = {}

        # noinspection PyUnresolvedReferences
        for payment_method in self.methods:
            # Skip methods without slug identifier
            if not payment_method.slug:
                continue

            # Initialize with standard payment method fields (description and fee)
            field_names: list[str] = [payment_method.slug + "_descr", payment_method.slug + "_fee"]

            # Parse custom fields from comma-separated string
            normalized_fields = payment_method.fields.replace(" ", "")
            # Add custom fields if non-empty, prefixed with payment method slug
            field_names.extend(
                [
                    payment_method.slug + "_" + custom_field
                    for custom_field in normalized_fields.split(",")
                    if custom_field
                ]
            )

            # Store field list for this payment method
            payment_method_fields[payment_method.slug] = field_names

        return payment_method_fields

    @staticmethod
    def mask_string(input_string: str) -> str:
        """Masks the middle portion of a string, preserving first and last 3 characters."""
        minimum_maskable_length = 6
        # Only mask strings longer than minimum length
        if len(input_string) > minimum_maskable_length:
            first_three_chars = input_string[:3]
            last_three_chars = input_string[-3:]
            middle_section_length = len(input_string) - minimum_maskable_length
            masked_middle_section = "*" * middle_section_length
            return first_three_chars + masked_middle_section + last_three_chars
        return input_string

    def clean(self) -> dict[str, Any]:
        """Validate and normalize fee field values.

        Processes form fields identified as fee fields, converting string values
        to normalized decimal representations. Validates that values are numeric
        and non-negative.

        Returns:
            dict[str, any]: Cleaned form data with normalized fee values as strings.
                           Fee fields are converted to normalized decimal strings,
                           other fields remain unchanged.

        Raises:
            ValidationError: Added to form errors when fee values are invalid
                           (non-numeric or negative).

        """
        # Get initial cleaned data from parent class
        cleaned = super().clean()

        # Process each fee field for validation and normalization
        for name in self.fee_fields:
            val = cleaned.get(name)

            # Skip empty or None values
            if val in (None, ""):
                continue

            # Normalize string representation by removing common formatting
            s = str(val).strip().replace("%", "").replace(",", ".")

            # Attempt to convert to Decimal for validation
            try:
                d = Decimal(s)
            except InvalidOperation:
                self.add_error(name, _("Enter a valid numeric value"))
                continue

            # Validate that the value is non-negative
            if d < 0:
                self.add_error(name, _("Value must be greater than or equal to 0"))
                continue

            # Store normalized decimal string representation
            cleaned[name] = str(d.normalize())

        return cleaned
