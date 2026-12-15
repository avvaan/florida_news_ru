"""Ловушка для ботов: не похожа на поле автозаполнения и пишет срабатывания в журнал.

Раньше скрытое поле называлось company («Компания»), Chrome подставлял туда название организации,
и заявки настоящих организаторов молча пропадали.
"""
import logging
import re

import pytest

from core import honeypot

pytestmark = pytest.mark.django_db

FORMS = ["/afisha/add/", "/links/add/", "/obyavleniya/add/", "/gde-poest/dobavit/", "/deti/dobavit/",
         "/zhivaya-muzyka/dobavit/", "/chto-posmotret/dobavit/", "/lenta/registraciya/", "/lenta/vhod/"]


@pytest.mark.parametrize("url", FORMS)
def test_trap_is_not_an_autofill_field(client, url):
    resp = client.get(url)
    assert resp.status_code == 200
    html = resp.content.decode()
    assert f'name="{honeypot.FIELD}"' in html
    assert not re.search(r'name="(company|organization|org)"', html)
    assert "Компания</label>" not in html


def test_trap_is_logged(client, caplog):
    with caplog.at_level(logging.WARNING, logger="core.honeypot"):
        from django import forms

        class F(forms.Form):
            leave_blank = honeypot.field()

        form = F({"leave_blank": "Acme LLC"})
        assert form.is_valid() and honeypot.tripped(form)
        empty = F({"leave_blank": "  "})
        assert empty.is_valid() and not honeypot.tripped(empty)
    assert "Acme LLC" in caplog.text and caplog.text.count("Ловушка") == 1
