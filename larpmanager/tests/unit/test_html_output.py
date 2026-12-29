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

"""Tests for the output of texts and names written by users in pages, scripts and styles."""

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from django import forms
from django.conf import settings
from django.template.loader import render_to_string

from larpmanager.forms.utils import validate_css
from larpmanager.templatetags.show_tags import script_json
from larpmanager.utils.core.dashboard import _check_otp_priority, _join_names
from larpmanager.utils.io.pdf.engine import _contain_css

MARKUP = "<img src=x onerror=run()>"


def test_dashboard_names_are_escaped() -> None:
    """The names listed in the dashboard messages are escaped, the markup of the message is kept."""
    assert _join_names(["A", MARKUP]) == "A, &lt;img src=x onerror=run()&gt;"
    context: dict = {}
    _check_otp_priority(context, {"k": {"names": [MARKUP]}}, "k", "exe_roles", "Executives")
    html = render_to_string(
        "larpmanager/manage/widgets/helpers.html",
        {"list": [{"text": context["priorities_list"][0][0], "href": "/", "link": "x"}], "typ": "priorities"},
    )
    assert MARKUP not in html
    assert "&lt;img src=x" in html


def test_script_json() -> None:
    """Values are valid JSON unable to close the script block; strings are taken as already serialized."""
    value = {"a": "</script><script>run()</script>&", "b": [1, None, True]}
    for result in (script_json(value), script_json(json.dumps(value))):
        assert "<" not in result
        assert json.loads(result) == value


def test_css_cannot_close_its_tag() -> None:
    """The custom CSS is refused when closing the style tag, and contained when already stored."""
    for css in ("p{color:red} /* </style><script>run()</script> */", "p{} </STYLE >"):
        with pytest.raises(forms.ValidationError):
            validate_css(css)
        assert "</" not in _contain_css(css)
    validate_css("@media (width < 600px) { p { color: red; } }")


def test_field_label_and_help_text() -> None:
    """Labels and help texts keep the formatting, and lose the code."""
    field = SimpleNamespace(
        label=f"<b>Name</b>{MARKUP}", auto_id="id_name", field=SimpleNamespace(required=False), help_text=""
    )
    html = render_to_string("elements/form/label.html", {"field": field})
    assert "<b>Name</b>" in html
    assert "onerror" not in html


def test_organization_texts_are_never_raw() -> None:
    """The texts written by organizations and events are not printed with the safe filter."""
    names = (
        "footer|privacy_text|event_text|association_text|user_character_text|search_text|approval_text|intro|statute"
        "|payments_text|event.description|teaser|presentation|help_text|label"
    )
    pattern = re.compile(rf"\{{\{{ *[\w.]*({names}) *\| *safe *\}}\}}")
    root = Path(settings.BASE_DIR) / "larpmanager" / "templates"
    raw = [str(path) for path in root.rglob("*.html") if pattern.search(path.read_text(encoding="utf-8"))]
    assert raw == []
