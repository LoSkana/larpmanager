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

from decimal import Decimal
from typing import Any, ClassVar

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.db.models import Q
from django.db.models.constraints import UniqueConstraint
from django.utils.html import format_html
from django.utils.safestring import SafeString
from django.utils.translation import gettext_lazy as _, pgettext_lazy

from larpmanager.models.association import Association
from larpmanager.models.base import BaseModel, OrderMixin, PaymentMethod, UuidMixin
from larpmanager.models.event import Event, Run
from larpmanager.models.member import Member
from larpmanager.models.registration import Registration
from larpmanager.models.utils import UploadToPathAndRename, download, generate_id, my_uuid_short


class PaymentType(models.TextChoices):
    """Represents PaymentType model."""

    REGISTRATION = "r", _("registration")
    MEMBERSHIP = "m", _("membership")
    DONATE = "d", _("donation")
    COLLECTION = "g", _("collection")


class PaymentStatus(models.TextChoices):
    """Represents PaymentStatus model."""

    CREATED = "r", _("Created")
    SUBMITTED = "s", _("Submitted")
    CONFIRMED = "c", _("Confirmed")
    CHECKED = "k", pgettext_lazy("payment status", "Checked")


class PaymentInvoice(UuidMixin, BaseModel):
    """Represents PaymentInvoice model."""

    search = models.CharField(max_length=500, editable=False)

    member = models.ForeignKey(Member, on_delete=models.CASCADE)

    typ = models.CharField(max_length=1, choices=PaymentType.choices)

    invoice = models.FileField(
        upload_to=UploadToPathAndRename("wire/"),
        null=True,
        blank=True,
        verbose_name=_("Bank Statement"),
        help_text=_("Statement issued by the bank as proof of the transfer (as a PDF file)"),
    )

    text = models.TextField(null=True, blank=True)

    status = models.CharField(max_length=1, choices=PaymentStatus.choices, default=PaymentStatus.CREATED, db_index=True)

    method = models.ForeignKey(PaymentMethod, on_delete=models.CASCADE)

    mc_gross = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        verbose_name=_("Gross"),
        help_text=_("Total payment sent"),
    )

    mc_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name=_("Transactions"),
        help_text=_("Withheld as transaction fee"),
    )

    idx = models.IntegerField(default=0)

    txn_id = models.CharField(max_length=50, null=True, blank=True)

    causal = models.CharField(max_length=500)

    cod = models.CharField(max_length=50, unique=True, db_index=True)

    association = models.ForeignKey(Association, on_delete=models.CASCADE)

    registration = models.ForeignKey(
        Registration,
        on_delete=models.CASCADE,
        related_name="invoices",
        null=True,
        blank=True,
    )

    verified = models.BooleanField(default=False)

    key = models.CharField(max_length=500, null=True)

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(fields=["key", "status"]),
            models.Index(fields=["association", "cod"]),
            models.Index(fields=["registration", "status", "-created"]),
            models.Index(fields=["status", "-created"]),
            # Performance index from migration 0137
            models.Index(
                fields=["status", "created"],
                name="payinv_status_created_idx",
            ),
        ]

    def __str__(self) -> str:
        """Return invoice summary with payment status and transaction details."""
        res = _("Payment") + f" {self.member} ({self.mc_gross})"
        if self.registration:
            res += f" {self.registration.run}"
        return res

    def download(self) -> str:
        """Download the invoice file if available.

        Returns:
            Download URL or empty string if no invoice/name available.

        """
        # Check if invoice exists
        if not self.invoice:
            return ""

        # Check if invoice has a name
        if not self.invoice.name:
            return ""

        # Return download URL for the invoice
        # noinspection PyUnresolvedReferences
        return download(self.invoice.url)

    def get_details(self) -> str:
        """Generate HTML details string for payment method information.

        Returns:
            str: HTML formatted string containing download link, text description,
                 and payment code if available. Returns empty string if no method.

        """
        details_html = SafeString("")

        # Return empty string if no payment method is set
        if not self.method:
            return details_html

        # Add download link if invoice is available
        if self.invoice:
            details_html += format_html(" <a href='{}' target='_blank' download>Download</a>", self.download())

        # Append payment method text description
        if self.text:
            details_html += format_html(" {}", self.text)

        # Append payment code if available
        if self.cod:
            details_html += format_html(" {}", self.cod)

        return details_html


