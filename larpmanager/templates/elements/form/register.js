{% load tz show_tags static  i18n %}

{{ form.unavail|json_script:"unavail" }}
{{ form.no_percentage_discount_fields|json_script:"no_percentage_discount_fields" }}

<script nonce="{{ csp_nonce }}">

var unavail = JSON.parse(document.getElementById('unavail').textContent);

// Only the answers to questions may be reduced by the percentage discounts (not surcharges or instalments), except these
var no_percentage_discount_fields = JSON.parse(document.getElementById('no_percentage_discount_fields').textContent || '[]');

function percentage_discountable(field_name) {
    return String(field_name).startsWith('que_') && no_percentage_discount_fields.indexOf(field_name) === -1;
}

var hide_unavailable = {{ hide_unavailable | yesno:"true,false" }};

{% if not gift %}

    var discount_url = '{% url "discount" run.get_slug %}';
    var discount_list_url  = '{% url "discount_list" run.get_slug %}';

    var discount_apply = '{{ discount_apply }}';

{% endif %}

var mandatory = {{ form.mandatory | script_json }};

var sections = {{ form.sections | script_json }};

var tokens = parseLocalNum("{{ member.tokens }}");
var credit = parseLocalNum("{{ member.credit }}");
var tot_payed = parseLocalNum("{{ tot_payed }}");

var tickets_map = {{ form.tickets_map | script_json }};

var ticket_price = {% if form.ticket_price %}{{ form.ticket_price }}{% else %}0{% endif %};

function parseLocalNum(num) {
    return +(num.replace(",", "."));
}

var submitted = {{ submitted | script_json }};

 // currency symbol escaped, so symbols like "$" are not read as regex anchors
 var currency_regex = '{{ currency_symbol|escapejs }}'.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
 var price_regex = new RegExp('(-?\\d+(?:\\.\\d+)?)' + currency_regex, 'g');

 function get_price(s) {
     found = s.match(price_regex);
            if (!found) return 0;
    v = parseFloat(found[0].replace("{{ currency_symbol|escapejs }}", ""));
    return v;
 }

 // Price of a radio/checkbox option: read from its price badge when the option is a card,
 // so that digits in the option name (e.g. "2" followed by "40€") are not taken as part of the price
 function get_option_price(label) {
    var badge = label.find('.opt-card-price');
    return get_price(badge.length ? badge.first().text() : label.text());
 }

 function grey_poor(k) {
    k = '#id_' + k;
    var def = $(k + ' option:selected');
    var v = get_price(def.text());
    if (v == 0) return;
    var kk = def.attr('value');
    $(k + ' option').each(function(index, value) {
        var w = get_price($(this).text());
        if (w < v) $(this).attr('disabled','disabled');
    });

 }

var diss = '-------';

