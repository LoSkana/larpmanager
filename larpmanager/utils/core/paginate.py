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
from decimal import Decimal
from typing import Any

from django.core.exceptions import FieldDoesNotExist
from django.db.models import (
    Case,
    DecimalField,
    ExpressionWrapper,
    F,
    IntegerField,
    Model,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Cast, Coalesce
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import conditional_escape
from django.utils.translation import gettext_lazy as _

from larpmanager.models.accounting import (
    AccountingItem,
    AccountingItemExpense,
    AccountingItemPayment,
    AccountingItemTransaction,
    OtherChoices,
    PaymentInvoice,
    PaymentStatus,
    RefundRequest,
)
from larpmanager.models.member import Membership

logger = logging.getLogger(__name__)

# ColumnControl search logic mapped to (ORM lookup, negated); unknown logics fall back to contains
_SEARCH_LOGIC_LOOKUPS = {
    "contains": ("icontains", False),
    "notContains": ("icontains", True),
    "equal": ("iexact", False),
    "notEqual": ("iexact", True),
    "starts": ("istartswith", False),
    "ends": ("iendswith", False),
}


def paginate(
    request: HttpRequest,
    context: dict,
    pagination_model: type[Model],
    template_name: str,
    edit_view_name: str,
    *,
    is_executive: bool = True,
) -> HttpResponse | JsonResponse:
    """Handle pagination for DataTables AJAX requests and initial page rendering.

    This function serves dual purposes:
    1. Renders the initial template with table configuration for GET requests
    2. Returns JSON data for DataTables AJAX pagination for POST requests

    Args:
        request: The HTTP request object containing method and POST data
        context: Template context dictionary containing association/run data
        pagination_model: The Django model class to paginate
        template_name: Template path for initial page rendering
        edit_view_name: View name used for generating edit URLs
        is_executive: Whether this is an organization-wide view (True) or event-specific (False)

    Returns:
        HttpResponse: Rendered template for GET requests
        JsonResponse: DataTables-formatted JSON for POST requests

    """
    model_queryset = pagination_model.objects
    # Extract model name for table identification
    # noinspection PyProtectedMember
    model_name = pagination_model._meta.model_name  # noqa: SLF001  # Django model metadata

    # Handle initial page load (GET request)
    if request.method != "POST":
        # Generate unique table name based on context
        if is_executive:
            context["table_name"] = f"{model_name}_{context['association_id']}"
        else:
            context["table_name"] = f"{model_name}_{context['run'].get_slug()}"

        # Callback columns without a DB path cannot be sorted or searched
        field_db_paths = context.get("field_db_paths", {})
        context["unsortable_fields"] = [
            field_name for field_name in context.get("callbacks", {}) if field_name not in field_db_paths
        ]

        return render(request, template_name, context)

    # Handle DataTables AJAX request (POST)
    # Extract draw parameter for DataTables synchronization
    datatables_draw = int(request.POST.get("draw", 0))

    # Get filtered elements and count based on search/filter criteria
    filtered_elements, filtered_records_count = _get_elements_query(
        model_queryset,
        context,
        request,
        pagination_model,
        is_executive=is_executive,
    )

    # Get total count of all records (unfiltered)
    total_records_count = pagination_model.objects.count()

    # Get delete view name if provided in context
    delete_view_name = context.get("delete_view")
    # Transform elements into DataTables-compatible format
    datatables_rows = _prepare_data_json(
        context, filtered_elements, edit_view_name, is_executive=is_executive, delete_view=delete_view_name
    )

    # Return DataTables-expected JSON response
    return JsonResponse(
        {
            "draw": datatables_draw,
            "recordsTotal": total_records_count,
            "recordsFiltered": filtered_records_count,
            "data": datatables_rows,
        },
    )


def _get_filter_field(field_names: list[str], target_field: str, context: dict) -> str:
    """Determine the correct filter path for a field.

    Args:
        field_names: List of field names available on the model
        target_field: Target field name to filter by
        context: Context dictionary containing potential selrel field

    Returns:
        Filter path string (e.g., 'field' or 'relation__field')

    """
    if target_field in field_names:
        return target_field

    # Handle ForeignKey _id suffix
    if target_field.endswith("_id"):
        base_field = target_field[:-3]  # Remove "_id" suffix
        if base_field in field_names:
            # Django allows filtering by ForeignKey ID using _id suffix
            return target_field

    # Use select_related field to build the filter path if available
    if "selrel" in context:
        selrel = context["selrel"]
        if isinstance(selrel, tuple):
            selrel = selrel[0]
        return f"{selrel}__{target_field}"

    return target_field


def _apply_run_filter(query_elements: QuerySet, field_names: list[str], context: dict) -> QuerySet:
    """Apply run/event filtering to queryset.

    Args:
        query_elements: Base queryset to filter
        field_names: List of field names available on the model
        context: Context dictionary containing run/event information

    Returns:
        Filtered queryset

    """
    if "run" in field_names:
        return query_elements.filter(run=context["run"])
    if "registration" in field_names:
        return query_elements.filter(registration__run=context["run"])
    if "event" in field_names:
        return query_elements.filter(event=context["event"])

    # Use select_related field if available
    if "selrel" in context:
        selrel = context["selrel"]
        if isinstance(selrel, tuple):
            selrel = selrel[0]
        return query_elements.filter(**{f"{selrel}__run": context["run"]})

    return query_elements


def _get_elements_query(
    cls: Any, context: dict, request: Any, model_type: Any, *, is_executive: bool = True
) -> tuple[Any, int]:
    """Get filtered and paginated query elements based on context and request parameters.

    Args:
        cls: The model class to query
        context: Context dictionary containing association ID, run, event, and other filters
        request: HTTP request object containing query parameters
        model_type: Model type for field inspection
        is_executive: Whether this is an executive (organization-wide) view or event-specific view

    Returns:
        tuple: (filtered_elements_queryset, total_filtered_count)

    """
    # Extract pagination and filtering parameters from request
    start_index, page_length, order_params, filter_params = _get_query_params(request)

    # Check which relation field exists on the model to determine filter path
    # noinspection PyProtectedMember
    field_names = [f.name for f in model_type._meta.get_fields()]  # noqa: SLF001  # Django model metadata

    # Determine the correct filter path for association_id and filter
    association_filter = _get_filter_field(field_names, "association_id", context)
    query_elements = cls.filter(**{association_filter: context["association_id"]})

    # Apply event-specific filtering for non-executive views
    if not is_executive and "run" in context:
        query_elements = _apply_run_filter(query_elements, field_names, context)

    # Filter out hidden elements if the model supports it
    # noinspection PyProtectedMember
    if "hide" in [f.name for f in model_type._meta.get_fields()]:  # noqa: SLF001  # Django model metadata
        query_elements = query_elements.filter(hide=False)

    # Apply select_related optimization if specified in context
    select_related_fields = context.get("selrel")
    if select_related_fields:
        for field in select_related_fields:
            query_elements = query_elements.select_related(field)

    # Apply any custom query modifications defined in context
    query_elements = _apply_custom_queries(context, query_elements, model_type)

    # Apply user-defined filters from the request
    query_elements = _set_filtering(context, query_elements, filter_params, field_names)

    # Count filtered records before applying pagination
    filtered_records_count = query_elements.count()

    # Apply ordering if specified in context
    ordering = _get_ordering(context, order_params)
    if ordering:
        query_elements = query_elements.order_by(*ordering)

    # Apply pagination using slice notation
    query_elements = query_elements[start_index : start_index + page_length]

    return query_elements, filtered_records_count


def _set_filtering(
    context: dict, queryset: QuerySet[Any], column_filters: dict, field_names: list[str]
) -> QuerySet[Any]:
    """Apply filtering to queryset elements based on provided filters.

    Args:
        context: Context dictionary containing fields and optional callbacks/afield
        queryset: Django queryset to filter
        column_filters: Dictionary mapping column indices to (search value, search logic) tuples
        field_names: List of field names available on the model

    Returns:
        Filtered queryset with applied search conditions

    """
    # Get field mapping configuration for search operations
    field_map = _get_field_map()

    # Process each filter condition from the request
    for index, filter_value in column_filters.items():
        # Client-supplied column index: skip non-numeric values
        try:
            column_index = int(index)
        except (TypeError, ValueError):
            continue

        # Column 0 is empty column for responsive expand, column 1 is the edit link; data starts at 2
        field_idx = column_index - 2
        if field_idx < 0 or field_idx >= len(context["fields"]):
            logger.debug("Column index out of bounds in _set_filtering: %s %s", column_filters, context["fields"])
            continue

        # Extract field and name from context fields
        field_name, _display_name = context["fields"][field_idx]

        field_db_paths = context.get("field_db_paths", {})
        # Explicit DB path override takes precedence
        if field_name in field_db_paths:
            search_fields = field_db_paths[field_name]
        # Handle special case for run field with search capability
        elif field_name == "run":
            field_name = "run__search"
            additional_field = context.get("afield")
            if additional_field:
                field_name = f"{additional_field}__{field_name}"
            # Use the constructed path directly, don't apply _get_filter_field
            filter_field = field_name
            search_fields = field_map.get(filter_field, [filter_field])
        # Callback fields without a DB path cannot be searched
        elif field_name in context.get("callbacks", {}):
            continue
        else:
            # Get the correct filter path (handles related fields via selrel)
            filter_field = _get_filter_field(field_names, field_name, context)
            # Map field to search fields using field_map or use as single field
            search_fields = field_map.get(filter_field, [filter_field])

        # Build OR query for all mapped fields with case-insensitive search
        search_value, search_logic = filter_value
        lookup, is_negated = _SEARCH_LOGIC_LOOKUPS.get(search_logic, ("icontains", False))
        q_filter = Q()
        for search_field in search_fields:
            # Choice fields are matched on their display label
            choice_codes = _get_choice_codes(queryset.model, search_field, search_value, lookup)
            if choice_codes is not None:
                q_filter |= Q(**{f"{search_field}__in": choice_codes})
            else:
                q_filter |= Q(**{f"{search_field}__{lookup}": search_value})

        # Apply the filter to the queryset
        queryset = queryset.exclude(q_filter) if is_negated else queryset.filter(q_filter)

    return queryset


def _get_ordering(context: dict, column_order: list) -> list[str]:
    """Get database ordering fields from DataTables column order specification.

    Args:
        context: Context dictionary containing 'fields' list and optional 'callbacks' dict
        column_order: List of column indices as strings, negative values indicate descending order

    Returns:
        List of Django ORM ordering field names with '-' prefix for descending order

    """
    ordering_fields = []

    # Get field mapping for any field name transformations
    field_map = _get_field_map()

    for column_index in column_order:
        # Convert client-supplied column index to integer, skip if invalid
        try:
            column_index_int = int(column_index)
        except (TypeError, ValueError):
            continue
        if not column_index_int:
            continue

        # Determine sort direction from sign of column index
        is_ascending = True
        if column_index_int < 0:
            is_ascending = False
            column_index_int = -column_index_int

        # Column 0 is empty column for responsive expand, column 1 is the edit link; data starts at 2
        field_idx = column_index_int - 2
        if field_idx < 0 or field_idx >= len(context["fields"]):
            logger.debug("Column index out of bounds in _get_ordering: %s %s", column_order, context["fields"])
            continue
        field_name, _display_name = context["fields"][field_idx]

        # Explicit DB path override takes precedence; callback fields without one cannot be sorted
        field_db_paths = context.get("field_db_paths", {})
        if field_name in field_db_paths:
            mapped_fields = field_db_paths[field_name]
        elif field_name in context.get("callbacks", {}):
            continue
        else:
            # Map field name if transformation exists, otherwise use as-is
            mapped_fields = field_map.get(field_name, [field_name])

        # Add ordering fields with proper direction prefix
        for mapped_field in mapped_fields:
            if is_ascending:
                ordering_fields.append(mapped_field)
            else:
                ordering_fields.append(f"-{mapped_field}")

    return ordering_fields


def _get_choice_codes(model: type[Model], field_path: str, search_value: str, lookup: str) -> list | None:
    """Return the choice codes whose label matches the search, or None if the path is not a choice field."""
    field = None
    for part in field_path.split("__"):
        try:
            # noinspection PyProtectedMember
            field = model._meta.get_field(part)  # noqa: SLF001  # Django model metadata
        except FieldDoesNotExist:
            return None
        if field.is_relation:
            model = field.related_model

    if field is None or field.is_relation or not field.choices:
        return None

    search_value = search_value.lower()
    matchers = {
        "iexact": lambda label: label == search_value,
        "istartswith": lambda label: label.startswith(search_value),
        "iendswith": lambda label: label.endswith(search_value),
    }
    matcher = matchers.get(lookup, lambda label: search_value in label)
    return [code for code, label in field.flatchoices if matcher(str(label).lower())]


def _get_field_map() -> dict[str, list[str]]:
    """Return field mapping for member-related queries."""
    return {"member": ["member__surname", "member__name"]}


def _get_query_params(request: HttpRequest) -> tuple[int, int, list[str], dict[str, tuple[str, str]]]:
    """Extract pagination, ordering, and filtering parameters from DataTables request.

    Args:
        request: HTTP request object containing POST data from DataTables.

    Returns:
        A tuple containing:
            - start: Starting record index for pagination
            - length: Number of records to return
            - order: List of column names with ordering prefixes ('-' for desc)
            - filters: Dictionary mapping column names to (search value, search logic) tuples

    """
    # Extract pagination parameters
    start = int(request.POST.get("start", 0))
    length = int(request.POST.get("length", 10))

    # Build ordering list from DataTables order parameters
    order = []
    for order_index in range(len(request.POST.getlist("order[0][column]"))):
        column_index = request.POST.get(f"order[{order_index}][column]")
        column_direction = request.POST.get(f"order[{order_index}][dir]")
        column_name = request.POST.get(f"columns[{column_index}][data]")

        # Add descending prefix if needed
        direction_prefix = "" if column_direction == "asc" else "-"
        order.append(direction_prefix + column_name)

    # Extract column-specific search filters
    filters = {}
    column_index = 0
    while True:
        column_name = request.POST.get(f"columns[{column_index}][data]")
        if column_name is None:
            break

        # Get ColumnControl search term and logic for this column
        search_value = request.POST.get(f"columns[{column_index}][columnControl][search][value]")
        if search_value:
            search_logic = request.POST.get(f"columns[{column_index}][columnControl][search][logic]", "contains")
            filters[column_name] = (search_value, search_logic)
        column_index += 1

    return start, length, order, filters


def _escape_cell(value: Any) -> Any:
    """Return a table cell value safe to be shown as HTML: numbers and markup built with format_html are kept."""
    return value if isinstance(value, int | float) else conditional_escape(value)


def _prepare_data_json(
    context: dict, elements: list, edit_view: str, *, is_executive: bool = True, delete_view: str | None = None
) -> list[dict[str, str]]:
    """Prepare data for JSON response in DataTables format.

    Args:
        context: Context dictionary containing fields, callbacks, and optionally run
        elements: List of model objects to process
        edit_view: View name for generating edit URLs
        is_executive: Whether to use executive view URLs (True) or organization view URLs (False)
        delete_view: Optional view name for generating delete URLs

    Returns:
        List of dictionaries where each dict represents a row with string keys
        corresponding to column indices and HTML/text values

    """
    table_rows_data = []

    # Prepare localized button text
    edit_label = _("Edit")
    delete_label = _("Delete")

    # Map field names to lambda functions for data extraction and formatting
    field_to_formatter = {
        "created": lambda model_object: timezone.localtime(model_object.created).strftime("%d/%m/%Y"),
        "payment_date": lambda model_object: (
            model_object.payment_date.strftime("%d/%m/%Y") if model_object.payment_date else ""
        ),
        "member": lambda model_object: str(model_object.member),
        "run": lambda model_object: str(model_object.run) if model_object.run else "",
        "descr": lambda model_object: str(model_object.descr),
        # Convert decimal values to int if they're whole numbers, otherwise keep as string
        "value": lambda model_object: (
            int(model_object.value)
            if model_object.value == model_object.value.to_integral()
            else str(model_object.value)
        ),
        "details": lambda model_object: str(model_object.details),
        "credits": lambda model_object: (
            int(model_object.credits)
            if model_object.credits == model_object.credits.to_integral()
            else str(model_object.credits)
        ),
        "info": lambda model_object: str(model_object.info) if model_object.info else "",
        "vat_ticket": lambda model_object: round(float(model_object.vat_ticket), 2),
        "vat_options": lambda model_object: round(float(model_object.vat_options), 2),
        "operation_type": lambda model_object: str(model_object.operation_type),
        "element_name": lambda model_object: str(model_object.element_name),
    }

    # Allow custom field callbacks to override default mappings
    if "callbacks" in context:
        field_to_formatter.update(context["callbacks"])

    # Check if page must be readonly in events (if parameter is not present, default to False)
    readonly_event = context.get("readonly_event", False)

    # Process each element and build row data
    for model_object in elements:
        edit_text = ""
        # Check if page must be readonly in events
        if (not readonly_event) and (hasattr(model_object, "uuid")):
            # Generate edit url (in orga need to add event slug)
            if is_executive:
                edit_url = reverse(edit_view, args=[model_object.uuid])
            else:
                edit_url = reverse(edit_view, args=[context["run"].get_slug(), model_object.uuid])
            edit_text = f'<a href="{edit_url}" qtip="{edit_label}"><i class="fas fa-edit"></i></a>'
        # Column 0 is the empty column for responsive expand; column 1 is the edit link
        row_data = {"0": "", "1": edit_text}

        # Add data for each configured field, starting from column 2
        for column_index, (field_name, _field_label) in enumerate(context["fields"], start=2):
            if field_name in field_to_formatter:
                value = field_to_formatter[field_name](model_object)
            else:
                # Default: try to get attribute from model, convert to string
                value = getattr(model_object, field_name, "")
                value = str(value) if value is not None else ""
            row_data[str(column_index)] = _escape_cell(value)

        # Add delete button if delete_view is provided
        if delete_view:
            # Add delete button in the last column
            last_column = str(len(context["fields"]) + 2)

            # Check if page must be readonly in events
            if readonly_event:
                row_data[last_column] = ""
            else:
                delete_url = (
                    reverse(delete_view, args=[model_object.uuid])
                    if is_executive
                    else reverse(delete_view, args=[context["run"].get_slug(), model_object.uuid])
                )
                row_data[last_column] = (
                    f'<a href="{delete_url}" qtip="{delete_label}" class="only_new_v18"><i class="fas fa-trash"></i></a>'
                )

        table_rows_data.append(row_data)

    return table_rows_data


def _apply_custom_queries(context: dict, elements: QuerySet, typ: type[Model]) -> QuerySet:
    """Apply custom queries and optimizations based on model type.

    Args:
        context: Context dictionary containing request data and parameters
        elements: Base queryset to apply modifications to
        typ: Model class type to determine which optimizations to apply

    Returns:
        Modified queryset with applied select_related, prefetch_related,
        annotations, and ordering based on the model type

    """
    # Apply select_related optimization for AccountingItem and subclasses
    if issubclass(typ, AccountingItem):
        elements = elements.select_related("member")

    # Handle AccountingItemExpense with member relation and approval-based ordering
    if issubclass(typ, AccountingItemExpense):
        elements = elements.select_related("member").order_by("is_approved", "-created")

    # Handle PaymentInvoice with submission status annotation and ordering
    elif issubclass(typ, PaymentInvoice):
        elements = elements.annotate(
            is_submitted=Case(
                When(status=PaymentStatus.SUBMITTED, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            ),
        )
        elements = elements.order_by("is_submitted", "-created")

    # Handle RefundRequest with membership prefetch and credit annotation
    elif issubclass(typ, RefundRequest):
        elements = elements.prefetch_related("member__memberships")
        elements = elements.order_by("-status", "-updated")

        # Subquery to get the latest membership credit for each member
        latest_membership_subquery = Membership.objects.filter(
            member_id=OuterRef("member_id"),
            association_id=context["association_id"],
        ).order_by("id")[:1]
        elements = elements.annotate(credits=Subquery(latest_membership_subquery.values("credit")))

    # Handle AccountingItemPayment with transaction calculations
    elif issubclass(typ, AccountingItemPayment):
        # Get field definition for proper decimal handling
        # noinspection PyUnresolvedReferences, PyProtectedMember
        value_field = AccountingItemPayment._meta.get_field("value")  # noqa: SLF001  # Django model metadata
        decimal_field = DecimalField(max_digits=value_field.max_digits, decimal_places=value_field.decimal_places)

        # Define zero value with proper decimal field type
        zero_value = Value(Decimal(0), output_field=decimal_field)

        # Subquery to calculate total transaction value per invoice
        transaction_total_subquery = (
            AccountingItemTransaction.objects.filter(inv_id=OuterRef("inv_id"))
            .values("inv_id")
            .annotate(total=Coalesce(Cast(F("value"), output_field=decimal_field), zero_value))
            .values("total")[:1]
        )

        transaction_total = Subquery(transaction_total_subquery, output_field=decimal_field)

        # Annotate with transaction totals and net calculations
        elements = elements.annotate(
            trans=Coalesce(transaction_total, zero_value),
            net=ExpressionWrapper(F("value") - Coalesce(transaction_total, zero_value), output_field=decimal_field),
        )
    # Default ordering for other model types
    else:
        elements = elements.order_by("-created")

    # Apply subtype-specific filters based on context
    subtype = context.get("subtype")
    if subtype == "credits":
        elements = elements.filter(oth=OtherChoices.CREDIT)
    elif subtype == "tokens":
        elements = elements.filter(oth=OtherChoices.TOKEN)

    return elements


def exe_paginate(
    request: HttpRequest,
    context: dict,
    pagination_model: type[Model],
    template_name: str,
    edit_view_name: str,
) -> HttpResponse:
    """Paginate content for organization-wide executive views."""
    return paginate(request, context, pagination_model, template_name, edit_view_name, is_executive=True)


def orga_paginate(
    request: HttpRequest,
    context: dict,
    pagination_model: type[Model],
    template_name: str,
    edit_view_name: str,
) -> HttpResponse:
    """Paginate items for organization views."""
    return paginate(request, context, pagination_model, template_name, edit_view_name, is_executive=False)