class ElectronicInvoice(UuidMixin, BaseModel):
    """Represents ElectronicInvoice model."""

    inv = models.OneToOneField(
        PaymentInvoice,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="electronicinvoice",
    )

    progressive = models.IntegerField()

    number = models.IntegerField()

    year = models.IntegerField()

    association = models.ForeignKey(Association, on_delete=models.CASCADE)

    xml = models.TextField(blank=True, null=True)

    response = models.TextField(blank=True, null=True)

    def __str__(self) -> str:
        """Return string representation of the electronic invoice."""
        return f"{self.number}/{self.year}"

    class Meta:
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["number", "year", "association", "deleted"],
                name="unique_number_with_optional",
            ),
            UniqueConstraint(
                fields=["number", "year", "association"],
                condition=Q(deleted=None),
                name="unique_number_without_optional",
            ),
            UniqueConstraint(
                fields=["progressive", "deleted"],
                name="unique_progressive_with_optional",
            ),
            UniqueConstraint(
                fields=["progressive"],
                condition=Q(deleted=None),
                name="unique_progressive_without_optional",
            ),
        ]

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save the ElectronicInvoice instance with auto-generated progressive and number.

        Automatically assigns progressive and number values if not already set:
        - progressive: Global sequential counter across all invoices
        - number: Sequential counter per year and association

        Args:
            *args: Variable length argument list passed to parent save method.
            **kwargs: Arbitrary keyword arguments passed to parent save method.

        """
        # Use atomic transaction to prevent race conditions
        with transaction.atomic():
            # Auto-generate progressive number if not set (global counter)
            if not self.progressive:
                # Lock all electronic invoices to prevent concurrent progressive number generation
                highest_progressive = ElectronicInvoice.objects.select_for_update().aggregate(
                    models.Max("progressive")
                )["progressive__max"]
                self.progressive = highest_progressive + 1 if highest_progressive else 1

            # Auto-generate invoice number if not set (per year/association counter)
            if not self.number:
                # Lock relevant invoices for this year/association
                que = ElectronicInvoice.objects.select_for_update().filter(year=self.year, association=self.association)
                highest_number = que.aggregate(models.Max("number"))["number__max"]
                self.number = highest_number + 1 if highest_number else 1

            # Call parent save method to persist the instance
            super().save(*args, **kwargs)


class ExpenseChoices(models.TextChoices):
    """Choices for ExpenseChoices."""

    SCENOGR = "a", _("Set design: staging and materials")
    COST = "b", _("Costumes: makeup, clothing, and armor")
    PROP = "c", _("Props: weapons and accessories")
    ELECTR = "d", _("Electronics: computers, high-tech equipment, and lighting")
    PROMOZ = "e", _("Promotion: website and advertising")
    TRANS = "f", _("Transportation: fuel and highway tolls")
    KITCH = "g", _("Kitchen: food and tableware")
    LOCAT = "h", _("Venue: rent, utilities, and accommodation")
    SEGRET = "i", _("Secretarial: stationery and printing")
    OTHER = "j", _("Other")


class BalanceChoices(models.TextChoices):
    """Choices for BalanceChoices."""

    MATER = "1", _("Raw materials, auxiliaries, consumables and goods")
    SERV = "2", _("Services")
    GODIM = "3", _("Use of third party assets")
    PERSON = "4", _("Personal")
    DIVER = "5", _("Miscellaneous operating expenses")


class AccountingItem(UuidMixin, BaseModel):
    """Represents AccountingItem model."""

    search = models.CharField(max_length=150, editable=False)

    member = models.ForeignKey(Member, on_delete=models.CASCADE, null=True, blank=True)

    value = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    inv = models.OneToOneField(PaymentInvoice, on_delete=models.SET_NULL, null=True, blank=True)

    association = models.ForeignKey(Association, on_delete=models.CASCADE)

    def __str__(self) -> str:
        """Return string representation of the accounting entry.

        Returns:
            String with ID, class name, and member info if available.

        """
        s = self.__class__.__name__.replace("AccountingItem", "")

        if self.member:
            s += f" - {self.member}"

        if hasattr(self, "run") and self.run:
            s += f" - {self.run}"

        if hasattr(self, "registration") and self.registration:
            s += f" - {self.registration.run}"

        if self.value:
            s += f" - {self.value}"

        if hasattr(self, "descr"):
            s += f" - {self.descr[:50]}"

        return s

    class Meta:
        abstract = True

    def delete(self, *args: tuple, **kwargs: dict) -> None:
        """Delete this item and its linked PaymentInvoice if present."""
        inv = self.inv
        super().delete(*args, **kwargs)
        if inv:
            inv.delete()

    def short_descr(self) -> str:
        """Return first 100 characters of description if available, empty string otherwise."""
        if not hasattr(self, "descr"):
            return ""
        # noinspection PyUnresolvedReferences
        return self.descr[:100]


class AccountingItemTransaction(AccountingItem):
    """Represents AccountingItemTransaction model."""

    registration = models.ForeignKey(
        Registration,
        on_delete=models.CASCADE,
        related_name="accounting_items_t",
        null=True,
        blank=True,
    )

    user_burden = models.BooleanField(default=False)


class AccountingItemMembership(AccountingItem):
    """Represents AccountingItemMembership model."""

    year = models.IntegerField()

    class Meta:
        indexes: ClassVar[list] = [
            models.Index(
                fields=["association", "year"],
                condition=Q(deleted__isnull=True),
                name="acctmem_association_year_act",
            ),
            models.Index(
                fields=["association", "year", "member"],
                condition=Q(deleted__isnull=True),
                name="acctmem_assoc_year_member_act",
            ),
        ]
        constraints: ClassVar[list] = [
            models.UniqueConstraint(
                fields=["member", "association", "year"],
                condition=Q(deleted__isnull=True),
                name="unique_active_membership_per_member_year",
            ),
        ]


class AccountingItemDonation(AccountingItem):
    """Represents AccountingItemDonation model."""

    descr = models.CharField(max_length=1000)


class OtherChoices(models.TextChoices):
    """Choices for OtherChoices."""

    CREDIT = "c", _("Credits")
    TOKEN = "t", _("Tokens")
    REFUND = "r", _("Refund")


class AccountingItemOther(AccountingItem):
    """Represents AccountingItemOther model."""

    oth = models.CharField(max_length=1, choices=OtherChoices.choices)

    run = models.ForeignKey(Run, on_delete=models.CASCADE, null=True, blank=True, verbose_name=_("Event"))

    descr = models.CharField(max_length=150)

    cancellation = models.BooleanField(default=False)

    ref_addit = models.IntegerField(blank=True, null=True)

    class Meta:
        indexes: ClassVar[list] = [models.Index(fields=["run", "oth"])]

    def __str__(self) -> str:
        """Return string representation based on other type and member."""
        # Determine base string based on other type
        s = _("Credit assignment")
        if self.oth == OtherChoices.TOKEN:
            s = _("Token assignment")
        elif self.oth == OtherChoices.REFUND:
            s = _("Refund")

        if self.member:
            s += f" - {self.member}"

        if self.value:
            s += f" - {self.value}"

        if self.run:
            s += f" - {self.run}"

        return s


class PaymentChoices(models.TextChoices):
    """Choices for PaymentChoices."""

    MONEY = "a", _("Money")
    CREDIT = "b", _("Credit")
    TOKEN = "c", _("Token")


class AccountingItemPayment(AccountingItem):
    """Represents AccountingItemPayment model."""

    pay = models.CharField(max_length=1, choices=PaymentChoices.choices, default=PaymentChoices.MONEY)

    registration = models.ForeignKey(
        Registration,
        on_delete=models.CASCADE,
        related_name="accounting_items_p",
        null=True,
        blank=True,
    )

    info = models.CharField(max_length=150, null=True, blank=True)

    vat_ticket = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    vat_options = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    class Meta:
        indexes: ClassVar[list] = [models.Index(fields=["pay", "registration"])]


class AccountingItemExpense(AccountingItem):
    """Represents AccountingItemExpense model."""

    invoice = models.FileField(upload_to=UploadToPathAndRename("invoice/"))

    run = models.ForeignKey(Run, on_delete=models.CASCADE, null=True, blank=True, verbose_name=_("Event"))

    descr = models.CharField(max_length=150)

    exp = models.CharField(
        max_length=1,
        choices=ExpenseChoices.choices,
        verbose_name=_("Type"),
        help_text=_("The outflow category"),
    )

    balance = models.CharField(
        max_length=1,
        choices=BalanceChoices.choices,
        verbose_name=_("Balance"),
        help_text=_("Enter how spending is allocated in the budget"),
        null=True,
        blank=False,
    )

    is_approved = models.BooleanField(default=False)

    def download(self) -> str:
        """Download the invoice file."""
        # noinspection PyUnresolvedReferences
        return download(self.invoice.url)


class AccountingItemFlow(AccountingItem):
    """Represents AccountingItemFlow model."""

    class Meta:
        abstract = True

    run = models.ForeignKey(Run, on_delete=models.CASCADE, null=True, blank=True, verbose_name=_("Event"))

    descr = models.CharField(max_length=500, verbose_name=_("Description"))

    invoice = models.FileField(upload_to=UploadToPathAndRename("invoice_outflow/"), null=True, blank=True)

    payment_date = models.DateField(
        null=True,
        verbose_name=_("Payment date"),
        help_text=_("The exact date on which the payment was made"),
    )

    def download(self) -> str:
        """Return download helper for invoice URL or empty string if no invoice exists."""
        if not self.invoice:
            return ""
        # noinspection PyUnresolvedReferences
        return download(self.invoice.url)


class AccountingItemOutflow(AccountingItemFlow):
    """Represents AccountingItemOutflow model."""

    exp = models.CharField(
        max_length=1,
        choices=ExpenseChoices.choices,
        verbose_name=_("Type"),
        help_text=_("The outflow category"),
    )

    balance = models.CharField(
        max_length=1,
        choices=BalanceChoices.choices,
        verbose_name=_("Balance"),
        help_text=_("Enter how spending is allocated in the budget"),
        null=True,
        blank=False,
    )


class AccountingItemInflow(AccountingItemFlow):
    """Represents AccountingItemInflow model."""


class DiscountType(models.TextChoices):
    """Represents DiscountType model."""

    STANDARD = "a", _("Standard")
    PLAYAGAIN = "p", _("Play Again")
    FRIEND = "f", _("Friend")
    INFLUENCER = "I", _("Influencer")
    GIFT = "g", _("Gift")
    EASYVEREIN_MEMBER = "m", _("Association member")
    EASYVEREIN_DEPARTMENT = "d", _("Department member")
    AGE = "y", _("Age")


class Discount(UuidMixin, OrderMixin, BaseModel):
    """Represents Discount model."""

    MAX_PERCENTAGE: ClassVar[int] = 100

    name = models.CharField(max_length=100, help_text=_("Name of the discount - internal use"))

    runs = models.ManyToManyField(
        Run,
        related_name="discounts",
        blank=True,
        help_text=_("Select the sessions for which the discount is active"),
        verbose_name=_("Sessions"),
    )

    value = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(Decimal("0.00"))],
        help_text=_("The discount value; it will be deducted from the total registration fee"),
    )

    percentage = models.BooleanField(
        default=False,
        verbose_name=_("As percentage"),
        help_text=_(
            "If checked, the value is a percentage (at most 100) of the ticket price, and of the paid options if so "
            "configured, instead of an amount"
        ),
    )

    max_redeem = models.IntegerField(
        help_text=_("The maximum number of uses (0 for unlimited uses)"),
    )

    cod = models.CharField(
        max_length=12,
        default=my_uuid_short,
        verbose_name=_("Code"),
        help_text=_("Unique promotional code to share with participants for use during registration"),
    )

    typ = models.CharField(
        max_length=1,
        choices=DiscountType.choices,
        verbose_name=_("Type"),
        help_text=_(
            "The type of discount: standard, play again (only available to those who have already played this event)",
        ),
    )

    visible = models.BooleanField(
        default=False,
        help_text=_("Enter whether the discount is visible and usable by participants"),
    )

    only_reg = models.BooleanField(
        default=True,
        help_text=_(
            "Whether the discount can be used only on new enrollment, or whether it "
            "can be used by already registered participants.",
        ),
    )

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="discounts", null=True)

    number = models.IntegerField()

    # Values used only by some discount types (min_age and max_age for age discounts)
    additionals = models.JSONField(default=dict, blank=True, editable=False)

    class Meta:
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["event", "number", "deleted"],
                name="unique_discount_with_optional",
            ),
            UniqueConstraint(
                fields=["event", "number"],
                condition=Q(deleted=None),
                name="unique_discount_without_optional",
            ),
        ]

    def __str__(self) -> str:
        """Return string representation with name, type, value and optional currency symbol."""
        # noinspection PyUnresolvedReferences
        s = f"{self.name} ({self.get_typ_display()}) {self.display_value}"

        # Append currency symbol to amounts, if associated with an event
        if self.event and not self.percentage:
            # noinspection PyUnresolvedReferences
            s += self.event.association.get_currency_symbol()
        return s

    @property
    def min_age(self) -> int | None:
        """Return the minimum age of an age discount, if set."""
        return self.additionals.get("min_age")

    @property
    def max_age(self) -> int | None:
        """Return the maximum age of an age discount, if set."""
        return self.additionals.get("max_age")

    @property
    def display_value(self) -> str:
        """Return the value, followed by the percent sign for percentages."""
        return f"{Decimal(self.value).normalize():f}%" if self.percentage else str(self.value)

    @property
    def initial_deduction(self) -> Decimal:
        """Return the value of a new accounting item: percentages are computed by the accounting update."""
        return Decimal(0) if self.percentage else self.value

    def show(self) -> dict:
        """Return dictionary representation with value, display_value, max_redeem, and name attributes."""
        js = {"value": self.value, "display_value": self.display_value, "max_redeem": self.max_redeem}
        for s in ["name"]:
            self.upd_js_attr(js, s)
        return js

    def show_event(self) -> str:
        """Return comma-separated list of all associated runs."""
        return ", ".join([str(c) for c in self.runs.all()])

    def clean(self) -> None:
        """Check the maximum of a percentage, and uniqueness of discount code across runs."""
        if self.percentage and self.value is not None and self.value > self.MAX_PERCENTAGE:
            raise ValidationError({"value": _("The percentage cannot exceed 100")})
        if self.pk:
            conflict = (
                Discount.objects.filter(cod=self.cod, runs__in=self.runs.all()).exclude(pk=self.pk).distinct().exists()
            )
            if conflict:
                raise ValidationError(
                    {"cod": _("This discount code is already used in one or more of the selected sessions")}
                )


class AccountingItemDiscount(AccountingItem):
    """Represents AccountingItemDiscount model."""

    # The member is taken from the registration
    member = None

    registration = models.ForeignKey(Registration, on_delete=models.CASCADE, related_name="discount_items")

    disc = models.ForeignKey(Discount, on_delete=models.CASCADE, related_name="accounting_items")

    @property
    def deducted(self) -> Decimal:
        """Return the amount deducted: computed on the registration for percentages, else the discount value."""
        if self.disc.percentage:
            return self.value
        return self.disc.value

    class Meta:
        constraints: ClassVar[list] = [
            UniqueConstraint(
                fields=["registration", "disc", "deleted"],
                name="unique_accounting_item_discount_with_optional",
            ),
            UniqueConstraint(
                fields=["registration", "disc"],
                condition=Q(deleted=None),
                name="unique_accounting_item_discount_without_optional",
            ),
        ]

    def __str__(self) -> str:
        """Return string representation with registration member, run and value.

        Used to build the search field on save: loads registration member and run if not already fetched.
        """
        return f"Discount - {self.registration.member} - {self.registration.run} - {self.value}"


class CollectionStatus(models.TextChoices):
    """Represents CollectionStatus model."""

    OPEN = "o", _("Open")
    DONE = "d", _("Closed")
    PAYED = "p", _("Delivered")


class Collection(UuidMixin, BaseModel):
    """Represents Collection model."""

    name = models.CharField(max_length=100, null=True)

    status = models.CharField(max_length=1, choices=CollectionStatus.choices, default=CollectionStatus.OPEN)

    contribute_code = models.CharField(max_length=16, null=True, db_index=True)

    redeem_code = models.CharField(max_length=16, null=True, db_index=True)

    member = models.ForeignKey(
        Member,
        on_delete=models.CASCADE,
        related_name="collections_received",
        null=True,
        blank=True,
    )

    run = models.ForeignKey(
        Run, on_delete=models.CASCADE, related_name="collections_runs", null=True, blank=True, verbose_name=_("Event")
    )

    organizer = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="collections_created")

    total = models.IntegerField(default=0)

    association = models.ForeignKey(Association, on_delete=models.CASCADE)

    def __str__(self) -> str:
        """Return string representation based on member or name."""
        # Return member-based or name-based description
        if self.member:
            return f"Colletta per {self.member}"
        return f"Colletta per {self.name}"

    def display_member(self) -> str:
        """Return member's display name if exists, otherwise return name."""
        # Return member's display name if member exists
        if self.member:
            # noinspection PyUnresolvedReferences
            return self.member.display_member()
        return self.name

    def unique_contribute_code(self) -> None:
        """Generate a unique contribute code for the collection."""
        # Try up to 5 times to generate a unique code
        for _attempt in range(5):
            generated_code = generate_id(16)

            # Check if the generated code is already in use
            if not Collection.objects.filter(contribute_code=generated_code).exists():
                self.contribute_code = generated_code
                return

        # If all attempts failed, raise an error
        msg = "Too many attempts to generate the code"
        raise ValueError(msg)

    def unique_redeem_code(self) -> None:
        """Generate a unique redeem code for the collection."""
        # Try up to 5 attempts to generate a unique code
        max_attempts = 5
        for _attempt_number in range(max_attempts):
            generated_code = generate_id(16)
            # Check if the generated code is already in use
            if not Collection.objects.filter(redeem_code=generated_code).exists():
                self.redeem_code = generated_code
                return
        # Raise error if unable to generate unique code after max attempts
        msg = "Too many attempts to generate the code"
        raise ValueError(msg)


