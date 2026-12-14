window.addEventListener('DOMContentLoaded', function () {

    // Animated counters for hero stats
    var counters = document.querySelectorAll('.key-number-value');
    var speed = 60;

    counters.forEach(function (counter) {
        counter.innerText = '0';
        var updateCount = function () {
            var target = +counter.getAttribute('data-target');
            var count = +counter.innerText.replace('+', '');
            var increment = target / speed;

            if (count < target) {
                counter.innerText = Math.ceil(count + increment);
                setTimeout(updateCount, 10);
            } else {
                counter.innerText = target;
            }

            counter.innerText += '+';
        };
        updateCount();
    });

    // Scroll-snap strip navigation
    document.querySelectorAll('.strip-nav button[data-strip], .classic-strip-btn[data-strip]').forEach(function (button) {
        button.addEventListener('click', function () {
            var strip = document.getElementById(button.dataset.strip);
            if (!strip || !strip.firstElementChild) {
                return;
            }
            var stepWidth = strip.firstElementChild.offsetWidth + 20;
            var behavior = window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
            strip.scrollBy({ left: button.dataset.dir * stepWidth, behavior: behavior });
        });
    });

    // Strips with data-autoscroll advance by one item at a time, back to the start at the end,
    // paused while hovered or focused or while a dialog is open, and never with reduced motion
    if (!window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
        document.querySelectorAll('.classic-strip[data-autoscroll]').forEach(function (strip) {
            var wrap = strip.parentElement;
            var paused = false;
            ['mouseenter', 'focusin', 'touchstart'].forEach(function (name) {
                wrap.addEventListener(name, function () { paused = true; }, { passive: true });
            });
            ['mouseleave', 'focusout'].forEach(function (name) {
                wrap.addEventListener(name, function () { paused = false; });
            });
            setInterval(function () {
                if (paused || document.hidden || document.querySelector('dialog[open]') || !strip.firstElementChild) {
                    return;
                }
                var atEnd = strip.scrollLeft + strip.clientWidth >= strip.scrollWidth - 5;
                if (atEnd) {
                    strip.scrollTo({ left: 0, behavior: 'smooth' });
                } else {
                    strip.scrollBy({ left: strip.firstElementChild.offsetWidth + 20, behavior: 'smooth' });
                }
            }, 4000);
        });
    }

    // Toggle helpers: a.my_toggle shows/hides elements carrying the class in its tog attribute
    document.querySelectorAll('a.my_toggle').forEach(function (toggle) {
        toggle.addEventListener('click', function (event) {
            event.preventDefault();
            var target = toggle.getAttribute('tog');
            if (!target) {
                return;
            }
            document.querySelectorAll('.' + target).forEach(function (element) {
                element.classList.toggle('hide');
            });
        });
    });

    // Slug field with live domain preview
    var refreshSlugPreview = createSlugField('#id_name', function (slug) {
        document.querySelectorAll('.slug_pre').forEach(function (preview) {
            preview.textContent = slug ? 'Preview: https://' + slug + (window.base_domain || '') : 'Preview:';
        });
    });
    var nameInput = document.getElementById('id_name');

    if (refreshSlugPreview && nameInput) {
        refreshSlugPreview();

        // Block organization names without letters or numbers, and repeated submits
        var associationForm = nameInput.closest('form');
        if (associationForm) {
            var submitButton = associationForm.querySelector('[type="submit"]');
            var resubmitDelay = 15000;
            var enableSubmit = function () {
                submitButton.disabled = false;
            };

            associationForm.addEventListener('submit', function (event) {
                if (!/[\p{L}\p{N}]/u.test(nameInput.value)) {
                    event.preventDefault();
                    nameInput.setCustomValidity(nameInput.dataset.invalidMessage);
                    nameInput.reportValidity();
                } else {
                    nameInput.setCustomValidity('');
                    submitButton.disabled = true;
                    // An interrupted submit never navigates away, so it cannot block the form forever
                    setTimeout(enableSubmit, resubmitDelay);
                }
            });
            nameInput.addEventListener('input', function () {
                nameInput.setCustomValidity('');
            });
            // A page restored from the back/forward cache can be submitted again
            window.addEventListener('pageshow', enableSubmit);
        }
    }

    // Demo launch: confirm in a modal first (cloning takes a few seconds), then submit.
    var demoForms = document.querySelectorAll('.get-started-demo-form');
    var demoModal = document.getElementById('demo-confirm-modal');
    var demoConfirmStep = document.getElementById('demo-confirm-step');
    var demoBuildingStep = document.getElementById('demo-building-step');
    var demoProceedButton = document.getElementById('demo-confirm-proceed');
    var demoCloseButton = document.getElementById('demo-confirm-close');
    var pendingDemoForm = null;

    if (demoModal && demoConfirmStep && demoBuildingStep && demoProceedButton) {
        demoForms.forEach(function (form) {
            var card = form.querySelector('.get-started-card');
            if (!card) {
                return;
            }
            card.addEventListener('click', function () {
                pendingDemoForm = form;
                demoConfirmStep.classList.remove('hide');
                demoBuildingStep.classList.add('hide');
                demoModal.showModal();
            });
        });

        demoProceedButton.addEventListener('click', function () {
            if (!pendingDemoForm) {
                return;
            }
            demoConfirmStep.classList.add('hide');
            demoBuildingStep.classList.remove('hide');
            pendingDemoForm.requestSubmit();
        });

        if (demoCloseButton) {
            demoCloseButton.addEventListener('click', function () {
                demoModal.close();
            });
        }

        // Close when clicking the backdrop (outside the dialog bounds)
        demoModal.addEventListener('click', function (event) {
            var rect = demoModal.getBoundingClientRect();
            if (event.clientX < rect.left || event.clientX > rect.right ||
                event.clientY < rect.top || event.clientY > rect.bottom) {
                demoModal.close();
            }
        });
    }

    // Home photo strips: open a photo enlarged, with its caption
    var photoLightbox = document.getElementById('photoLightbox');

    if (photoLightbox) {
        // Image created on first use, so the page holds no image without source
        var lightboxImage = null;
        var lightboxCaption = photoLightbox.querySelector('.image-caption');

        document.querySelectorAll('.classic-zoom').forEach(function (button) {
            button.addEventListener('click', function () {
                var image = button.querySelector('img');
                var caption = button.parentElement.querySelector('.image-caption');
                if (!image) {
                    return;
                }
                if (!lightboxImage) {
                    lightboxImage = document.createElement('img');
                    photoLightbox.insertBefore(lightboxImage, lightboxCaption);
                }
                lightboxImage.src = image.src;
                lightboxImage.alt = image.alt;
                lightboxCaption.textContent = caption ? caption.textContent : '';
                photoLightbox.showModal();
            });
        });

        // Close on any click, on the photo or on the backdrop
        photoLightbox.addEventListener('click', function () {
            photoLightbox.close();
        });
    }

    // Guides list: filter rows by search terms, hiding the groups left empty.
    var guideSearch = document.getElementById('guide-search');
    var guideNoResults = document.getElementById('guide-no-results');

    if (guideSearch && guideNoResults) {
        guideSearch.addEventListener('input', function () {
            var terms = guideSearch.value.toLowerCase().split(/\s+/).filter(Boolean);
            var anyVisible = false;
            document.querySelectorAll('.guide-group').forEach(function (group) {
                var groupVisible = false;
                group.querySelectorAll('.guide-row').forEach(function (row) {
                    var text = row.dataset.search.toLowerCase();
                    row.hidden = !terms.every(function (term) {
                        return text.indexOf(term) !== -1;
                    });
                    groupVisible = groupVisible || !row.hidden;
                });
                group.hidden = !groupVisible;
                anyVisible = anyVisible || groupVisible;
            });
            guideNoResults.hidden = anyVisible;
        });
    }

    // Guides list: play a video in a modal, loading YouTube only on request.
    var guideVideoModal = document.getElementById('guide-video-modal');
    var guideVideoFrame = document.getElementById('guide-video-frame');
    var guideVideoTitle = document.getElementById('guide-video-title');
    var guideVideoClose = document.getElementById('guide-video-close');
    var guideVideoLink = document.getElementById('guide-video-link');

    if (guideVideoModal && guideVideoFrame && guideVideoTitle && guideVideoClose) {
        document.querySelectorAll('.guide-watch').forEach(function (button) {
            button.addEventListener('click', function () {
                guideVideoTitle.textContent = button.dataset.title;
                guideVideoFrame.title = button.dataset.title;
                guideVideoFrame.src = 'https://www.youtube-nocookie.com/embed/' +
                    encodeURIComponent(button.dataset.videoId) + '?autoplay=1';
                if (guideVideoLink) {
                    guideVideoLink.hidden = !button.dataset.url;
                    guideVideoLink.href = button.dataset.url || '#';
                }
                guideVideoModal.showModal();
            });
        });

        guideVideoClose.addEventListener('click', function () {
            guideVideoModal.close();
        });

        // Close when clicking the backdrop (outside the dialog bounds)
        guideVideoModal.addEventListener('click', function (event) {
            var rect = guideVideoModal.getBoundingClientRect();
            if (event.clientX < rect.left || event.clientX > rect.right ||
                event.clientY < rect.top || event.clientY > rect.bottom) {
                guideVideoModal.close();
            }
        });

        // Unload the player on every kind of close, so the audio stops
        guideVideoModal.addEventListener('close', function () {
            guideVideoFrame.src = 'about:blank';
        });
    }

    // Home reel: play the silent loop only while it is on screen, unless the user prefers less motion
    var homeReel = document.querySelector('.home-reel');
    var reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    if (homeReel) {
        if (reducedMotion || !('IntersectionObserver' in window)) {
            homeReel.controls = true;
        } else {
            new IntersectionObserver(function (entries) {
                entries.forEach(function (entry) {
                    if (entry.isIntersecting) {
                        homeReel.play().catch(function () {
                            homeReel.controls = true;
                        });
                    } else {
                        homeReel.pause();
                    }
                });
            }, {threshold: 0.4}).observe(homeReel);
        }
    }

    // Coming back with the browser back button may restore the frozen page from
    // the bfcache: close any stuck modal so the user can start another demo
    window.addEventListener('pageshow', function (event) {
        if (!event.persisted) {
            return;
        }
        pendingDemoForm = null;
        if (demoModal && demoModal.open) {
            demoModal.close();
        }
    });

    window._lmReady = true;

});
