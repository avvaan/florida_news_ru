"""Калькулятор стоимости визита к врачу: расчёт по правилам CMS (No Surprises Act) и страница."""

from datetime import date
from decimal import Decimal as D

import pytest

from guides import visit_cost as vc


def insured(**kw):
    data = {"setting": vc.IN_NETWORK, "allowed": D("100"), "billed": None, "plan_rule": vc.DEDUCTIBLE_THEN_COPAY,
            "deductible_left": D("0"), "copay": D("20"), "coinsurance": None, "oop_left": None,
            "consent_signed": False, "oon_not_covered": False}
    data.update(kw)
    return vc.calculate_insured(data)


def test_money_format():
    assert vc.money(D("1234.5")) == "$1 234,50"
    assert vc.money(D("100")) == "$100"
    assert vc.money(D("-12.5")) == "−$12,50"


# Примеры CMS из «Health insurance terms you should know»: тариф визита $100.
def test_cms_copay_example_deductible_met():
    r = insured()
    assert r.you_pay == D("20") and r.plan_pays == D("80")


def test_cms_copay_example_deductible_not_met():
    r = insured(deductible_left=D("1000"))
    assert r.you_pay == D("100") and r.plan_pays == D("0")


def test_cms_coinsurance_example():
    r = insured(plan_rule=vc.DEDUCTIBLE_THEN_COINSURANCE, coinsurance=D("20"), copay=None)
    assert r.you_pay == D("20")
    r = insured(plan_rule=vc.DEDUCTIBLE_THEN_COINSURANCE, coinsurance=D("20"), deductible_left=D("1000"))
    assert r.you_pay == D("100")


def test_partial_deductible_then_coinsurance():
    # остаток франшизы $50, потом 20% от оставшихся $150
    r = insured(allowed=D("200"), plan_rule=vc.DEDUCTIBLE_THEN_COINSURANCE, coinsurance=D("20"), deductible_left=D("50"))
    assert r.you_pay == D("80") and r.plan_pays == D("120")


def test_copay_only_ignores_deductible():
    r = insured(plan_rule=vc.COPAY_ONLY, deductible_left=D("3000"), copay=D("30"))
    assert r.you_pay == D("30")


def test_out_of_pocket_limit_caps_share():
    r = insured(allowed=D("2000"), deductible_left=D("5000"), oop_left=D("300"))
    assert r.you_pay == D("300") and r.plan_pays == D("1700")


def test_emergency_protected_no_balance_bill():
    r = insured(setting=vc.EMERGENCY, allowed=D("800"), billed=D("3000"))
    assert r.protected and r.balance_bill == 0 and r.you_pay == D("20") and r.avoided == D("2200")


def test_oon_at_in_network_facility_protected_until_consent():
    r = insured(setting=vc.OON_AT_IN_NETWORK_FACILITY, allowed=D("500"), billed=D("900"))
    assert r.protected and r.you_pay == D("20")
    r = insured(setting=vc.OON_AT_IN_NETWORK_FACILITY, allowed=D("500"), billed=D("900"), consent_signed=True)
    assert not r.protected and r.balance_bill == D("400") and r.you_pay == D("420")


def test_out_of_network_office_balance_bill_outside_oop_limit():
    r = insured(setting=vc.OUT_OF_NETWORK, allowed=D("200"), billed=D("350"), deductible_left=D("1000"), oop_left=D("50"))
    assert r.cost_sharing == D("50") and r.balance_bill == D("150") and r.you_pay == D("200")


def test_out_of_network_not_covered_pays_full_price():
    r = insured(setting=vc.OUT_OF_NETWORK, allowed=D("200"), billed=D("350"), oon_not_covered=True)
    assert r.you_pay == D("350") and r.plan_pays == 0


def test_insured_form_requires_copay_or_coinsurance():
    form = vc.InsuredForm({"setting": vc.IN_NETWORK, "allowed": "100", "plan_rule": vc.DEDUCTIBLE_THEN_COINSURANCE})
    assert not form.is_valid() and "coinsurance" in form.errors


@pytest.mark.parametrize("days,ok,text", [(None, True, "до записи"), (1, False, "менее чем за 3"),
                                         (5, True, "1 рабочего дня"), (12, True, "3 рабочих дней")])
