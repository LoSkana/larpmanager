/* Ranking drag-reorder widget */
(function ($) {
    'use strict';

    function initRanking($root) {
        var $list = $root.find('.ranking-list');
        var $hidden = $root.find('input[type="hidden"]');
        var maxRank = parseInt($root.data('max-rank'), 10) || 0;
        var $dragItem = null;
        var $lastDragTarget = null;
        var dragStartOrder = '';

        function currentOrder() {
            return $list.find('.ranking-item').map(function () {
                return $(this).data('uuid');
            }).get().join(',');
        }

        // Show the rows in the order held by the hidden input, returning whether it holds any listed row
        function applyHiddenOrder() {
            var matched = false;
            ($hidden.val() || '').split(',').filter(Boolean).reverse().forEach(function (uuid) {
                var $item = $list.find('.ranking-item').filter(function () {
                    return String($(this).data('uuid')) === uuid;
                });
                if ($item.length) matched = true;
                $item.prependTo($list);
            });
            return matched;
        }

        // Until the order is changed or confirmed, show every row as unranked and submit nothing
        function showUnconfirmed() {
            $list.find('.ranking-item').addClass('ranking-unranked').find('.ranking-position').text('');
            $hidden.val('');
            $root.find('.ranking-confirm').removeClass('hide');
        }

        // Load the order held by the hidden input: one without any listed row does not confirm the ranking
        function loadHiddenOrder() {
            if (!applyHiddenOrder() && $root.data('needs-confirm')) showUnconfirmed();
            else syncHiddenInput();
        }

        // Number the ranked rows, flag the others, and store the ranked uuids in the hidden input
        function syncHiddenInput() {
            var uuids = [];
            $list.find('.ranking-item').each(function (index) {
                var ranked = maxRank === 0 || index < maxRank;
                $(this).toggleClass('ranking-unranked', !ranked);
                $(this).find('.ranking-position').text(ranked ? (index + 1) + '.' : '');
                if (ranked) uuids.push($(this).data('uuid'));
            });
            $hidden.val(uuids.join(','));
            $root.find('.ranking-confirm').addClass('hide');
        }

        $list.on('dragstart', '.ranking-item', function () {
            $dragItem = $(this);
            dragStartOrder = currentOrder();
            setTimeout(function () {
                if ($dragItem) $dragItem.addClass('ranking-dragging');
            }, 0);
        });

        $list.on('dragover', '.ranking-item', function (e) {
            e.preventDefault();
            var $target = $(this);
            if (!$dragItem || $target.is($dragItem) || $target.is($lastDragTarget)) return false;
            $lastDragTarget = $target;
            var pos = $dragItem[0].compareDocumentPosition($target[0]);
            if (pos & Node.DOCUMENT_POSITION_FOLLOWING) {
                $dragItem.insertAfter($target);
            } else {
                $dragItem.insertBefore($target);
            }
            return false;
        });

        $list.on('dragend', '.ranking-item', function () {
            if ($dragItem) $dragItem.removeClass('ranking-dragging');
            $dragItem = null;
            $lastDragTarget = null;
            // A row dropped back in place does not confirm the order
            if (currentOrder() !== dragStartOrder) syncHiddenInput();
        });

        // Button fallback for touch devices, where native drag and drop is not available
        $list.on('click', '.ranking-up', function (e) {
            e.preventDefault();
            var $item = $(this).closest('.ranking-item');
            var $prev = $item.prev('.ranking-item');
            if (!$prev.length) return;
            $item.insertBefore($prev);
            syncHiddenInput();
        });

        $list.on('click', '.ranking-down', function (e) {
            e.preventDefault();
            var $item = $(this).closest('.ranking-item');
            var $next = $item.next('.ranking-item');
            if (!$next.length) return;
            $item.insertAfter($next);
            syncHiddenInput();
        });

        $root.on('click', '.ranking-confirm', function (e) {
            e.preventDefault();
            syncHiddenInput();
        });

        // A value set from outside (restored draft) is shown in the list
        $hidden.on('change', function () {
            if ($hidden.val()) loadHiddenOrder();
        });

        // After a validation error the input holds the submitted order, while the rows show the saved one
        loadHiddenOrder();
    }

    window.addEventListener('DOMContentLoaded', function () {
        $('.ranking').each(function () { initRanking($(this)); });
    });

}(jQuery));
