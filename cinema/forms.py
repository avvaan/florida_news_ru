from django import forms
from django.utils.translation import gettext_lazy as _

from livemusic.forms import OTHER_CITY
from livemusic.models import City, Region

from .models import Cinema, Origin, Report, Status


class CinemaSubmitForm(forms.ModelForm):
    """«Добавить кинотеатр»: сотрудник или зритель. Создаёт черновик — публикует редактор."""

    company = forms.CharField(required=False, widget=forms.TextInput(attrs={"autocomplete": "off", "tabindex": "-1"}))
    city_choice = forms.ChoiceField(label=_("Город"))
    city_other = forms.CharField(label=_("Другой город"), required=False, max_length=80)
    agree = forms.BooleanField(
        label=_("Данные верны. Понимаю, что редакция проверит их перед публикацией и может сократить описание"),
    )

    class Meta:
        model = Cinema
        fields = ["submitter_role", "name", "chain", "address", "website", "showtimes_url", "shows_ru_uk",
                  "description", "phone", "submitter_name", "submitter_email"]
        labels = {
            "submitter_role": _("Кто вы"),
            "name": _("Название кинотеатра"),
            "chain": _("Сеть"),
            "address": _("Адрес"),
            "website": _("Сайт кинотеатра"),
            "showtimes_url": _("Страница с сеансами (ссылка)"),
            "shows_ru_uk": _("Бывают фильмы на русском или украинском"),
            "description": _("Пара слов о кинотеатре"),
            "phone": _("Телефон"),
            "submitter_name": _("Ваше имя"),
            "submitter_email": _("Ваш e-mail"),
        }
        help_texts = {
            "chain": _("AMC, Regal, Cinemark… Независимый кинотеатр — оставьте пустым."),
            "showtimes_url": _("Страница, где опубликован репертуар: по ней бот будет каждый день сверять фильмы."),
            "description": _("Например: залы IMAX и Dolby, кресла-реклайнеры, ретроспективы, фестивали."),
            "submitter_email": _("Напишем, если будут вопросы. На сайте не публикуется."),
        }
        widgets = {
            "submitter_role": forms.RadioSelect,
            "description": forms.Textarea(attrs={"rows": 3, "maxlength": 800}),
            "phone": forms.TextInput(attrs={"autocomplete": "tel", "inputmode": "tel"}),
            "website": forms.URLInput(attrs={"placeholder": "https://"}),
            "showtimes_url": forms.URLInput(attrs={"placeholder": "https://"}),
            "submitter_name": forms.TextInput(attrs={"autocomplete": "name"}),
            "submitter_email": forms.EmailInput(attrs={"autocomplete": "email"}),
        }

    field_order = ["submitter_role", "name", "chain", "city_choice", "city_other", "address", "website",
                   "showtimes_url", "shows_ru_uk", "description", "phone", "submitter_name", "submitter_email"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["submitter_role"].required = True
        self.fields["submitter_role"].choices = list(Cinema.Role.choices)
        self.fields["website"].required = True
        self.fields["submitter_name"].required = True
        self.fields["submitter_email"].required = True
        cities = list(City.objects.filter(is_active=True))
        groups = [(label, [(c.slug, c.loc("name")) for c in cities if c.region == value])
                  for value, label in Region.choices]
        self.fields["city_choice"].choices = [("", _("— выберите —")), *[g for g in groups if g[1]],
                                              (OTHER_CITY, _("Другой город"))]

    def clean(self):
        data = super().clean()
        if data.get("city_choice") == OTHER_CITY and not (data.get("city_other") or "").strip():
            self.add_error("city_other", _("Напишите, какой город."))
        return data

    def save(self, commit=True):
        cinema = super().save(commit=False)
        data = self.cleaned_data
        cinema.status, cinema.origin = Status.DRAFT, Origin.FORM
        choice = data.get("city_choice")
        cinema.city = City.objects.filter(slug=choice).first() if choice and choice != OTHER_CITY else None
        if choice == OTHER_CITY:
            cinema.editor_note = f"Город из формы: {data['city_other'].strip()}"
        if commit:
            cinema.save()
        return cinema


class ReportForm(forms.ModelForm):
    company = forms.CharField(required=False, widget=forms.TextInput(attrs={"autocomplete": "off", "tabindex": "-1"}))

    class Meta:
        model = Report
        fields = ["reason", "comment", "contact"]
        labels = {"reason": _("Что не так"), "comment": _("Что исправить"),
                  "contact": _("Как с вами связаться (необязательно)")}
        widgets = {"reason": forms.RadioSelect, "comment": forms.Textarea(attrs={"rows": 3, "maxlength": 1000})}

    def __init__(self, *args, reasons=None, **kwargs):
        super().__init__(*args, **kwargs)
        choices = list(Report.Reason.choices)
        self.fields["reason"].choices = [c for c in choices if c[0] in reasons] if reasons else choices