window.addEventListener('DOMContentLoaded', function() {
$(document).ready(function(){

    if (!("ticket" in submitted) || !(submitted["ticket"])) {
        // force to select a ticket if not selected
        var dis = $('#id_ticket option').length == 1;
        $('#confirm').prop('disabled', !dis);
    }

    Object.entries(unavail).forEach(([question, values]) => {
        // console.log(question);
        // console.log(values);
        values.forEach(value => {
            const selectorPrefix = '#id_que_' + question + '_tr ';
            if (hide_unavailable) {
                $(selectorPrefix + 'option[value="' + value + '"]').remove();
                $(selectorPrefix + 'input[type="checkbox"][value="' + value + '"]').closest('label').remove();
            } else {
                $(selectorPrefix + 'option[value="' + value + '"]').prop("disabled", true);
                $(selectorPrefix + 'input[type="checkbox"][value="' + value + '"]')
                    .prop("disabled", true)
                    .addClass("unavail");
            }
        });
    });

    for (const el of ['id_quotas', 'id_ticket']) {
        if ( $( "#" + el ).length ) mandatory.unshift(el);
    }

    $('select').each(function(index, value) {
        var nm = $(this).attr('id').replace("id_", "");

        // skip in only one option
        if ($(this).find('option').length == 1) return;

        // skip if the value was submitted in a previous POST
        if ((nm in submitted) && submitted[nm]) return;

        $(this).prepend('<option selected="true" disabled="disabled">' + diss + '</option>');
    });

    {% if payment_lock %}
        $('select').each(function(index, value) {
            var nm = $(this).attr('id').replace("id_", "");
            grey_poor(nm);
        });
    {% endif %}

    $('select,input').on('change', function() {
        $('#riepilogo').hide(500);
    });

    $('#confirm').on('click', function() {
        if (!check_mandatory()) return;

        var s = $('select[name =\"signup\"] option:selected').val();

        var fee = get_fee_parts();
        var sum = fee.sum - update_discount_rows(fee);
        sum = Math.round(sum * 100) / 100;

        // The registration fee is never negative, also with discounts per unit
        sum = Math.max(0, sum);

        var selected_ticket = $('#id_ticket').val() || $('input[name="ticket"]:checked').val();
        var mem_amount = window['texts']['mem_amount'] || 0;
        if (window['texts']['mem_exempt'] && window['texts']['mem_exempt'].includes(selected_ticket)) {
            mem_amount = 0;
        }
        sum += mem_amount;

        total = sum;

        if (tot_payed > 0) {
            sum = Math.max(0, sum - tot_payed);
        }
        var credit_u = 0;
        if (credit > 0) {
            credit_u = Math.min(sum, credit);
            sum -= credit_u;
        }
        var token_u = 0;
        if (tokens > 0) {
            token_u = Math.min(sum, tokens);
            sum -= token_u;
        }

        $('#riepilogo table .riep').remove();

        tx = "";

        if (total > 0)
            tx += "<tr class='riep'><td>" + window['texts']['upd'] + ": <b>" + total + "{{ currency_symbol }}</b>.";

        if (window['texts']['mem'] && mem_amount)
            tx += " (" + window['texts']['mem'] + " <b>" + mem_amount + "{{ currency_symbol }}</b>)";

        if (tot_payed > 0)
            tx += " " + "" + window['texts']['alr'] + ": <b>" + tot_payed + "{{ currency_symbol }}</b>.";
        if (credit_u > 0)
            tx += " " + "" + window['texts']['cre'] + ": <b>" + credit_u + "</b>.";
        if (token_u > 0)
            tx += " " + "" + window['texts']['tok'] + ": <b>" + token_u + "</b>.";

        tx += "</td></tr>";

        if (window['texts']['ext'] && total > 0)
            tx += "<tr class='riep'><td>" + window['texts']['ext'] + "</td></tr>";

        {% if not no_provisional %}
        if (window['texts']['payment'] && sum > 0 && tot_payed == 0)
            tx += "<tr class='riep'><td>" + window['texts']['pro'] + "</td></tr>";
        {% endif %}

        $('#riepilogo table > tbody:first-child > tr:first-child').after(tx);

        if ($('#riepilogo table tr').length === 1) {
            $('#register_go').click();
        } else {
            $('#riepilogo').show(200);
            setTimeout(() => jump_to($('#riepilogo')), 300);
        }
    });

    $('select').on('change', function() {
        $('#riepilogo').hide(500);
    });

    {% if not gift %}

        {% if features.discount and 'waiting' not in run_status %}

            show_discount_list();

            if (discount_apply.length > 0) {
                $('#id_discount').val(discount_apply)
                discount_go();
            }

        {% endif %}

        $('#discount_go').on('click', function() {
            $('#riepilogo').hide(500);
            try { discount_go();} catch (e) { console.log(e.message);}
            return false;
        });

    {% endif %}

    $('#id_ticket').on('change', function() {
        $('#confirm').prop('disabled', false);
        check_tickets_map();
    });

    check_tickets_map();

    // On the document, so it runs after the handlers of the single fields
    $(document).on('change input', 'select, input', function() {
        update_discount_rows(get_fee_parts());
    });

});

// Price of the current selections, with the ticket and options parts the percentage discounts may reduce
function get_fee_parts() {
    var sum = ticket_price;
    var price_map = {};

    $('select').each(function() {
        var sel = $(this).val();
        if (!sel) return;

        var text = $(this).find(":selected").text();
        var price = get_price(text);

        price_map[this.id] = price; // usa this.id
        sum += price;
    });

    // check additionals
    const additionals = $("#id_additionals");
    if (additionals.length && additionals.val()) {
        const addTickets = parseInt(additionals.val());
        let ticketUnitPrice = price_map["id_ticket"];
        if (ticketUnitPrice === undefined) {
            // ticket may use radio buttons (v20+) instead of select
            const checkedTicket = $('input[name="ticket"]:checked');
            if (checkedTicket.length) {
                ticketUnitPrice = get_option_price(checkedTicket.closest('label'));
            }
        }
        if (ticketUnitPrice) {
            sum += ticketUnitPrice * addTickets;
        }
    }

    // Ticket price and the paid options that percentage discounts may reduce, kept apart as base of the percentage discounts
    var ticket_part = price_map["id_ticket"];
    var options_part = 0;
    $('select').each(function() {
        if (this.id === "id_ticket" || !price_map[this.id]) return;
        if (percentage_discountable(this.id.replace("id_", ""))) options_part += price_map[this.id];
    });

    $('input:checked').each(function () {
       var price = get_option_price($(this).parent());
       sum += price;
       if ($(this).attr('name') === 'ticket') {
           ticket_part = price;
       } else if (percentage_discountable($(this).attr('name'))) {
           options_part += price;
       }
    });

    // Options of read only questions are shown as text, with the price of the selection
    $('.plot[data-price]').each(function () {
       var price = parseFloat($(this).data('price')) || 0;
       sum += price;
       if (percentage_discountable($(this).data('name'))) options_part += price;
    });
    if (ticket_part === undefined) ticket_part = ticket_price;

    // Quantity questions with a unit price
    $('input.quantity-input[data-unit-price]').each(function () {
       var quantity = parseInt($(this).val()) || 0;
       // Charged at most up to the maximum quantity, as on the server
       var max_quantity = parseInt($(this).attr('max')) || 0;
       if (max_quantity > 0) quantity = Math.min(quantity, max_quantity);
       if (quantity <= 0) return;
       var amount = Math.round(quantity * (parseFloat($(this).data('unit-price')) || 0) * 100) / 100;
       sum += amount;
       // Priced quantities are options too for the percentage discounts, as on the server
       if (percentage_discountable($(this).attr('name'))) options_part += amount;
    });

    $('#id_pay_what').each(function(index, value) {
       sum += parseInt($(this).val()) || 0;
    });

    return {sum: sum, ticket_part: ticket_part, options_part: options_part};
}

// Uuid of the selected ticket (select or radio group)
function get_selected_ticket() {
    return $('#id_ticket').val() || $('input[name="ticket"]:checked').val() || '';
}

// Show only the discounts that apply to the selected ticket, and return their amounts
function get_applied_discounts() {
    var ticket = get_selected_ticket();
    var applied = $('.discount_ac').filter(function() {
       var excluded = ticket && String($(this).data('excluded-tickets') || '').split(',').indexOf(ticket) !== -1;
       $(this).closest('tr').toggle(!excluded);
       return !excluded;
    });
    $('#discount_riep').toggle(applied.length > 0);
    return applied;
}

// Write the amount deducted by each percentage discount in its row, and return the total of all discounts
function update_discount_rows(fee) {
    // Discounts given as amount first, then the percentage discounts on what is left
    var applied = get_applied_discounts();
    var amount_discounts = 0;
    applied.each(function(index, value) {
       if ($(this).data('kind') === 'percentage') return;
       amount_discounts += parseFloat($(this).html()) || 0;
    });
    // All together the percentages never deduct more than their base, as on the server
    var percentage_deducted = 0;
    applied.filter('[data-kind="percentage"]').each(function(index, value) {
       var base = fee.ticket_part + (String($(this).data('options')) === 'true' ? fee.options_part : 0);
       base = Math.max(0, base - amount_discounts);
       var amount = Math.round(base * (parseFloat($(this).data('percent')) || 0)) / 100;
       amount = Math.min(amount, Math.max(0, base - percentage_deducted));
       percentage_deducted += amount;
       $(this).text(amount.toFixed(2));
    });
    return amount_discounts + percentage_deducted;
}

{% include "elements/form/mandatory.js" %}

function check_mandatory() {
    return check_mandatory_fields(mandatory, sections);
}

function check_tickets_map() {
    var sel = get_selected_ticket() || 0;

    $.each(tickets_map, function(index, value) {
        toggle_question($('#id_' + index), $.inArray(sel, value) !== -1);
    });

    $('table.section').each(function(index, value) {
        section = $(this).attr("section");

        if ($(this).find('tr:not(.not-required)').length == 0) {
            $('.sec_' + section).hide();
            $('.head_' + section).hide();
        } else {
            $('.head_' + section).show();
        }
    });
}

$('#register_go').on('click', function() {

    if (!check_mandatory()) return false;

    $('input:checked').each(function () {
        $(this).prop('disabled', false);
    });

    return true;
});

{% if not gift %}

function show_discount_list(rep=true) {

    $.get({
        url: discount_list_url,
        success: function(data) {

            var rowCount = $('#discount_tbl tr').length;
            $('#discount_tbl tr:gt(0)').remove();
            for (var i = 0; i < data.lst.length; i++) {
                var el = data.lst[i];

                var percent = el.percent ? ' (' + parseFloat(el.percent) + '%)' : '';
                $('#discount_tbl tr:last').after('<tr><td>{0}{3}</td><td><span class="discount_ac" data-kind="{4}" data-percent="{5}" data-options="{6}" data-excluded-tickets="{7}">{1}</span>{{ currency_symbol }}</td><td>{2}</td></tr>'.format(el.name, el.value, el.expires, percent, el.kind || 'amount', el.percent || 0, el.options ? 'true' : 'false', (el.excluded_tickets || []).join(',')));
            }

            update_discount_rows(get_fee_parts());

            if (data.lst.length == 0) return;

            if (rowCount != $('#discount_tbl tr').length)
                $('#riepilogo').hide(500);
        }
    });

    if (rep) setTimeout(show_discount_list, 60000);
}

function discount_go() {

    var csrftoken = $('input[name="csrfmiddlewaretoken"]').val();

    var data = {cod: $('#id_discount').val(), 'csrfmiddlewaretoken': csrftoken};

    $.ajax({
        type: "POST",
        url: discount_url,
        data: data,
        success: function(data) {
            $('#id_discount').val("")

            var el = $('#discount_res');
            el.html(data.msg);
            el.show(200);
            if (data.res != "ok") { setTimeout(function() { el.hide(500); }, 2000);  el.removeClass('success'); return; }

            setTimeout(function() { el.hide(500); }, 10000);
            el.addClass('success');
            show_discount_list(false);
        }
    });
}

{% endif %}

});

</script>
