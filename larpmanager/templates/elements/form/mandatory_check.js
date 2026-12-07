{{ form.mandatory|json_script:"form-mandatory" }}
{{ form.sections|json_script:"form-sections" }}
<script nonce="{{ csp_nonce }}">
var mandatory = JSON.parse(document.getElementById('form-mandatory').textContent);
var sections = JSON.parse(document.getElementById('form-sections').textContent);

{% include "elements/form/mandatory.js" %}

window.addEventListener('DOMContentLoaded', function() {
    $('#{{ submit_id }}').on('click', function() {
        return check_mandatory_fields(mandatory, sections);
    });
});
</script>
