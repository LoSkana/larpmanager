{% load i18n %}

<script nonce="{{ csp_nonce }}">

const editUrl = "{% url 'orga_characters_new' run.get_slug %}";

{% if edit_uuid %}
    var edit_uuid = '{{ edit_uuid }}';
{% else %}
    var edit_uuid = '';
{% endif %}

window.addEventListener('DOMContentLoaded', function() {

    var already = [];

    function add_role(ch_id, ch_name, ch_uuid) {
        var urlId = ch_uuid || ch_id;
        charUrl = editUrl.replace(/\/new\/$/, `/${urlId}/edit/`);;

        var html = `
        <tr id="id_char_role_{0}_tr">
            <th>
                <a href="{2}"><label>{1}</label></a>
            </th>
            <td>
                <p>
                    <a href="#" class="my_toggle" tog="f_ch_{0}">{% trans "Show" %}</a>
                </p>
                <div class="hide  f_ch_{0}">
                    <textarea name="char_role_{0}" id="ch_{0}"></textarea>
                </div>
                <div class="helptext">{{ form.role_help_text }} {1}</div>
            </td>
        </tr>
        `.format(ch_id, $('<s>').text(ch_name).html(), charUrl);

        $('#main_form table tbody').append(html);

        {% if not TINYMCE_DISABLED %}
        window.addTinyMCETextarea('.f_ch_{0} textarea'.format(ch_id)).then((editorId) => {
            setUpAutoSave(editorId);
            setUpCharFinder(editorId);
            setUpHighlight(editorId);
        });
        {% endif %}
        already.push(ch_id);

    }

    $(function() {
        let prevSelected = ($("#id_characters").val() || []).map(String);

        var mainForm = document.getElementById('main_form');
        if (mainForm) {
            mainForm.addEventListener('submit', function(e) {
                {% if not TINYMCE_DISABLED %}
                tinymce.triggerSave();
                {% endif %}
            });
        }

        // add new
        $('#id_characters').on('select2:select select2:unselect change', function(e) {
            var value = $(this).val();

            const $sel = $(this);
            const current = ($sel.val() || []).map(String);

            // build lookup sets
            const prevSet = new Set(prevSelected);
            const currSet = new Set(current);

            // diffs
            const removed = prevSelected.filter(id => !currSet.has(id));
            const added   = current.filter(id => !prevSet.has(id));

            // handle removed: hide rows
            for (const id of removed) {
                const $opt = $sel.find('option[value="' + id +'"]');
                const pk = ($opt.length && $opt.data('pk')) ? $opt.data('pk') : id;
                el = $('#id_char_role_' + pk + '_tr');
                el.hide(300);
            }

            // handle added: show existing or create new
            for (const id of added) {
                const $opt = $sel.find('option[value="' + id +'"]');
                const name = $opt.text();
                const pk = $opt.data('pk') || id;
                key = '#id_char_role_' + pk + '_tr';
                const $row = $(key);
                if ($row.length) {
                    $(key).show(300);
                } else {
                    add_role(pk, name, id);
                }
            }

            // update selected
            prevSelected = current;
        });
    });

});

</script>
