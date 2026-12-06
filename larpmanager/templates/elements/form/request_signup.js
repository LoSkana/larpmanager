<script nonce="{{ csp_nonce }}">
var mandatory = ['id_confirm'].concat({{ form.mandatory | safe }});
var sections = {{ form.sections | safe }};

{% include "elements/form/mandatory.js" %}

window.addEventListener('DOMContentLoaded', function() {
    $('#request_signup_go').on('click', function() {
        return check_mandatory_fields(mandatory, sections);
    });
});
</script>
