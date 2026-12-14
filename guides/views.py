from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.utils.translation import gettext as _

from core.i18n import is_uk, only_language
from core.models import SiteSettings

from . import visit_cost as vc
from .models import Guide


def guide_list(request):
    sections = Guide.objects.by_section()
    for section in sections:
        if section["slug"] == "other":  # раздел без названия в Guide.Section — подпись из GuideQuerySet.by_section
            section["name"] = _("Другие гайды")
    all_guides = [g for section in sections for g in section["guides"]]
    return render(request, "guides/list.html", {"sections": sections, "all_guides": all_guides})


def guide_detail(request, slug):
    guide = get_object_or_404(Guide.objects.prefetch_related("sources", "topics"), slug=slug)
    if not guide.is_published and not request.user.is_staff:
        raise Http404
    published = Guide.objects.published().exclude(pk=guide.pk)
    others = list(published.filter(section=guide.section).order_by("order", "title")[:8]) if guide.section else []
    if len(others) < 4:
        others += list(published.exclude(pk__in=[g.pk for g in others]).order_by("order", "title")[: 6 - len(others)])
    return render(request, "guides/detail.html", {"guide": guide, "others": others,
                                                  "guide_editor": site_editor(),
                                                  "is_preview": not guide.is_published})


def site_editor():
    """Редактор по умолчанию из настроек — если он включён на сайте."""
    editor = SiteSettings.load().default_author
    return editor if editor and editor.is_active else None


VISIT_COST_SOURCES = [
    ("CMS", "https://www.cms.gov/nosurprises", "No Surprises Act: Ending Surprise Medical Bills"),
    ("CMS", "https://www.cms.gov/initiatives/your-patient-rights/medical-bill-rights/know-your-rights/insurance",
     "Know your medical bill rights when using insurance"),
    ("CMS", "https://www.cms.gov/initiatives/your-patient-rights/medical-bill-rights/know-your-rights/without-insurance",
     "Know your medical bill rights when not using insurance"),
    ("CMS", "https://www.cms.gov/initiatives/your-patient-rights/medical-bill-rights/get-help/guides-resources/what-good-faith-estimate",
     "What is a good faith estimate?"),
    ("CMS", "https://www.cms.gov/initiatives/your-patient-rights/medical-bill-rights/get-help/dispute-bill",
     "Dispute a medical bill"),
    ("CMS", "https://www.cms.gov/initiatives/your-patient-rights/medical-bill-rights/get-help/guides-resources/terms-you-should-know",
     "Health insurance terms you should know"),
]


def visit_cost(request):
    """Калькулятор стоимости визита к врачу: расчёт на сервере по GET, работает без JavaScript.

    Только по-русски: на /uk/ страницы нет, переключатель языка ведёт в список гайдов, hreflang на uk не объявляем.
    """
    if is_uk():
        raise Http404
    only_language(request, "ru", "guides:list")
    mode = "self" if request.GET.get("mode") == "self" else "insured"
    submitted = "calc" in request.GET
    form_class = vc.SelfPayForm if mode == "self" else vc.InsuredForm
    form = form_class(request.GET if submitted else None)
    result = None
    if submitted and form.is_valid():
        result = (vc.calculate_self_pay(form.cleaned_data) if mode == "self"
                  else vc.calculate_insured(form.cleaned_data))
    related = list(Guide.objects.published().filter(slug__in=["bez-strahovki", "kak-najti-vracha",
                                                              "medstrahovka-marketplace-medicaid", "medicare"]))
    return render(request, "guides/visit_cost.html", {
        "mode": mode, "form": form, "submitted": submitted, "result": result,
        "help_desk": vc.HELP_DESK, "sources": VISIT_COST_SOURCES, "related": related,
        "threshold": vc.DISPUTE_THRESHOLD, "dispute_days": vc.DISPUTE_DAYS,
    })


visit_cost.page_language = lambda **kwargs: "ru"  # украиноязычных читателей не перенаправлять на /uk/