def test_gfe_timing(days, ok, text):
    message, is_ok = vc.gfe_timing(days, emergency=False)
    assert is_ok is ok and text in message


def test_gfe_not_in_emergency():
    message, ok = vc.gfe_timing(10, emergency=True)
    assert not ok and "экстренной" in message


def self_pay(**kw):
    data = {"emergency": False, "days_ahead": None, "bill_date": None}
    data.update(kw)
    return vc.calculate_self_pay(data, today=date(2026, 12, 8))


def test_dispute_threshold_is_per_provider():
    r = self_pay(estimate_1=D("1000"), bill_1=D("1400"), estimate_2=D("500"), bill_2=D("899.99"),
                 bill_date=date(2026, 11, 1))
    first, second = r.rows
    assert first.disputable and first.over == D("400")
    assert not second.disputable and second.over == D("399.99")
    assert r.any_disputable and r.bill_total == D("2299.99") and r.estimate_total == D("1500")
    assert r.deadline == date(2027, 3, 1) and r.days_left == 83


def test_dispute_deadline_passed_warns():
    r = self_pay(estimate_1=D("100"), bill_1=D("900"), bill_date=date(2026, 6, 1))
    assert r.days_left < 0 and any("120 дней" in w for w in r.warnings)


def test_bill_without_estimate_cannot_be_disputed():
    r = self_pay(bill_1=D("5000"))
    assert not r.any_disputable and "Без письменной оценки" in r.rows[0].note


@pytest.mark.django_db
def test_visit_cost_page(client):
    url = "/guides/kalkulyator-vizita-k-vrachu/"
    html = client.get(url).content.decode()
    assert "Сколько будет стоить визит к врачу" in html and "1-800-985-3059" in html and 'id="result"' not in html

    html = client.get(url, {"mode": "insured", "calc": "1", "setting": vc.EMERGENCY, "allowed": "800",
                            "billed": "3000", "plan_rule": vc.DEDUCTIBLE_THEN_COINSURANCE, "deductible_left": "0",
                            "coinsurance": "20"}).content.decode()
    assert 'id="result"' in html and "$160" in html and "No Surprises Act" in html and "noindex" in html

    html = client.get(url, {"mode": "self", "calc": "1", "days_ahead": "5", "estimate_1": "1000",
                            "bill_1": "1500", "bill_date": "2026-11-01"}).content.decode()
    assert "Можно оспорить счёт" in html and "1 рабочего дня" in html

    html = client.get(url, {"mode": "insured", "calc": "1", "setting": vc.IN_NETWORK}).content.decode()
    assert 'id="result"' not in html and "has-error" in html


@pytest.mark.django_db
def test_visit_cost_in_sitemap(client):
    assert "/guides/kalkulyator-vizita-k-vrachu/" in client.get("/sitemap.xml").content.decode()


@pytest.mark.django_db
def test_visit_cost_is_russian_only(client):
    assert client.get("/uk/guides/kalkulyator-vizita-k-vrachu/").status_code == 404
    html = client.get("/guides/kalkulyator-vizita-k-vrachu/").content.decode()
    assert '<link rel="alternate" hreflang="uk"' not in html and '<link rel="alternate" hreflang="ru"' in html
    sitemap = client.get("/sitemap.xml").content.decode()
    assert "/uk/guides/kalkulyator-vizita-k-vrachu/" not in sitemap
    assert "<lastmod>2026-12-08</lastmod>" in sitemap.split("/guides/kalkulyator-vizita-k-vrachu/")[1][:200]


@pytest.mark.django_db
def test_home_banner_only_on_russian_front_page(client):
    assert "vc-banner" in client.get("/").content.decode()
    assert "vc-banner" not in client.get("/uk/").content.decode()
    assert "vc-banner" not in client.get("/region/miami/").content.decode()


@pytest.mark.django_db
def test_banner_in_doctors_directory(client):
    from directory.models import Category
    assert Category.objects.filter(slug="vrachi").exists()
    assert "vc-banner" in client.get("/links/vrachi/").content.decode()
    assert "vc-banner" not in client.get("/uk/links/vrachi/").content.decode()
    assert "vc-banner" not in client.get("/links/stomatologi/").content.decode()
