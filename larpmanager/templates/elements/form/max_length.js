{% load tz show_tags static  i18n %}

<script nonce="{{ csp_nonce }}">

var simple_count = ["t", "p", "name", "title"];
var multiple_count = ["m"];
var tinymce_count = ["teaser", "text", "e"];

var tm_done = [];

function tiny_count(editor, key) {
    const content = editor.getContent({ format: 'text' });
    const cl = content.length;
    $('#' + key + '_tr .count').html(cl);
}

function prepare_tinymce(key, limit) {
  const editor = tinymce.get(key);
    if (editor) {
    // Count characters
      editor.on('input', () => {
        tiny_count(editor, key);

        const content = editor.getContent({ format: 'text' });
          if (content.length > limit) {
            const truncated = content.substring(0, limit);
            editor.setContent(truncated);

            editor.selection.select(editor.getBody(), true);
            editor.selection.collapse(false);
          }
      });

    // prevent to surpass max length
    editor.on('keydown', function (e) {
        const content = editor.getContent({ format: 'text' });
        const cl = content.length;
        const allowedKeys = [8, 37, 38, 39, 40, 46];
        if (cl >= limit && !allowedKeys.includes(e.keyCode)) {
            e.preventDefault();
        }
    });

    // prevent paste to surpass max length
    editor.on('paste', function (e) {
        const clipboard = (e.clipboardData || window.clipboardData).getData('text');
        const content = editor.getContent({ format: 'text' });
        if ((content.length + clipboard.length) >= limit) {
            e.preventDefault();
            const allowed = limit - content.length;
            if (allowed > 0) {
                editor.insertContent(clipboard.substring(0, allowed));
            }
        }

        tiny_count(editor, key);
    });

    // show the initial count as soon as the editor is ready
    tiny_count(editor, key);
  }
}

function prepare_tinymce_count(key) {
    const editor = tinymce.get(key);
    if (editor) {
        editor.on('input', () => tiny_count(editor, key));
        tiny_count(editor, key);
    }
}

function setUpMaxLength(key, limit, typ) {
    $('#' + key).on('input', function() {
        update_count(key, limit, typ);
    });
    update_count(key, limit, typ, true);

    if (tinymce_count.includes(typ)) {
        if (limit > 0) {
            prepare_tinymce(key, limit);
        } else {
            prepare_tinymce_count(key);
        }
    }
}

function count_element(key) {
    var el = $('#' + key);
    var count = el.parent().find(".count");
    if (!count.length) {
        count = $('#' + key + '_tr').find(".count");
    }
    return count;
}

function update_count(key, limit, typ, loop) {
    var el = $('#' + key);
    if (simple_count.includes(typ)) {
        cl = el.val().length;
        count_element(key).html(cl);
        if (limit > 0 && cl > limit) {
            el.val(el.val().substring(0, limit));
            count_element(key).html(limit);
        }
    } else if (multiple_count.includes(typ)) {
        var name = key.replace(/^id_/, '');
        var group = $('input[name="' + name + '"]');
        var checkedCount = group.filter(':checked').length;
        if (limit > 0) {
            group.not(':checked').not('.unavail').prop('disabled', checkedCount >= limit);
        }
        count_element(key).html(checkedCount);
    } else if (tinymce_count.includes(typ)) {
        const editor = tinymce.get(key);
        if (editor) {
            tiny_count(editor, key);
        }
    }

    if (loop) {
        setTimeout(
            ()=> update_count(key, limit, typ, loop),
            1000
        );
    }
}

window.addEventListener('DOMContentLoaded', function() {
    $(document).ready(function(){

        {% for key, args in form.max_lengths.items %}
            setUpMaxLength('{{ key }}', {{ args.0 }}, '{{ args.1 }}');
        {% endfor %}

    });

});

</script>