class AccountingItemCollection(AccountingItem):
    """Represents AccountingItemCollection model."""

    collection = models.ForeignKey(Collection, on_delete=models.CASCADE, related_name="collection_gifts")


class RefundStatus(models.TextChoices):
    """Represents RefundStatus model."""

    REQUEST = "r", _("Request")
    PAYED = "p", _("Delivered")


class RefundRequest(UuidMixin, BaseModel):
    """Represents RefundRequest model."""

    search = models.CharField(max_length=200, editable=False)

    member = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="refund_requests")

    status = models.CharField(max_length=1, choices=RefundStatus.choices, default=RefundStatus.REQUEST, db_index=True)

    details = models.TextField(
        max_length=2000,
        verbose_name=_("Details"),
        help_text=_(
            "Enter all references of how you want your refund to be paid  (ex: IBAN and "
            "full bank details, paypal link, etc)",
        ),
    )

    value = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        verbose_name=_("Refund"),
        help_text=_("Enter the amount of reimbursement desired"),
        validators=[MinValueValidator(Decimal("0.01"))],
    )

    association = models.ForeignKey(Association, on_delete=models.CASCADE)

    def __str__(self) -> str:
        """Return string representation with member name."""
        return f"Refund request of {self.member}"

    # ## Workshops


class RecordAccounting(BaseModel):
    """Represents RecordAccounting model."""

    run = models.ForeignKey(
        Run, on_delete=models.CASCADE, related_name="rec_accs", null=True, blank=True, verbose_name=_("Event")
    )

    association = models.ForeignKey(Association, on_delete=models.CASCADE, related_name="rec_accs")

    global_sum = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name=_("Global balance"))

    bank_sum = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name=_("Overall balance"))
