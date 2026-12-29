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
"""Unit tests for the HTML sanitizer used on organizer-written custom texts."""

from larpmanager.tests.unit.base import BaseTestCase
from larpmanager.utils.core.sanitize import _sanitize_html


class TestSanitizeHtml(BaseTestCase):
    """Tests that inline styles survive while script vectors are removed."""

    def test_visual_styles_are_kept(self) -> None:
        """Box-model, color and flex declarations are preserved."""
        html = '<div class="card" style="padding:1rem;border-radius:8px;background-color:#fff;display:flex">x</div>'
        assert (
            _sanitize_html(html)
            == '<div class="card" style="padding:1rem;border-radius:8px;background-color:#fff;display:flex;">x</div>'
        )

    def test_positioning_is_dropped(self) -> None:
        """Positioning declarations are removed, the others kept."""
        html = '<div style="position:fixed;top:0;z-index:999;color:red">x</div>'
        assert _sanitize_html(html) == '<div style="color:red;">x</div>'

    def test_dangerous_values_drop_the_style(self) -> None:
        """A style loading a url or running an expression is removed entirely."""
        assert _sanitize_html('<div style="background:url(https://a.b/c.png);color:red">x</div>') == "<div>x</div>"
        assert _sanitize_html('<div style="width:expression(alert(1))">x</div>') == "<div>x</div>"

    def test_scripts_and_handlers_are_removed(self) -> None:
        """Event handlers, script tags and javascript links are stripped."""
        html = (
            '<p style="color:red" onclick="alert(1)">x</p><script>alert(1)</script><a href="javascript:alert(1)">l</a>'
        )
        assert _sanitize_html(html) == '<p style="color:red;">x</p><a>l</a>'

    def test_style_cannot_break_out_of_attribute(self) -> None:
        """Quotes inside a style value stay escaped within the attribute."""
        result = _sanitize_html('<span style="color:red&quot; onmouseover=&quot;alert(1)">x</span>')
        assert ' onmouseover="' not in result

    def test_plain_symbols_are_kept(self) -> None:
        """Bare ampersands and angle brackets of plain text are escaped, never cut or altered."""
        cases = {
            "I work in R&D": "I work in R&amp;D",
            "I work in R&D and love it": "I work in R&amp;D and love it",
            "a & b &": "a &amp; b &amp;",
            "&foo; &#12": "&amp;foo; &amp;#12",
            "I <3 you": "I &lt;3 you",
            "x <b": "x &lt;b",
            "<p>5 < 6</p>": "<p>5 &lt; 6</p>",
            "&amp; &egrave; &#233; &#xE9;": "&amp; &egrave; &#233; &#xE9;",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                assert _sanitize_html(text) == expected

    def test_link_parameters_are_kept(self) -> None:
        """Query parameters named as an entity are not decoded."""
        assert _sanitize_html('<a href="/x?a=1&copy=2">l</a>') == '<a href="/x?a=1&amp;copy=2">l</a>'

    def test_encoded_scheme_is_removed(self) -> None:
        """A javascript scheme hidden by entities is still dropped."""
        for scheme in ("javascript&colon;", "&#106;avascript:", "java&Tab;script:"):
            with self.subTest(scheme=scheme):
                assert _sanitize_html(f'<a href="{scheme}alert(1)">l</a>') == "<a>l</a>"

    def test_code_is_removed_with_its_content(self) -> None:
        """The content of scripts and styles is not shown as text."""
        assert _sanitize_html("<style>p{color:red}</style><p>a</p><script>if(a<b){}</script>b") == "<p>a</p>b"

    def test_embeds(self) -> None:
        """Videos and allowed players are kept only on request, any other embedded page is removed."""
        player = '<iframe src="https://www.youtube.com/embed/abc" width="560" allowfullscreen></iframe>'
        video = '<video controls width="300"><source src="/media/a.mp4" type="video/mp4"></video>'
        assert _sanitize_html(player, embeds=True) == player
        assert _sanitize_html(video, embeds=True) == video
        assert _sanitize_html(f"a{player}{video}b") == "ab"
        for src in (
            "javascript:alert(1)",
            "https://evil.example/www.youtube.com/embed/abc",
            "https://www.youtube.com.evil.example/embed/abc",
            "https://www.youtube.com@evil.example/embed/abc",
            "data:text/html,x",
            "/logout/",
        ):
            with self.subTest(src=src):
                html = f'a<iframe src="{src}" srcdoc="x" onload="run()"></iframe>b'
                assert _sanitize_html(html, embeds=True) == "ab"
        html = f'{player[:-10]} onload="run()" srcdoc="x"></iframe>'
        assert "run()" not in _sanitize_html(html, embeds=True)
