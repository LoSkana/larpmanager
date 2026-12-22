$(".hide:visible").hide();

var down_all = false;

// Show the full-page loading overlay and lock body scroll.
function start_spinner() {
    $('#overlay').fadeIn(200);
    $('body').addClass('noscroll');
}

// Hide the loading overlay and restore scroll, unless a full download is in progress.
function stop_spinner() {
    if (down_all) return;

    $('#overlay').fadeOut(200);
    $('body').removeClass('noscroll');
}

window.addEventListener('DOMContentLoaded', function() {

// Remove info bar / registration status blocks left empty by conditional template content, to avoid stray padding.
$('#info_bar, .reg_status').each(function() {
    if ($(this).text().trim() === '') {
        $(this).next('hr').remove();
        $(this).remove();
    }
});

$.ajaxSetup({
     beforeSend: function(xhr, settings) {
         function getCookie(name) {
             var cookieValue = null;
             if (document.cookie && document.cookie != '') {
                 var cookies = document.cookie.split(';');
                 for (var i = 0; i < cookies.length; i++) {
                     var cookie = cookies[i].trim();
                     // Does this cookie string begin with the name we want?
                     if (cookie.substring(0, name.length + 1) == (name + '=')) {
                         cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
                         break;
                     }
                 }
             }
             return cookieValue;
         }
         if (!(/^http:.*/.test(settings.url) || /^https:.*/.test(settings.url))) {
             // Only send the token to relative URLs i.e. locally.
             xhr.setRequestHeader("X-CSRFToken", getCookie('csrftoken'));
         }
     }
});

// Smooth-scroll the page wrapper so the target element sits below the header.
window.jump_to = function(target) {

    var headerHeight = $('header').length
      ? $('header').outerHeight()
      : $('#nav').outerHeight();

    $('#page-wrapper').animate({
        scrollTop: $('#page-wrapper').scrollTop() + $(target).offset().top - headerHeight * 4
    }, 0);
}

// ========== Dialog Modal System ==========

// Show the shared <dialog id="lm-modal"> with given HTML content and CSS class.
window.openLmModal = function(content, cssClass) {
    const dialog = document.getElementById('lm-modal');
    const modalContent = document.getElementById('lm-modal-content');
    dialog.className = cssClass || 'popup';
    modalContent.innerHTML =
        '<button class="modal-close-btn">&times;</button>' + content;
    dialog.querySelector('.modal-close-btn').addEventListener('click', function(e) {
        e.preventDefault();
        window.requestCloseLmModal();
    });
    dialog.showModal();
    modalContent.scrollTop = 0;
};

// Esc on the shared modal goes through the unsaved edits check.
document.addEventListener('DOMContentLoaded', function() {
    const dialog = document.getElementById('lm-modal');
    if (!dialog) return;
    dialog.addEventListener('cancel', function(e) {
        e.preventDefault();
        window.requestCloseLmModal();
    });
});

// Close the shared modal dialog if open.
window.closeLmModal = function() {
    const dialog = document.getElementById('lm-modal');
    if (dialog && dialog.open) dialog.close();
};

// Open the collapsed sections containing a form field, and the field itself, then scroll to it.
window.show_form_field = function(fieldId) {
    // forms not rendered by the shared templates have no field row id
    let row = $('#' + fieldId + '_tr');
    if (!row.length) {
        const field = $('#' + fieldId);
        row = field.closest('tr').length ? field.closest('tr') : field;
    }
    if (!row.length) return;
    row.parents('.hide').removeClass('hide').show();
    // the field may be collapsed behind its own "Show" link
    row.find('.my_toggle').each(function() {
        const target = row.find('.' + $.escapeSelector($(this).attr('tog')));
        if (!target.length || target.is(':visible')) return;
        target.show();
        $(this).addClass('select').find('.sl-show, .sl-hide').toggleClass('hide');
    });
    $('.my_toggle').each(function() { syncToggleAria(this); });
    window.jump_to(row);
};

// Error summary links jump to their field, and the first one is shown on load.
$(document).on('click', '.form-error-link', function(e) {
    e.preventDefault();
    window.show_form_field($(this).data('field'));
});

$(function() {
    const firstError = $('.form-error-link').first();
    if (firstError.length) window.show_form_field(firstError.data('field'));
});

// Ask confirmation in a dialog stacked over any open modal, calling onConfirm if accepted.
window.lmConfirm = function(message, onConfirm) {
    // deferred so callers can resubmit forms outside the submit event
    if (window.lmTesting) {
        setTimeout(onConfirm, 0);
        return;
    }
    const dialog = document.getElementById('lm-confirm');
    dialog.querySelector('.confirm-message').textContent = message;
    dialog.querySelector('.confirm-ok').onclick = function() {
        dialog.close();
        onConfirm();
    };
    dialog.querySelector('.confirm-cancel').onclick = function() {
        dialog.close();
    };
    dialog.showModal();
    // safe default, so Enter does not trigger destructive actions
    dialog.querySelector('.confirm-cancel').focus();
};

// Track unsaved user edits in the main edit forms.
window.lmFormDirty = false;

// Last submit of the main edit forms, whose navigation leaves without warning.
let lmFormSubmit = null;

function markFormDirty() {
    window.lmFormDirty = true;
    lmFormSubmit = null;
}

$(document).on('input change select2:select select2:unselect', '#main_form, #manage_form', function(e) {
    // ignore changes triggered by scripts
    if (e.originalEvent || e.type.startsWith('select2')) markFormDirty();
});

// Rich text editors inside the main edit forms mark them dirty too.
function trackEditorDirty(editor) {
    const element = editor.getElement();
    if (!element || !element.closest('#main_form, #manage_form')) return;
    editor.on('input change undo redo', markFormDirty);
}

window.addEventListener('load', function() {
    if (!window.tinymce) return;
    tinymce.get().forEach(trackEditorDirty);
    tinymce.on('AddEditor', function(e) {
        trackEditorDirty(e.editor);
    });
});

// Warn before leaving a page with unsaved edits, unless drafts are kept by autosave.
window.addEventListener('beforeunload', function(e) {
    if (!window.lmFormDirty || window.lmTesting || window.lmDraftAutosave) return;
    // checked now, so handlers that cancel the submit after it was recorded are honored
    if (lmFormSubmit && !lmFormSubmit.isDefaultPrevented()) return;
    e.preventDefault();
    e.returnValue = '';
});

// Close the shared modal, asking first if its iframe holds unsaved edits.
window.requestCloseLmModal = function() {
    const iframe = document.querySelector('#lm-modal iframe');
    let dirty = false;
    try {
        dirty = !!(iframe && iframe.contentWindow.lmFormDirty);
    } catch (_err) {}
    if (!dirty) {
        window.closeLmModal();
        return;
    }
    window.lmConfirm(document.getElementById('lm-confirm').dataset.discardText, window.closeLmModal);
};

// Links, buttons and forms with data-confirm ask confirmation before proceeding.
$(document).on('click', 'a[data-confirm], button[data-confirm], input[data-confirm]', function(e) {
    const el = this;
    if (window.lmTesting || e.isDefaultPrevented()) return;
    if (el.dataset.confirmed) {
        delete el.dataset.confirmed;
        return;
    }
    e.preventDefault();
    e.stopImmediatePropagation();
    window.lmConfirm(el.dataset.confirm, function() {
        el.dataset.confirmed = '1';
        el.click();
    });
});

$(document).on('submit', 'form[data-confirm]', function(e) {
    const form = this;
    if (window.lmTesting || e.isDefaultPrevented()) return;
    if (form.dataset.confirmed) {
        delete form.dataset.confirmed;
        return;
    }
    e.preventDefault();
    e.stopImmediatePropagation();
    const submitter = e.originalEvent ? e.originalEvent.submitter : null;
    window.lmConfirm(form.dataset.confirm, function() {
        form.dataset.confirmed = '1';
        form.requestSubmit(submitter);
    });
});

// Edits stay unsaved until the page actually navigates away with the submit.
$(document).on('submit', '#main_form, #manage_form', function(e) {
    lmFormSubmit = e;
});

/**
 * Open a dialog modal with an iframe and a close button
 * @param {string} iframeUrl - The URL to load in the iframe
 * @param {string} modalClass - CSS class for the modal (default: 'popup_dashboard')
 * @param {function} onClose - Optional callback function to call when modal is closed
 */
window.openIframeModal = function(iframeUrl, modalClass, onClose) {
    modalClass = modalClass || 'popup_dashboard';

    const frame = `
        <div class="frame-container">
            <div class="frame-loading is-hidden"></div>
            <iframe src="${iframeUrl}" width="100%"></iframe>
        </div>
    `;

    window.openLmModal(frame, modalClass);

    const dialog = document.getElementById('lm-modal');
    const iframe = dialog.querySelector('iframe');
    let revealed = false;
    const originalTitle = document.title;
    const loading = dialog.querySelector('.frame-loading');

    const spinnerTimeout = setTimeout(function() {
        if (!revealed && loading) loading.classList.remove('is-hidden');
    }, 500);

    function revealIframe() {
        if (revealed) return;
        revealed = true;
        clearTimeout(spinnerTimeout);
        iframe.style.visibility = 'visible';
        if (loading) loading.classList.add('is-hidden');
        if (modalClass === 'popup_edit') {
            try {
                const iframeTitle = iframe.contentDocument && iframe.contentDocument.title;
                if (iframeTitle) document.title = iframeTitle;
            } catch (_err) {}
        }
    }

    function restoreTitle() {
        if (modalClass === 'popup_edit') document.title = originalTitle;
    }

    iframe.addEventListener('load', revealIframe, { once: true });

    function onIframeMessage(e) {
        if (!e.data || !e.source || e.source !== iframe.contentWindow) return;

        if (e.data.type === 'iframe_resize') {
            revealIframe();
            if (modalClass === 'popup_delete' && e.data.height) {
                const h = e.data.height + 'px';
                iframe.style.height = h;
                const fc = iframe.closest('.frame-container');
                if (fc) fc.style.height = h;
            }
        }

        if (e.data.type === 'dashboard_form_saved') {
            if (e.data.redirect_url) {
                window.location.href = e.data.redirect_url;
            } else {
                window.closeLmModal();
                showFrameMessages(e.data.messages);
                if (typeof onClose === 'function') setTimeout(onClose, 300);
            }
        }
    }
    window.addEventListener('message', onIframeMessage);

    dialog.addEventListener('close', restoreTitle, { once: true });

    dialog.addEventListener('close', function() {
        window.removeEventListener('message', onIframeMessage);
        restoreTitle();
    }, { once: true });
}

// Show as toasts the messages forwarded by a form saved inside a modal iframe.
function showFrameMessages(messages) {
    (messages || []).forEach(function(message) {
        $.toast({
            text: message.text,
            showHideTransition: 'slide',
            icon: message.icon,
            position: 'top-center',
            textAlign: 'center',
            // errors stay until closed, others hide after 5 seconds
            hideAfter: message.icon === 'error' ? false : 5000
        });
    });
}

// Move a sidebar page in or out of the pinned section, after the change was saved.
function sidebar_pin_update(shortcuts, button, slug, pin) {
    var pinned = shortcuts.find('.sidebar-pinned');
    var wrap = button.closest('.sidebar-link-wrap');
    var selector = '.sidebar-link-wrap[data-slug="' + slug + '"]';

    // every button of the page shows the new state
    shortcuts.closest('.sidebar-body').find('.sidebar-pin').filter(function() {
        return String($(this).data('slug')) === String(slug);
    }).each(function() {
        $(this).attr('data-pin', pin ? '0' : '1').data('pin', pin ? '0' : '1')
            .attr('title', shortcuts.data(pin ? 'unpin-title' : 'pin-title'))
            .find('i').toggleClass('fa-thumbtack', !pin).toggleClass('fa-thumbtack-slash', pin);
    });

    if (!pin) {
        var removed = pinned.find(selector);
        var href = removed.find('.sidebar-link').attr('href');
        var wasSelected = removed.find('.sidebar-link').hasClass('select');
        removed.remove();
        if (!pinned.find('.sidebar-link-wrap').length) pinned.remove();
        // the active page is highlighted again where it is still listed
        if (wasSelected) {
            $('#sidebar .sidebar-link').filter(function() {
                return $(this).attr('href') === href;
            }).first().addClass('select');
        }
        return;
    }

    if (pinned.find(selector).length) return;

    var item = wrap.clone();
    item.attr('data-slug', slug);
    item.find('.sidebar-link').removeAttr('id');
    // the highlight moves to the pinned link, as for the ones shown on load
    wrap.find('.sidebar-link').removeClass('select');

    if (!pinned.length) {
        pinned = $('<div class="sidebar-section sidebar-recent sidebar-pinned"></div>');
        pinned.append($('<p class="sidebar-recent-title"></p>').text(shortcuts.data('pinned-title')));
        shortcuts.prepend(pinned);
    }
    pinned.append(item);

    var recent = shortcuts.find('.sidebar-recent').not('.sidebar-pinned');
    recent.find(selector).remove();
    if (!recent.find('.sidebar-link-wrap').length) recent.remove();
}

// Show only the sidebar pages whose name or description contains the query; a module matching by name keeps all its pages.
function sidebar_search(body, query) {
    var normalize = function(text) {
        return (text || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
    };
    var needle = normalize(query);
    var links = body.find('.sidebar-links');
    body.closest('#sidebar').toggleClass('sidebar-searching', needle !== '');
    links.find('.sidebar-search-miss, .sidebar-search-hit')
        .removeClass('sidebar-search-miss sidebar-search-hit sidebar-search-weak');
    if (!needle) return;
    // 2: the name matches, 1: only the description matches, 0: no match
    var match = function(wrap) {
        var link = wrap.children('.sidebar-link');
        if (normalize(link.attr('title')).indexOf(needle) !== -1) return 2;
        return normalize(link.data('descr')).indexOf(needle) !== -1 ? 1 : 0;
    };
    // results show their description below the link
    var mark = function(wrap, level) {
        wrap.toggleClass('sidebar-search-hit', level > 0).toggleClass('sidebar-search-weak', level === 1);
        var descr = wrap.children('.sidebar-link').data('descr');
        if (level > 0 && descr && !wrap.children('.sidebar-search-descr').length) {
            wrap.append($('<span class="sidebar-search-descr"></span>').text(descr));
        }
    };
    links.children('.sidebar-section').each(function() {
        var section = $(this);
        var head = section.find('.sidebar-module-head .sidebar-link-wrap');
        var headLevel = head.length ? match(head) : 0;
        mark(head, headLevel);
        var found = headLevel > 0;
        section.find('.sidebar-link-wrap').not(head).each(function() {
            // the pages of a module matching by name are all results, ranked as their own match
            var level = headLevel === 2 ? Math.max(match($(this)), 1) : match($(this));
            mark($(this), level);
            $(this).toggleClass('sidebar-search-miss', level === 0);
            found = found || level > 0;
        });
        section.toggleClass('sidebar-search-miss', !found);
    });
}

// Toggle the mobile sidebar visibility and swap the open/close buttons.
function sidebar_mobile() {
    $('body').toggleClass('is-sidebar-visible');
    $('#sidebar-mobile-open').toggle();
    $('#sidebar-mobile-close').toggle();
}

function sidebar_mobile_v22() {
    $('#topbar').removeClass('mobile-visible');
    $('#sidebar').toggleClass('mobile-visible');
}

function topbar_mobile_v22() {
    $('#sidebar').removeClass('mobile-visible');
    $('#topbar').toggleClass('mobile-visible');
}

const tinymceConfig = JSON.parse(document.getElementById('tinymce-config').textContent);

// Initialize TinyMCE on matching textareas; resolves with the editor id once ready.
window.addTinyMCETextarea = function(sel) {
    return new Promise((resolve) => {
        let config = Object.assign({}, tinymceConfig);
        config.selector = sel + ':not(.tinymce-initialized)';
        config.setup = function (editor) {
            editor.on('init', function () {
                editor.getElement().classList.add('tinymce-initialized');
                resolve(editor.id);
            });
        };
        tinymce.init(config);
    });
}

// ========== Init: Headings ==========

// Fit banner/sidebar/header titles with textfill (skipped on v22) and strip trailing ":" from table header labels.
function initHeadings() {
    if (!$('body').hasClass('new_v22')) {
        $('.association #banner h1').textfill({});
        $('#sidebar h1').textfill({});
        $('#header h1').textfill({});
    }

    // strip trailing ":" from table header labels
    $("th label").each(function() {
        $(this).contents().filter(function() {
            return this.nodeType === 3; // Nodo di testo
        }).each(function() {
            this.nodeValue = this.nodeValue.replace(":", "");
        });
    });
}

// ========== Init: Sidebar ==========

// Wire mobile sidebar open/close toggles, close-on-outside-click, and highlight the active link.
function initSidebar() {
    $('#sidebar-mobile-open, #sidebar-mobile-close').on('click', function(event) {
        sidebar_mobile();
    });

    $('#sidebar-mobile-close').hide();

    $(document).on('click', function(event) {
        if (parseFloat($('#sidebar').css('opacity')) > 0) {
            if (!$(event.target).closest('#sidebar .inner').length) {
                $('body').removeClass('is-sidebar-visible');
            }
        }
    });

    show_sidebar_active();

    // collapse sidebar desktop
    var collapseBtn = document.getElementById('sidebar-collapse-btn');
    if (collapseBtn) {
        var sidebar = document.getElementById('sidebar');
        var pageWrapper = document.getElementById('page-wrapper');
        function applySidebarCollapse(collapsed) {
            sidebar.classList.toggle('sidebar-collapsed', collapsed);
            if (pageWrapper) {
                pageWrapper.classList.toggle('sidebar-collapsed', collapsed);
            }
            document.body.classList.toggle('sidebar-collapsed', collapsed);
        }
        // the collapse applies only to the desktop layout, where the toggle is shown
        var desktopQuery = window.matchMedia('(min-width: 841px)');
        function syncSidebarCollapse() {
            applySidebarCollapse(desktopQuery.matches && localStorage.getItem('sidebarCollapsed') === '1');
        }
        syncSidebarCollapse();
        desktopQuery.addEventListener('change', syncSidebarCollapse);
        collapseBtn.addEventListener('click', function() {
            var collapsed = !sidebar.classList.contains('sidebar-collapsed');
            applySidebarCollapse(collapsed);
            localStorage.setItem('sidebarCollapsed', collapsed ? '1' : '0');
        });
    }

    // pin and unpin sidebar pages
    $('#sidebar').on('click', '.sidebar-pin', function(event) {
        event.preventDefault();
        event.stopPropagation();
        var sidebar = $('#sidebar');
        // one change at a time, so a quick second click does not overwrite the first
        if (sidebar.data('pin-busy')) return;
        sidebar.data('pin-busy', true);
        var button = $(this);
        var shortcuts = button.closest('.sidebar-body').find('.sidebar-shortcuts');
        var slug = button.data('slug');
        var pin = String(button.data('pin')) === '1';
        $.post(shortcuts.data('url'), {scope: button.data('scope'), slug: slug, pin: pin ? 1 : 0}, function(data) {
            if (data.res !== 'ok') {
                $.toast({text: data.msg, icon: 'error', position: 'top-center', textAlign: 'center'});
                return;
            }
            sidebar_pin_update(shortcuts, button, slug, pin);
        }).fail(function() {
            $.toast({text: shortcuts.data('error-title'), icon: 'error', position: 'top-center', textAlign: 'center'});
        }).always(function() {
            sidebar.data('pin-busy', false);
        });
    });

    // open and close sidebar modules, storing the choice of the member
    $('#sidebar').on('click', '.sidebar-module-toggle', function(event) {
        event.preventDefault();
        var module = $(this).closest('.sidebar-module');
        var open = !module.hasClass('is-open');
        module.toggleClass('is-open', open);
        $(this).attr('aria-expanded', open ? 'true' : 'false');
        $.post(module.data('url'), {scope: module.data('scope'), module: module.data('module'), open: open ? 1 : 0});
    });

    // collapsed sidebar: the pages of a module open in a flyout next to its header
    var sidebarEl = $('#sidebar');

    // filter the sidebar pages while typing; Enter opens the first result (by name first), Escape clears
    sidebarEl.on('input', '.sidebar-search-input', function() {
        sidebar_search($(this).closest('.sidebar-body'), this.value);
    }).on('keydown', '.sidebar-search-input', function(event) {
        var body = $(this).closest('.sidebar-body');
        if (event.key === 'Escape') {
            this.value = '';
            sidebar_search(body, '');
        } else if (event.key === 'Enter') {
            event.preventDefault();
            var hits = body.find('.sidebar-links .sidebar-search-hit > .sidebar-link');
            var first = hits.filter(function() {
                return !$(this).parent().hasClass('sidebar-search-weak');
            }).first();
            if (!first.length) first = hits.first();
            if (first.length) window.location.href = first.attr('href');
        }
    });
    function sidebar_flyout_open(module) {
        if (!sidebarEl.hasClass('sidebar-collapsed') || !module.find('.sidebar-module-children').length) return;
        sidebarEl.find('.sidebar-module.is-flyout').not(module).removeClass('is-flyout');
        var top = module.find('.sidebar-module-head')[0].getBoundingClientRect().top;
        module[0].style.setProperty('--flyout-top', Math.max(0, top) + 'px');
        module.addClass('is-flyout');
    }
    var noHover = window.matchMedia('(hover: none)');
    sidebarEl.on('mouseenter', '.sidebar-module', function() {
        // on touch screens the emulated hover would open the flyout before the tap is handled
        if (!noHover.matches) sidebar_flyout_open($(this));
    }).on('mouseleave', '.sidebar-module', function() {
        $(this).removeClass('is-flyout');
    }).on('focusin', '.sidebar-module', function() {
        if (!noHover.matches) sidebar_flyout_open($(this));
    }).on('focusout', '.sidebar-module', function(event) {
        if (!$.contains(this, event.relatedTarget)) $(this).removeClass('is-flyout');
    }).on('click', '.sidebar-module-head .sidebar-link', function(event) {
        // touch screens have no hover: the first tap on a header opens its flyout
        var module = $(this).closest('.sidebar-module');
        if (sidebarEl.hasClass('sidebar-collapsed') && noHover.matches
            && module.find('.sidebar-module-children').length && !module.hasClass('is-flyout')) {
            event.preventDefault();
            sidebar_flyout_open(module);
        }
    });
    $(document).on('keydown', function(event) {
        if (event.key === 'Escape') sidebarEl.find('.sidebar-module.is-flyout').removeClass('is-flyout');
    });

    // open sidebar mobile
    $('#sidebar-mobile-v22').on('click', function(event) {
        sidebar_mobile_v22();
    });

    // open topbar mobile
    $('#topbar-mobile-v22').on('click', function(event) {
        topbar_mobile_v22();
    });

}

// ========== Init: Dropdowns ==========

// Hover fade for dropdown menus, stop button click bubbling, and mark empty menus as "nope".
function initDropdowns() {
    $('.dropdown-button').click(function(event) {
        event.stopPropagation();
    });

    $('.dropdown').on('mouseenter', function() {
        $(this).children('.dropdown-menu').fadeIn(100);
    }).on('mouseleave', function() {
        $(this).children('.dropdown-menu').fadeOut(100);
    });

    $('.dropdown-menu').each(function() {
      if ($(this).children().length == 0) {
        $(this).addClass('nope');
      }
    });
}

// ========== Init: Feature modals ==========

// Open tutorial/feature iframe modals and the feature-description popup via AJAX.
function initFeatureModals() {
    $('a.feature_tutorial').on('mousedown', function(event) {
        event.preventDefault();

        url = url_tutorials + $(this).attr("tut");

        // add iframe get param
        let [base, hash] = url.split('#');
        let [path, query] = base.split('?');
        let params = new URLSearchParams(query || '');
        params.set('in_iframe', '1');
        let newUrl = path + '?' + params.toString();
        if (hash) {
            newUrl += '#' + hash;
        }

        window.openIframeModal(newUrl, 'popup_tutorial');

    });

    $('a.popup-iframe-link').on('click', function(event) {
        event.preventDefault();
        window.openIframeModal($(this).data('iframe-url'), 'popup_tutorial');
    });

    // Play a guide video in the shared modal, loading YouTube only on request.
    $('a.guide-video-link').on('click', function(event) {
        event.preventDefault();
        const src = 'https://www.youtube-nocookie.com/embed/' +
            encodeURIComponent($(this).data('video-id')) + '?autoplay=1';
        window.openLmModal(
            '<iframe class="guide-video-frame" src="' + src + '" allow="autoplay; fullscreen" allowfullscreen></iframe>',
            'popup_video'
        );
        // Unload the player on close, so the audio stops
        const dialog = document.getElementById('lm-modal');
        dialog.addEventListener('close', function() {
            dialog.querySelectorAll('iframe.guide-video-frame').forEach(function(frame) {
                frame.src = 'about:blank';
            });
        }, { once: true });
    });

    $(document).on('click', function(event) {
        if (!$(event.target).closest('#tv22-help summary').length) {
            $('#tv22-help').removeAttr('open');
        }
    });

    $('.feature_checkbox a').click(function(event) {
        event.preventDefault();

        request = $.ajax({
            url: url_feature_description,
            method: "POST",
            data: {'fid': $(this).attr("feat")},
            datatype: "json",
        });

        request.done(function(data) {
            if (data["res"] != 'ok') return;

            window.openLmModal(data['txt'], 'popup');

        });

        return false;
    });
}

// ========== Init: Menu ==========

// Accordion behavior for menu openers and removal of empty menu lists/cells.
function initMenu() {
    $menu_openers = $('#menu .opener');

    // Openers.
    $menu_openers.each(function() {

        var $this = $(this);

        $this.on('click', function(event) {

            // Prevent default.
                event.preventDefault();

            // Toggle.
                $menu_openers.not($this).removeClass('active');
                $this.toggleClass('active');

            // Trigger resize (sidebar lock).
                $(window).triggerHandler('resize.sidebar-lock');

        });

    });

    $('#menu .links ul:empty ').hide();

    $('#menu .links ul:not(:has(*))').parent().remove();

    $('.links td:not(:has(*))').parent().remove();
}

// ========== Init: Flash messages ==========

// Fade flash messages in, then auto-dismiss them after 5 seconds.
function initFlashMessages() {
    $('.hideMe').fadeIn(200);

    setTimeout(function() {
        $('.hideMe').fadeOut(200);
    }, 5000); // <-- time in milliseconds
}

// ========== Init: Slug field ==========

function initSlugField() {
    const refreshSlugPreview = createSlugField('#id_name, #id_form1-name', function (slug) {
        $('#slug').trigger('slug:changed', [slug]);
    });
    if (!refreshSlugPreview) {
        return;
    }

    // Wait for the page scripts to bind their slug:changed handlers, even if the load event already fired
    if (document.readyState === 'complete') {
        setTimeout(refreshSlugPreview);
    } else {
        $(window).on('load', refreshSlugPreview);
    }
}

// ========== Init: Toggles ==========

// Toggle the options of a choice widget, keeping visible the ones currently chosen.
function initCollapsedOptions() {
    $(document).on('click', '.opt-show-more', function (e) {
        e.preventDefault();
        var $link = $(this);
        // the show label is visible only while the options are collapsed
        var expand = !$link.find('.sl-show').hasClass('hide');
        // options may be nested in optgroup wrappers, so search the whole widget container
        $link.parent().find('.opt-wrap').each(function () {
            var $option = $(this);
            var checked = $option.find('input:checked').length > 0;
            $option.toggleClass('opt-collapsed hide', !expand && !checked);
        });
        $link.find('.sl-show, .sl-hide').toggleClass('hide');
    });
}

// Show/hide target blocks via .my_toggle, scrolling into view and tracking select state.
function initToggles() {
    $(document).on("click", ".my_toggle", function() {
        var k = $(this).attr("tog");
        var el =  $("." + k);
        el.toggle();
        $(this).find('.sl-show, .sl-hide').toggleClass('hide');

         if (el.is(":visible")) {
             var elements = document.getElementsByClassName(k);

             if (elements.length > 0 && ! $(this).hasClass("no_jump") && !window.disable_jump)  {
                window.jump_to('.' + k);
            }
            $(this).addClass('select');
            // datatables built while hidden need their column widths recomputed
            el.find('table.go_datatable').each(function() {
                if (window.datatables && window.datatables[this.id]) window.datatables[this.id].columns.adjust();
            });
        } else {
            $(this).removeClass('select');
        }
        syncToggleAria(this);

        return false;

    });

    // Space activates toggles like buttons, Enter too when the toggle is not a link
    $(document).on("keydown", ".my_toggle", function(e) {
        if (e.key === ' ' || (e.key === 'Enter' && !(this.tagName === 'A' && this.hasAttribute('href')))) {
            e.preventDefault();
            $(this).trigger('click');
        }
    });

    // links keep their role, other elements become focusable buttons
    $('.my_toggle').each(function() {
        var isLink = this.tagName === 'A' && this.hasAttribute('href');
        if (!isLink && this.tagName !== 'BUTTON' && !this.hasAttribute('role')) $(this).attr('role', 'button');
        if (!isLink && !this.hasAttribute('tabindex')) $(this).attr('tabindex', '0');
        syncToggleAria(this);
    });
}

// Reflect the visibility of a toggle's target blocks in its aria-expanded state.
function syncToggleAria(toggle) {
    var target = $('.' + $(toggle).attr('tog'));
    $(toggle).attr('aria-expanded', target.is(':visible') ? 'true' : 'false');
}

// ========== Init: Datatable links / delete confirm ==========

// Suppress link navigation during bulk mode and add native delete confirmation outside v21 modals.
function initDatatableLinks() {
    // dont' follow links if bulk is active
    $('.go_datatable').on('click', 'a', function(e) {
        if ($('#main_bulk').is(':visible')) {
            e.preventDefault();
            e.stopPropagation();
        }
    });

    // Confirmation for delete icons (fa-trash). On v21 manage pages the confirmation
    // is handled by the iframe modal (see replaceNewUrl), so skip the native confirm.
    $(document).on('click', 'a:has(i.fa-trash), a:has(i.fa-solid.fa-trash), a:has(i.fas.fa-trash)', function(e) {
        const inDatatable = $(this).closest('table.go_datatable, table.pagin_datatable').length > 0;
        if (inDatatable && $('body').hasClass('new_v21') && $('body').hasClass('manage')) {
            return;
        }
        if (!window.lmTesting && !confirm('Are you sure you want to delete this item?')) {
            e.preventDefault();
            e.stopPropagation();
            return false;
        }
    });
}

// ========== Init: Popups ==========

// Open inline .show_popup content in the modal and wire AJAX post_popup handlers.
// Open [data-popup-image] thumbnails full size in #imagePopup, closing it on click.
function initImagePopup() {
    $(document).on('click', '[data-popup-image]', function() {
        $('#popupImg').attr('src', this.dataset.popupImage);
        $('#imagePopup').css('display', 'flex');
    });
    $(document).on('click', '#imagePopup', function() {
        $(this).hide();
    });
}

function initPopups() {
    $(document).on("click", ".show_popup", function() {
        num = $(this).attr("pop");
        tp = $(this).attr("fie");

        el = $('#' + num).find('.popup_text.' + tp).first();

        window.openLmModal(el.html(), 'popup');

        return false;
    });

    post_popup();

    // Read-only member status flags popup (orga_payments, exe_payments).
    $(document).on('click', '.member_flags_eye', function (e) {
        e.preventDefault();

        $.ajax({
            url: $(this).attr('turl'),
            method: 'POST',
            data: { mid: $(this).attr('mid') },
        }).done(function (res) {
            if (res.k == 0) return;
            window.openLmModal(res.v, 'popup');
        });
    });
}

// ========== Init: Table search ==========

// Live filter writing-table rows against the #search_tbl input text.
function initTableSearch() {
    $('#search_tbl').on('input', function() {
        key = $(this).val();
        $('table.writing tr').each(function( index ) {
            var tx = "";
            $(this).children().each( function () {
              tx += " " + $(this).html();
            });

            if (tx.toLowerCase().includes(key.toLowerCase())) {
                $(this).show(300);
            } else {
                $(this).hide(300);
            }
        });

    });
}

// ========== Init: Fade-ins ==========

// Fade in the main layout regions (content, topbar, sidebar, footer) on load.
function initFadeIns() {
    $('#one .inner').fadeIn(100);
    $('#topbar .inner').fadeIn(100);
    $('#sidebar .inner').fadeIn(100);
    $('#footer .inner').fadeIn(100);
}

// ========== Init: Misc ==========

// Leftover setup: hide empty info box, clipboard buttons, select chevrons,
// conditional fields, new-url handlers, and removal of empty page-info.
function initMisc() {
    if ($('.info').is(':empty')) {
        $('.info').hide();
    }

    copyClipboardButton();

    setSelectChevronColor();

    setupConditionalFields();

    replaceNewUrl();

    // remove empty pageinfo
    var $pageInfo = $('#page-info');
    if ($pageInfo.length && !$pageInfo.attr('qtip').trim()) {
        $pageInfo.remove();
    }

    // remove empty event-card blocks left by conditional template content
    $('.event-card').each(function() {
        if ($(this).text().trim() === '') {
            $(this).remove();
        }
    });
}

$(document).ready(function() {

    // Layout / chrome
    initHeadings();
    initSidebar();
    initDropdowns();
    initMenu();
    initFadeIns();

    // Notifications
    initFlashMessages();

    // Forms / inputs
    initSlugField();
    initCollapsedOptions();

    // Interactions
    initToggles();
    initFeatureModals();
    initPopups();
    initImagePopup();
    initTableSearch();

    // Tables
    initDatatableLinks();
    data_tables();

    // Misc
    initMisc();

    window._lmReady = true;
    $(document).trigger("lm_ready");
});

// Route "new"/edit/delete table links through iframe modals on v21 manage pages.
function replaceNewUrl() {
    $(document).on('click', 'a.form-new', function(event) {
        event.preventDefault();
        let href = $(this).attr('href');
        let newUrl;
        if (href && href !== '#') {
            newUrl = href;
        } else {
            let currentUrl = window.location.href;
            let cleanedUrl = currentUrl.split('#')[0].split('?')[0];
            newUrl = cleanedUrl + 'new/';
        }
        if ($('body').hasClass('new_v21') && $('body').hasClass('manage')) {
            openIframeModal(newUrl + '?frame=1', 'popup_edit', refreshDatatables);
        } else {
            window.location.href = newUrl;
        }
    });

    if ($('body').hasClass('new_v21') && $('body').hasClass('manage')) {
        $(document).on('click', 'table.go_datatable a:has(i.fa-edit), table.pagin_datatable a:has(i.fa-edit), table.go_datatable a:has(i.action-dialog), table.pagin_datatable a:has(i.action-dialog)', function(e) {
            e.preventDefault();
            openIframeModal(this.href + '?frame=1', 'popup_edit', refreshDatatables);
            return false;
        });

        $(document).on('click', 'table.go_datatable a:has(i.fa-trash), table.pagin_datatable a:has(i.fa-trash)', function(e) {
            e.preventDefault();
            e.stopPropagation();
            openIframeModal(this.href + '?frame=1', 'popup_delete', refreshDatatables);
            return false;
        });

        $(document).on('click', 'a.frame-confirm', function(e) {
            e.preventDefault();
            e.stopPropagation();
            openIframeModal(this.href + '?frame=1', 'popup_delete', refreshDatatables);
            return false;
        });
    }
}

// Reload datatable contents after a modal save, re-fetching the page and patching tables/headings.
function refreshDatatables() {
    const savedScrollTop = $(window).scrollTop();

    $('table.pagin_datatable').each(function() {
        const tableId = $(this).attr('id');
        if (tableId && window.datatables && window.datatables[tableId]) {
            window.datatables[tableId].ajax.reload(null, false);
        }
    });

    $.get(window.location.href, function(html) {
        const $newDoc = $($.parseHTML(html));
        const $newTables = $newDoc.find('table.go_datatable');
        const savedStates = {};
        let $emptyAnchor = null;

        // page was empty (no tables) or gained new tables: replace the whole content wrapper
        const oldIds = $('table.go_datatable').map(function() { return this.id; }).get();
        const hasNewTables = $newTables.filter(function() { return this.id && !oldIds.includes(this.id); }).length > 0;
        if ((!oldIds.length && $newTables.length) || hasNewTables) {
            const $page = $('[class^="page_"], [class*=" page_"]').first();
            const $newPage = $newDoc.find('[class^="page_"], [class*=" page_"]').first();
            if ($page.length && $newPage.length) {
                // keep the hidden split lists the user opened
                const openTogs = $page.find('.my_toggle.select').map(function() { return $(this).attr('tog'); }).get();
                $page.html($newPage.html());
                openTogs.forEach(function(tog) {
                    $page.find('.' + tog).show();
                    $page.find('.my_toggle[tog="' + tog + '"]').addClass('select').each(function() { syncToggleAria(this); });
                });
                // rebuild column index map from the freshly injected table headers
                if (typeof window.buildHideColumnsIndexMap === 'function') window.buildHideColumnsIndexMap();
                // do NOT suppress trigger togs: apply default column visibility (hidden columns)
                data_tables();
                if (typeof window.reloadActiveQuestions === 'function') window.reloadActiveQuestions();
                if (typeof window.applyColumnToggles === 'function') window.applyColumnToggles();
                $(window).scrollTop(savedScrollTop);
                window._datatablesRefreshCount = (window._datatablesRefreshCount || 0) + 1;
                return;
            }
        }

        // nearest heading right before a table or its .split_list wrapper (skipping <hr>), or empty set
        function headingFor($table) {
            const $wrapper = $table.parent('.split_list');
            let node = ($wrapper.length ? $wrapper[0] : $table[0]).previousElementSibling;
            while (node && node.tagName === 'HR') node = node.previousElementSibling;
            return node && node.tagName === 'H2' ? $(node) : $();
        }

        $('table.go_datatable').each(function(index) {
            const $oldTable = $(this);
            const tableId = $oldTable.attr('id');

            if (tableId && window.datatables && window.datatables[tableId]) {
                const dt = window.datatables[tableId];
                // ColumnControl filters live in column.search.fixed('dtcc'), not in column().search():
                // ask its state handlers to serialise themselves the same way stateSave would
                const ccState = {};
                $(dt.table().node()).trigger('stateSaveParams.dt', [dt.settings()[0], ccState]);
                savedStates[tableId] = {
                    order: dt.order(),
                    search: dt.search(),
                    colSearches: dt.columns().search().toArray(),
                    columnControl: ccState.columnControl,
                    page: dt.page(),
                };
                dt.destroy();
                delete window.datatables[tableId];
            }

            // a table whose id is gone from the new page (e.g. an emptied group) is removed below
            const $newTable = tableId ? $newDoc.find('#' + tableId) : $newTables.eq(index);

            // heading (with element count) tied to this table, if present right before it
            const $oldHeading = headingFor($oldTable);

            const newRows = $newTable.length ? $newTable.find('tbody > tr').length : 0;
            if ($newTable.length && newRows > 0) {
                $oldTable.find('thead').html($newTable.find('thead').html());
                $oldTable.find('tbody').html($newTable.find('tbody').html());
                $oldTable.show();
                // refresh heading (counts may have changed)
                const $newHeading = $newTable.length ? headingFor($newTable) : $();
                if ($oldHeading.length && $newHeading.length) {
                    $oldHeading.html($newHeading.html());
                    // keep the select state of a toggle whose list is open
                    $oldHeading.find('.my_toggle').each(function() {
                        $(this).toggleClass('select', $('.' + $(this).attr('tog')).is(':visible'));
                        syncToggleAria(this);
                    });
                }
            } else {
                // no rows left in new page (group/last element deleted): remove table and heading
                const $oldWrapper = $oldTable.parent('.split_list');
                const $oldBlock = $oldWrapper.length ? $oldWrapper : $oldTable;
                const $anchorRef = $oldHeading.length ? $oldHeading : $oldBlock;
                if (!$emptyAnchor) $emptyAnchor = $('<span>').insertBefore($anchorRef);
                // remove a leading <hr> separator if it belongs to this block
                const prev = $anchorRef[0].previousElementSibling;
                if (prev && prev.tagName === 'HR') prev.remove();
                $oldHeading.remove();
                $oldBlock.remove();
            }
        });

        const $newNoElements = $newDoc.find('.no-elements-available');
        if (!$newNoElements.length) {
            $('.no-elements-available').hide();
        } else if (!$('.no-elements-available').length) {
            // new page shows the empty placeholder but current page has none: inject it
            if ($emptyAnchor) {
                $emptyAnchor.replaceWith($newNoElements);
            } else {
                $('table.pagin_datatable, table.go_datatable').first().after($newNoElements);
            }
        } else {
            $('.no-elements-available').show();
        }
        if ($emptyAnchor) $emptyAnchor.remove();

        // refresh summary sections that hold derived lists/counts (e.g. registrations email lists)
        const $oldSummary = $('#registrations_summary');
        if ($oldSummary.length) {
            const $newSummary = $newDoc.find('#registrations_summary');
            if ($newSummary.length) {
                $oldSummary.html($newSummary.html());
            } else {
                $oldSummary.remove();
            }
        }

        window._datatablesSavedState = savedStates;
        window._suppressTriggerTogs = true;
        data_tables();
        delete window._datatablesSavedState;
        delete window._suppressTriggerTogs;

        if (typeof window.reloadActiveQuestions === 'function') {
            window.reloadActiveQuestions();
        }
        if (typeof window.applyColumnToggles === 'function') {
            window.applyColumnToggles();
        }
        $(window).scrollTop(savedScrollTop);
        window._datatablesRefreshCount = (window._datatablesRefreshCount || 0) + 1;
    }).fail(function() {
        console.error('refreshDatatables: failed to reload', window.location.href);
        window._datatablesRefreshCount = (window._datatablesRefreshCount || 0) + 1;
    });
}

/**
 * Sets up conditional field visibility based on data attributes.
 * Fields with data-conditional-controller control visibility of fields
 * with data-conditional-show that match the controller's value.
 */
function setupConditionalFields() {
    var initializedControllers = {};
    $('[data-conditional-controller]').each(function() {
        var $controller = $(this);
        var controllerName = $controller.attr('data-conditional-controller');

        // Radio widgets repeat the attribute on their wrapper and on every input:
        // ignore the wrapper, and bind the input group only once
        var $radios = $('input[type="radio"][data-conditional-controller="' + controllerName + '"]');
        var isRadio = $radios.length > 0;
        if (isRadio && !$controller.is(':radio')) {
            return;
        }
        if (initializedControllers[controllerName]) {
            return;
        }
        initializedControllers[controllerName] = true;

        var $group = isRadio ? $radios : $controller;

        function updateVisibility() {
            var selectedValue = isRadio ? $group.filter(':checked').val() : $controller.val();

            // Find all fields that depend on this controller
            $('[data-conditional-show]').each(function() {
                var $field = $(this);
                var showForValue = $field.attr('data-conditional-show');
                var showForValues = showForValue ? showForValue.split(',') : [];
                var $row = $field.closest('tr');

                if (showForValues.indexOf(selectedValue) !== -1) {
                    $row.show();
                } else {
                    $row.hide();
                }
            });
        }

        // Initial state
        updateVisibility();

        // Update on change
        $group.on('change', updateVisibility);
    });
}

// Build an inline SVG chevron tinted with the theme color and apply it as the select background.
function setSelectChevronColor() {
  const priRgb = getComputedStyle(document.body)
    .getPropertyValue('--ter-rgb')
    .trim();

  const svg = `
<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40" viewBox="0 0 40 40">
  <path d="M9.4,12.3l10.4,10.4l10.4-10.4c0.2-0.2,0.5-0.4,0.9-0.4c0.3,0,0.6,0.1,0.9,0.4l3.3,3.3c0.2,0.2,0.4,0.5,0.4,0.9
  c0,0.4-0.1,0.6-0.4,0.9L20.7,31.9c-0.2,0.2-0.5,0.4-0.9,0.4c-0.3,0-0.6-0.1-0.9-0.4L4.3,17.3c-0.2-0.2-0.4-0.5-0.4-0.9
  c0-0.4,0.1-0.6,0.4-0.9l3.3-3.3c0.2-0.2,0.5-0.4,0.9-0.4S9.1,12.1,9.4,12.3z"
  fill="rgba(${priRgb},0.725)"/>
</svg>`;

  const encoded = encodeURIComponent(svg)
    .replace(/'/g, "%27")
    .replace(/"/g, "%22");

    $('select:not(.dt-input)').css(
      'background-image',
      `url("data:image/svg+xml,${encoded}")`
    );
}

// Mark the sidebar link matching the current URL as selected and scroll it into center view.
function show_sidebar_active() {
    // set select on sidebar, pick only the most specific match
    var currentUrl = window.location.pathname.replace(/\/$/, '');
    var bestMatch = null;
    var bestLen = -1;

    // on equal match the first link wins, so pinned and recent links take precedence over the normal ones
    $('.sidebar-link').each(function() {
      var linkHref = $(this).attr('href').replace(/\/$/, '');
      var safeHref = linkHref.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      var regex = new RegExp('^' + safeHref + '(?:$|\\/.*)');

      var match;
      if (linkHref.endsWith('manage'))
        match = currentUrl.endsWith('manage');
      else
        match = regex.test(currentUrl);

      if (match && linkHref.length > bestLen) {
        bestMatch = this;
        bestLen = linkHref.length;
      }
    });

    if (bestMatch) {
        $(bestMatch).addClass('select');
        // the module holding the active page is shown open
        $(bestMatch).closest('.sidebar-module').addClass('is-open has-active')
            .find('.sidebar-module-toggle').attr('aria-expanded', 'true');
    }

    // scroll sidebar to center the active link
    var $active = $('.sidebar-link.select').first();
    if ($active.length) {
      var $sidebar = $('#sidebar .inner');
      var sidebarScrollTop = $sidebar.scrollTop();
      var sidebarHeight = $sidebar.height();
      var itemTop = $active.offset().top - $sidebar.offset().top + sidebarScrollTop;
      var itemHeight = $active.outerHeight();
      $sidebar.scrollTop(itemTop - (sidebarHeight - itemHeight) / 2);
    }

}

// Load the PDF library and then its fonts, once; a failed load can be retried.
let pdfmakePromise = null;
function load_pdfmake() {
    if (!pdfmakePromise) {
        pdfmakePromise = window.pdfmake_scripts.reduce(function(previous, src) {
            return previous.then(function() {
                return new Promise(function(resolve, reject) {
                    const script = document.createElement('script');
                    script.src = src;
                    script.onload = resolve;
                    script.onerror = reject;
                    document.head.appendChild(script);
                });
            });
        }, Promise.resolve()).catch(function(error) {
            pdfmakePromise = null;
            throw error;
        });
    }
    return pdfmakePromise;
}

// DataTables PDF export button, loading its heavy library only when clicked.
const dt_pdf_button = {
    extend: 'pdfHtml5',
    available: function() { return true; },
    action: function(e, dt, button, config, cb) {
        const api_button = this;
        load_pdfmake().then(function() {
            DataTable.ext.buttons.pdfHtml5.action.call(api_button, e, dt, button, config, cb);
        }).catch(function() {
            cb();
            $.toast({
                text: window.pdfmake_error,
                showHideTransition: 'slide',
                icon: 'error',
                position: 'top-center',
                textAlign: 'center',
                hideAfter: false
            });
        });
    }
};

// Initialize client-side (go_datatable) and server-side (pagin_datatable) DataTables,
// applying sort/visibility config, row reorder, tooltips, and saved state.
function data_tables() {
    // DataTables assets are loaded only on pages that need them
    if (typeof DataTable === 'undefined') {
        return;
    }

    window.datatables = window.datatables || {};

    // when the page already offers an explicit CSV export button (see elements/table/header.html),
    // drop the redundant 'csv' DataTables export button to avoid duplicate export options
    var has_explicit_export = document.querySelector('.orga-buttons a[href*="/export/"]') !== null;
    var dt_export_buttons = has_explicit_export ? ['copy', 'excel', dt_pdf_button, 'print'] : ['copy', 'csv', 'excel', dt_pdf_button, 'print'];

    $('table.go_datatable').each(function() {
        const $table = $(this);

        const $tbody = $table.find('tbody');
        const rowCount = $tbody.find('tr').length;

        if (rowCount === 0) {
            $table.hide();
            return;
        }

        // assign random id
        if (!$table.attr('id')) {
            const randomId = 'table-' + Math.random().toString(36).substr(2, 9);
            $table.attr('id', randomId);
        }

        const tableId = $table.attr('id');

        var thList = $table.find('thead th');
        var disable_sort_columns = [];

        // disable sort for empty thead th
        thList.each(function (index) {
            if ($(this).text().trim() === '') {
                disable_sort_columns.push(index);
            }
        });

        let table_no_header_cols = $table.attr('no_header_cols');
        if (table_no_header_cols) {
            if (table_no_header_cols === "all") {
                var thList = $table.find('thead th');
                var totalColumns = thList.length;
                disable_sort_columns = Array.from({length: totalColumns}, (_, i) => i);
            } else {
                disable_sort_columns = disable_sort_columns.concat(
                    JSON.parse(table_no_header_cols)
                );
            }
        }

        let hide_columns = [];
        if (window.hideColumnsIndexMap && typeof window.hideColumnsIndexMap === 'object') {
            Object.keys(window.hideColumnsIndexMap).forEach(function(key) {
                var value = window.hideColumnsIndexMap[key];
                hide_columns.push(...value);
            });
        }

        var is_reorder = $table.hasClass('row_reorder');
        var full_layout = !is_reorder && rowCount >= 10;
        var no_buttons = $table.attr('no_buttons') !== undefined;
        // opt-in: keep export buttons also on short tables, that would otherwise get the minimal layout
        var force_buttons = !no_buttons && $table.attr('force_buttons') !== undefined;
        // opt-in: add a global text search box, for tables where per-column searchDropdown isn't enough
        var show_search = $table.attr('show_search') !== undefined;
        var export_buttons = { buttons: dt_export_buttons };
        var search_top_start = show_search ? 'search' : null;

        var dtConfig = {
            language: window.dt_language || {},
            scrollX: true,
            responsive: window.enviro === 'prod',
            stateSave: false,
            paging: full_layout,
            layout: full_layout
                ? (no_buttons
                    ? { topStart: search_top_start, topEnd: null, bottomStart: 'pageLength', bottomEnd: 'paging' }
                    : { topStart: search_top_start, topEnd: null, bottomStart: 'pageLength', bottomEnd: 'paging', bottom2: export_buttons })
                : { topStart: search_top_start, topEnd: null, bottomStart: null, bottomEnd: null,
                    bottom2: force_buttons ? export_buttons : null },
            columnControl: ['order', 'searchDropdown'],
            lengthMenu: [[25, 50, 100, 250, 500, 1000], [25, 50, 100, 250, 500, 1000]],
            order: [],
            ordering: {
                indicators: false,
                handler: false
            },
            columnDefs: [
                { orderable: false, targets: disable_sort_columns },
                { visible: false, targets: hide_columns },
                { columnControl: [], targets: disable_sort_columns }
            ],
            rowCallback: function (row, data) {
              $('td', row).each(function (i) {
                var tip = $(this).attr('tooltip');
                if (tip) {
                  $(this).attr('title', tip);
                }
              })
            }
        };

        if (is_reorder) {
            dtConfig.rowReorder = { selector: 'td.reorder-handle', update: false };
        }

        const table = new DataTable('#' + tableId, dtConfig);

        if (is_reorder) {
            var reorderUrl = $table.data('reorder-url');
            var reorderModel = $table.data('reorder-model');
            // One request in flight per table; drops made meanwhile only send the latest order
            var reorderInFlight = false;
            var reorderPending = null;
            var sendReorder = function(uuids) {
                reorderInFlight = true;
                $.ajax({
                    url: reorderUrl,
                    type: 'POST',
                    contentType: 'application/json',
                    data: JSON.stringify({ model: reorderModel, uuids: uuids })
                }).always(function() {
                    reorderInFlight = false;
                    if (reorderPending) {
                        var next = reorderPending;
                        reorderPending = null;
                        sendReorder(next);
                    }
                });
            };
            table.on('row-reorder', function() {
                var uuids = [];
                $table.find('tbody tr[id]').each(function() {
                    uuids.push($(this).attr('id'));
                });
                if (uuids.length && reorderUrl && reorderModel) {
                    if (reorderInFlight) {
                        reorderPending = uuids;
                    } else {
                        sendReorder(uuids);
                    }
                }
            });
        }


        for (const index of hide_columns) {
            var column = table.column(index);
            column.visible(false);
        };

        window.datatables[tableId] = table;

        if (window._datatablesSavedState && window._datatablesSavedState[tableId]) {
            const state = window._datatablesSavedState[tableId];
            let needDraw = false;
            if (state.search) { table.search(state.search); needDraw = true; }
            if (state.colSearches) {
                state.colSearches.forEach(function(colSearch, i) {
                    if (colSearch) { table.column(i).search(colSearch); needDraw = true; }
                });
            }
            if (state.columnControl) {
                // replay the saved ColumnControl state: its components listen for stateLoaded
                $(table.table().node()).trigger('stateLoaded.dt', [
                    table.settings()[0],
                    { columnControl: state.columnControl },
                ]);
                needDraw = true;
            }
            if (state.order && state.order.length) { table.order(state.order); needDraw = true; }
            if (needDraw) table.draw(false);
            if (state.page) table.page(state.page).draw(false);
        }
    });

    if (Array.isArray(window.trigger_togs) && !window._suppressTriggerTogs) {
        window.trigger_togs.forEach(function(togValue) {
            if (togValue.startsWith('.') || togValue.startsWith('#')) {
                $(togValue).each(function() {
                    this.dispatchEvent(new MouseEvent('click', { bubbles: true }));
                });
            } else {
                if (togValue == '#load_accounting') {
                    document.querySelector('#load_accounting').dispatchEvent(new MouseEvent('click', { bubbles: true }));
                } else {
                    $('a.table_toggle[tog="' + togValue + '"]').each(function() {
                        this.dispatchEvent(new MouseEvent('click', { bubbles: true }));
                    });
                }
            }
        });
    }

    $('table.pagin_datatable').each(function() {
        const $table = $(this);

        // assign random id
        if (!$table.attr('id')) {
            const randomId = 'table-' + Math.random().toString(36).substr(2, 9);
            $table.attr('id', randomId);
        }
        const tableId = $table.attr('id');

        if (window.datatables && window.datatables[tableId]) {
            return;
        }

        window._datatablesInitPending = (window._datatablesInitPending || 0) + 1;

        const url = $table.attr('url');

        var thList = $table.find('thead th');
        var disable_sort_columns = [];

        // disable sort for empty thead th, and for columns not backed by the database
        thList.each(function (index) {
            if ($(this).text().trim() === '' || $(this).attr('no_sort') !== undefined) {
                disable_sort_columns.push(index);
            }
        });

        const table = new DataTable('#' + tableId, {
            language: window.dt_language || {},
            lengthMenu: [[25, 50, 100, 250, 500, 1000, 2500, 5000, 10000], [25, 50, 100, 250, 500, 1000, 2500, 5000, 10000]],
            ajax: {
                url: url,
                type: 'POST'
            },
            serverSide: true,
            stateSave: false,
            columnControl: [
                {
                    target: 0,
                    content: ['order', 'searchDropdown']
                },
            ],
            ordering: {
                indicators: false,
                handler: false
            },
            columnDefs: [
                { orderable: false, targets: disable_sort_columns },
                { searchable: false, targets: disable_sort_columns },
                { columnControl: [], targets: disable_sort_columns }
            ],
            layout: { topStart: null, topEnd: null, bottomStart: 'pageLength', bottomEnd: 'paging', bottom2: { buttons: dt_export_buttons } },
            /*
            initComplete: function () {
                this.api()
                    .columns()
                    .every(function () {
                        let column = this;
                        let title = column.footer().textContent;

                        // Create input element
                        let input = document.createElement('input');
                        input.placeholder = title;
                        column.footer().replaceChildren(input);

                        // Event listener for user input
                        input.addEventListener('keyup', () => {
                            if (column.search() !== this.value) {
                                column.search(input.value).draw();
                            }
                        });
                    });
            }
            */
        });

        window.datatables = window.datatables || {};
        window.datatables[tableId] = table;

        table.one('init.dt', function() {
            window._datatablesInitPending = Math.max(0, (window._datatablesInitPending || 0) - 1);
        });

    });
}

// Wire .post_popup clicks to POST for popup content and show the result in the modal.
function post_popup() {
    $(document).on('click', '.post_popup', function (e) {

        start_spinner();

        request = $.ajax({
            url: window.location,
            method: "POST",
            data: { popup: 1, idx: $(this).attr("pop"), tp: $(this).attr("fie") },
            datatype: "json",
        });

        request.done(function(res) {
            stop_spinner();

            if (res.k == 0) return;

            window.openLmModal(res.v, 'popup');

            $('#lm-modal .hide').hide();
        });

        request.fail(function(res) {
            stop_spinner();
        });

        return false;
    });
}

// POST the chosen UI language to the server.
function selectLanguage(lang) {
    xhttp.open("POST", set_language_url, true);
    xhttp.setRequestHeader("Content-type", "application/x-www-form-urlencoded");
    xhttp.send("language=" + lang);
}

// Return an HTML-escaped (XSS-safe) version of the input string.
function stripHTML(dirtyString) {
  var container = document.createElement('div');
  var text = document.createTextNode(dirtyString);
  container.appendChild(text);
  return container.innerHTML; // innerHTML will be a xss safe string
}

// String.format/f: replace {0}, {1}, ... placeholders with the given arguments.
String.prototype.format = String.prototype.f = function() {
    var s = this,
        i = arguments.length;

    while (i--) {
        s = s.replace(new RegExp('\\{' + i + '\\}', 'gm'), arguments[i]);
    }
    return s;
};

// Convert a string into a URL-safe slug (lowercase, accents stripped, hyphen-separated).
function slugify(str) {
  return String(str)
    .normalize('NFKD') // split accented characters into their base characters and diacritical marks
    .replace(/[\u0300-\u036f]/g, '') // remove all the accents, which happen to be all in the \u03xx UNICODE block.
    .trim() // trim leading or trailing whitespace
    .toLowerCase() // convert to lowercase
    .replace(/[^a-z0-9 -]/g, '') // remove non-alphanumeric characters
    .replace(/\s+/g, '-') // replace spaces with hyphens
    .replace(/-+/g, '-'); // remove consecutive hyphens
}

// Fallback String.format polyfill if not already defined above.
if (!String.prototype.format) {
  String.prototype.format = function() {
    var args = arguments;
    return this.replace(/{(\d+)}/g, function(match, number) {
      return typeof args[number] != 'undefined'
        ? args[number]
        : match
      ;
    });
  };
}

// Copy a link to the clipboard on .copy-link-btn click, with temporary check-icon feedback.
function copyClipboardButton() {
    // Copy link to clipboard functionality (jQuery)
    $(document).on('click', '.copy-link-btn', function (e) {
        e.preventDefault();

        const $btn = $(this);
        const url = window.location.origin + $btn.data('url');

        navigator.clipboard.writeText(url).then(function () {
            const $icon = $btn.find('i');
            const originalClass = $icon.attr('class');

            $icon.attr('class', 'fa-solid fa-check');
            $btn.css('color', '#28a745');

            setTimeout(function () {
                $icon.attr('class', originalClass);
                $btn.css('color', '');
            }, 2000);
        }).catch(function (err) {
            console.error('Failed to copy:', err);
        });
    });

    $('.opt-card-desc').each(function () {
        var len = $(this).text().trim().length;
        var size = len < 60 ? '0.85em' : len < 120 ? '0.75em' : len < 200 ? '0.65em' : '0.55em';
        $(this).css('font-size', size);
    });

}

});

// ========== Tooltips ==========

// Tooltips are positioned with Floating UI and shown through delegated hover events, so elements added later
// (DataTables redraws, ajax content, modals) need no initialization. Only one tooltip is visible at a time.

// Return the next sibling of el if it is a span (the hidden content of the character / generic tooltips).
function lmTipNextSpan(el) {
    const next = el.nextElementSibling;
    return next && next.tagName === 'SPAN' ? next : null;
}

// Return the translated tooltip text for links made only of an edit / up / down / trash icon.
function lmTipIconText(el) {
    const texts = window['icon_texts'] || {};
    const icons = {'fa-edit': 'edit', 'fa-arrow-up': 'up', 'fa-arrow-down': 'down', 'fa-trash': 'delete'};
    for (const [iconClass, key] of Object.entries(icons)) {
        if (!el.querySelector('i.' + iconClass)) continue;
        const custom = el.getAttribute('data-' + iconClass.replace('fa-', '') + '-tooltip');
        return custom || texts[key] || null;
    }
    return null;
}

// Return the closest previous sibling of el matching selector, or el itself.
function lmTipPrevMatch(el, selector) {
    for (let prev = el.previousElementSibling; prev; prev = prev.previousElementSibling) {
        if (prev.matches(selector)) return prev;
    }
    return el;
}

// Hover rules, checked in order on the hovered element: the first one returning content wins.
// Rules with "full" are active only in prod / dev, to keep automated test pages free of hover popups.
const LM_TIP_RULES = [
    {selector: '.exp-call', html: el => el.getAttribute('data-call-descr')},
    {selector: '.has_show_char', node: lmTipNextSpan, classes: 'lm-tip-char', placement: 'bottom-start'},
    {selector: '.has_show_tooltip', node: lmTipNextSpan, placement: 'bottom-end'},
    {selector: '.lm_tooltip', full: true, node: el => el.querySelector(':scope > .lm_tooltiptext'), classes: 'lm-tip-lm'},
    {selector: '.explain-icon', full: true, click: true, text: el => el.parentElement.getAttribute('descr'),
        classes: 'lm-tip-lm', placement: 'bottom-start', reference: el => lmTipPrevMatch(el, '.sidebar-link')},
    {selector: '[qtip]', full: true, text: el => el.getAttribute('qtip')},
    {selector: 'a', full: true, text: lmTipIconText},
];

// Tooltips bound directly to an element with lmTipBind (checked before the rules).
const lmTipBound = new WeakMap();

// Currently visible tooltip.
const lmTipState = {tip: null, anchor: null, cleanup: null};

// Bind a tooltip to a single element; options are the same of a rule, without selector.
function lmTipBind(el, options) {
    lmTipBound.set(el, options);
}

// Build the tooltip content node from a rule, or return null if the element has nothing to show.
function lmTipContent(rule, el) {
    const content = document.createElement('div');
    content.className = 'lm-tip-content';
    if (rule.node) {
        const source = rule.node(el);
        if (!source) return null;
        // Keep the source classes (but not the hiding ones), since its styles are scoped on them
        content.classList.add(...[...source.classList].filter(cls => cls !== 'hide' && cls !== 'lm_tooltiptext'));
        for (const child of source.childNodes) content.appendChild(child.cloneNode(true));
    } else if (rule.html) {
        const html = rule.html(el);
        if (!html) return null;
        content.innerHTML = html;
    } else {
        const text = rule.text(el);
        if (!text) return null;
        content.textContent = text;
    }
    return content.childNodes.length ? content : null;
}

// Find the rule matching el that has content to show.
function lmTipMatch(el) {
    const bound = lmTipBound.get(el);
    if (bound) {
        const content = lmTipContent(bound, el);
        return content ? {rule: bound, content: content} : null;
    }
    const full = window.enviro == 'prod' || window.enviro == 'dev';
    for (const rule of LM_TIP_RULES) {
        if (rule.full && !full) continue;
        if (!el.matches(rule.selector)) continue;
        const content = lmTipContent(rule, el);
        if (content) return {rule: rule, content: content};
    }
    return null;
}

// Show a tooltip with content next to reference (an element or a Floating UI virtual element).
function lmTipShow(anchor, reference, content, options = {}) {
    lmTipHide();
    if (!window.FloatingUIDOM) return;
    const {computePosition, autoUpdate, offset, flip, shift} = window.FloatingUIDOM;

    const tip = document.createElement('div');
    tip.className = 'lm-tip' + (options.classes ? ' ' + options.classes : '');
    tip.setAttribute('role', 'tooltip');
    tip.appendChild(content);
    // Inside a modal dialog the tooltip must live in the dialog to stay above it
    const dialog = anchor && anchor.closest ? anchor.closest('dialog[open]') : null;
    (dialog || document.body).appendChild(tip);

    const update = function() {
        if (anchor && anchor.isConnected === false) {
            lmTipHide();
            return;
        }
        computePosition(reference, tip, {
            placement: options.placement || 'bottom',
            strategy: 'fixed',
            middleware: [offset(6), flip(), shift({padding: 8})],
        }).then(function({x, y}) {
            tip.style.left = x + 'px';
            tip.style.top = y + 'px';
            tip.classList.add('lm-tip-visible');
        });
    };

    lmTipState.tip = tip;
    lmTipState.anchor = anchor;
    lmTipState.cleanup = reference instanceof Element ? autoUpdate(reference, tip, update) : (update(), null);
}

// Hide the visible tooltip, if any.
function lmTipHide() {
    if (lmTipState.cleanup) lmTipState.cleanup();
    if (lmTipState.tip) lmTipState.tip.remove();
    lmTipState.tip = null;
    lmTipState.anchor = null;
    lmTipState.cleanup = null;
}

// Show the tooltip of el, if it has one; return true if shown.
function lmTipOpen(el) {
    const match = lmTipMatch(el);
    if (!match) return false;
    const reference = match.rule.reference ? match.rule.reference(el) : el;
    lmTipShow(el, reference, match.content, match.rule);
    return true;
}

// mouseenter / mouseleave do not bubble, so they are caught in the capture phase on every element.
document.addEventListener('mouseenter', function(event) {
    if (event.target instanceof Element) lmTipOpen(event.target);
}, true);

document.addEventListener('mouseleave', function(event) {
    if (event.target === lmTipState.anchor) lmTipHide();
}, true);

// Click opens the tooltips of rules with "click" (touch devices), and closes any other tooltip.
document.addEventListener('click', function(event) {
    const target = event.target instanceof Element ? event.target : null;
    const clickable = target && target.closest('.explain-icon');
    if (clickable && lmTipState.anchor !== clickable) {
        lmTipOpen(clickable);
        return;
    }
    if (!clickable) lmTipHide();
}, true);

document.addEventListener('keydown', function(event) {
    if (event.key === 'Escape') lmTipHide();
});

// Tooltips placed in a modal dialog are removed when it closes, since its content is replaced on reopen.
// The close event does not bubble, so it is caught in the capture phase.
document.addEventListener('close', function(event) {
    if (event.target.tagName === 'DIALOG' && lmTipState.tip && event.target.contains(lmTipState.tip)) lmTipHide();
}, true);

// Max size of picked files buffered in memory, larger ones are uploaded as picked.
const LM_FILE_BUFFER_MAX = 10 * 1024 * 1024;
// Max wait for a picked file to be read, before using it as picked.
const LM_FILE_BUFFER_TIMEOUT = 30000;

// Show a persistent error toast about picked files.
function warnFileError(text) {
    if (!text || !$.toast) return;
    $.toast({
        text: text,
        showHideTransition: 'slide',
        icon: 'error',
        position: 'top-center',
        textAlign: 'center',
        hideAfter: false
    });
}

// Read a file in memory; resolves to the original if too big, or to null if unreadable.
function bufferFile(file) {
    if (file.size > LM_FILE_BUFFER_MAX) return Promise.resolve(file);
    let timer;
    const read = file.arrayBuffer().then(function(buffer) {
        return new File([buffer], file.name, {type: file.type, lastModified: file.lastModified});
    });
    const timeout = new Promise(function(resolve, reject) {
        timer = setTimeout(function() { reject(new Error('timeout')); }, LM_FILE_BUFFER_TIMEOUT);
    });
    return Promise.race([read, timeout]).catch(function(err) {
        console.error('Failed to read file:', err);
        return null;
    }).finally(function() {
        clearTimeout(timer);
    });
}

// Read files in memory so cloud-backed files stay uploadable, warning once if any is too big or unreadable.
function bufferFiles(files) {
    if (files.some(function(file) { return file.size > LM_FILE_BUFFER_MAX; })) {
        warnFileError(window.lmFileTooLargeText);
    }
    return Promise.all(files.map(bufferFile)).then(function(buffered) {
        if (buffered.includes(null)) warnFileError(window.lmFileReadErrorText);
        return buffered.map(function(file, idx) { return file || files[idx]; });
    });
}

// Read a single file in memory; resolves to the original if too big or unreadable.
window.lmBufferFile = function(file) {
    return bufferFiles([file]).then(function(buffered) { return buffered[0]; });
};

// Buffer files picked in any file input.
document.addEventListener('change', function(event) {
    const input = event.target;
    if (!(input instanceof HTMLInputElement) || input.type !== 'file') return;
    // a newer pick (or a clear) on the same input supersedes any pending one
    input.lmPicked = null;
    input.lmBuffering = null;
    input.lmPending = false;
    if (!input.files || !input.files.length || typeof DataTransfer === 'undefined') return;

    const picked = Array.from(input.files);
    input.lmPicked = picked;
    input.lmPending = true;

    // exposed so other change handlers reuse the buffered files instead of reading them again
    input.lmBuffering = bufferFiles(picked);
    input.lmBuffering.then(function(buffered) {
        if (input.lmPicked !== picked) return;
        if (buffered.every(function(file, idx) { return file === picked[idx]; })) return;
        try {
            const transfer = new DataTransfer();
            buffered.forEach(function(file) { transfer.items.add(file); });
            input.files = transfer.files;
        } catch (err) {
            console.error('Failed to replace picked files:', err);
        }
    }).finally(function() {
        if (input.lmPicked === picked) input.lmPending = false;
    });
}, true);

// Whether a file input of the form is still being buffered.
function formHasPendingFiles(form) {
    return Array.from(form.elements).some(function(el) { return el.lmPending; });
}

// Run callback once all files picked in the form are buffered, right away if none is pending.
function whenFilesBuffered(form, callback) {
    if (!formHasPendingFiles(form)) return callback();
    const wait = setInterval(function() {
        if (formHasPendingFiles(form)) return;
        clearInterval(wait);
        callback();
    }, 100);
}

// Delay form submit until its picked files are buffered, sending it once.
document.addEventListener('submit', function(event) {
    const form = event.target;
    if (!formHasPendingFiles(form)) return;
    const submitter = event.submitter;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (form.lmAwaitingFiles) return;
    form.lmAwaitingFiles = true;
    whenFilesBuffered(form, function() {
        form.lmAwaitingFiles = false;
        if (!form.requestSubmit) return nativeFormSubmit.call(form);
        form.requestSubmit(submitter && submitter.form === form ? submitter : undefined);
    });
}, true);

// Exposed for code that reads a form outside of its submit event (eg building a FormData).
window.lmWhenFilesBuffered = whenFilesBuffered;

// Programmatic submits skip the submit event, so they are delayed here.
const nativeFormSubmit = HTMLFormElement.prototype.submit;
HTMLFormElement.prototype.submit = function() {
    const form = this;
    if (!formHasPendingFiles(form)) return nativeFormSubmit.call(form);
    if (form.lmAwaitingFiles) return;
    form.lmAwaitingFiles = true;
    whenFilesBuffered(form, function() {
        form.lmAwaitingFiles = false;
        nativeFormSubmit.call(form);
    });
};
