{% load i18n %}
{% include "elements/writing/token.js" %}

<script nonce="{{ csp_nonce }}">

{% if edit_uuid %}
var edit_uuid = '{{ edit_uuid }}';
{% else %}
var edit_uuid = "";
{% endif %}
var type = '{{ type }}';

var timeout = 15 * 1000;
var post_url = '{{ request.path }}';
var hasNetworkError = false;
var failToast = null;

function submitForm(auto) {
    return new Promise(function(resolve, reject) {
        if (!edit_uuid) {
            $.toast({
                text: 'Not available for new elements',
                showHideTransition: 'slide',
                icon: 'warning',
                position: 'top-center',
                textAlign: 'center',
                hideAfter: 1000
            });
            reject('no-edit_uuid');
            return;
        }

        if (window.tinyMCE && typeof tinyMCE.triggerSave === 'function') {
            tinyMCE.triggerSave();
        }

        var sentForm = $('form').serialize();
        var formData = sentForm + "&ajax=1";
        if (edit_uuid) {
            formData += "&edit_uuid=" + edit_uuid + "&type=" + type + "&token=" + token;
        }

        function saveFailed(status, reason) {
            console.log('Auto-save failed:', status, reason);
            hasNetworkError = true;
            failToast = $.toast({
                text: status === 401 ? '{% filter escapejs %}{% trans "You need to log in again: do it in another tab, then come back here to save" %}{% endfilter %}' :
                    status === 409 ? '{% filter escapejs %}{% trans "This page was opened with another account: copy the text you want to keep, then reload it" %}{% endfilter %}' : 'Network or server error',
                showHideTransition: 'slide',
                icon: 'error',
                position: 'mid-center',
                textAlign: 'center',
                allowToastClose: true,
                hideAfter: false,
                stack: 1
            });
            reject('ajax-fail');
        }

        $.ajax({
            type: "POST",
            url: post_url,
            data: formData,
            timeout: timeout
        }).done(function(data, textStatus, xhr) {
            if (isLoginPage(data)) {
                saveFailed(401, 'login page');
                return;
            }
            setTimeout(confirmSubmit, 100);
            if (failToast) failToast.reset();
            failToast = null;

            // Try to parse JSON if it looks like JSON
            var msg = null;
            try {
                if (typeof data === 'string' && (data.trim().startsWith('{') || data.trim().startsWith('['))) {
                    msg = JSON.parse(data);
                } else if (typeof data === 'object') {
                    msg = data;
                }
            } catch (e) {
                console.log('Response is not valid JSON, treating as successful save');
            }

            if (hasNetworkError) {
                hasNetworkError = false;
                $.toast({
                    text: 'Saved!',
                    showHideTransition: 'slide',
                    icon: 'success',
                    position: 'top-center',
                    textAlign: 'center',
                    hideAfter: 1000
                });
            } else if (!auto) {
                $.toast({
                    text: 'Saved!',
                    showHideTransition: 'slide',
                    icon: 'success',
                    position: 'top-center',
                    textAlign: 'center',
                    hideAfter: 1000
                });
            }

            if (msg && (msg.warn || msg.error === true)) {
                $.toast({
                    text: msg.warn || 'Save failed',
                    showHideTransition: 'slide',
                    icon: 'error',
                    position: 'mid-center',
                    textAlign: 'center',
                    allowToastClose: true,
                    hideAfter: false,
                    stack: 1
                });
                reject('server-warn');
            } else {
                // clean only if nothing changed while saving
                if (window.tinyMCE && typeof tinyMCE.triggerSave === 'function') tinyMCE.triggerSave();
                if (withoutCsrf($('form').serialize()) === withoutCsrf(sentForm)) window.lmFormDirty = false;
                resolve(true);
            }
        }).fail(function(xhr) {
            saveFailed(xhr.status, xhr.statusText);
        }).always(function() {
            setTimeout(()=>submitForm(true).catch(()=>{}), timeout);
        });
    });
}

function confirmSubmit() {
    $('#confirm').css('color', 'green');
    setTimeout(endConfirmSubmit, 1000);
}

function endConfirmSubmit() {
    $('#confirm').css('color', '');
}

function setUpAutoSave(key) {
    const editor = tinymce.get(key);
    if (!editor) return;
    editor.on('keydown', function(event) {
        if (event.ctrlKey && event.key === 's') {
            event.preventDefault();
            submitForm(false);
        }
    });
}

window.addEventListener('DOMContentLoaded', function() {
    {% if auto_save %}
    if (edit_uuid) {
        $(function() {
            submitForm(true);
        });
    }
    {% endif %}

    $(document).keydown(function(event) {
        if (event.ctrlKey && event.key === 's') {
            event.preventDefault();
            submitForm(false);
        }
    });

    {% for question in form.questions %}
        {% if question.typ == 'e' %}
            setUpAutoSave('id_que_{{ question.uuid }}');
        {% elif question.typ == 'text' %}
            setUpAutoSave('id_text');
        {% elif question.typ == 'teaser' %}
            setUpAutoSave('id_teaser');
        {% endif %}
    {% endfor %}

    {% if form.add_char_finder %}
        {% for field in form.add_char_finder %}
            setUpAutoSave('{{ field }}');
        {% endfor %}
    {% endif %}

    $('.trigger_save').on('click', function(e) {
        e.preventDefault();
        var href = $(this).attr('href');
        submitForm(false)
            .then(function() {
                window.location.href = href;
            })
            .catch(function() {
                // do nothing; stay on page
            });
    });
});

</script>
