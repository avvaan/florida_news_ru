from django import forms
from django.utils.translation import gettext_lazy as _

from .models import DAYS, City, Genre, Kind, Region, Venue, VenueReport

OTHER_CITY = "other"
CONTACT_FIELDS = ("website", "instagram", "facebook", "phone")


class VenueSubmitForm(forms.ModelForm):
    """«Добавить заведение»: владелец или посетитель. Создаёт черновик — публикует только редактор."""

    company = forms.CharField(required=False, widget=forms.TextInput(attrs={"autocomplete": "off", "tabindex": "-1"}))
    city_choice = forms.ChoiceField(label=_("Город"))
    city_other = forms.CharField(label=_("Другой город"), required=False, max_length=80)
    days = forms.MultipleChoiceField(
        label=_("В какие дни играет музыка"), required=False, widget=forms.CheckboxSelectMultiple,
        choices=[(code, label) for code, _field, _short, label in DAYS],
    )
    agree = forms.BooleanField(
        label=_("Данные верны. Понимаю, что редакция проверит их перед публикацией и может сократить описание"),
    )

    class Meta:
        model = Venue
        fields = ["submitter_role", "name", "kind", "address", "starts_at", "schedule_text", "genre", "ru_uk_music",
                  "cover_text", "description", "website", "instagram", "facebook", "phone", "source_url",
                  "submitter_name", "submitter_email"]
        labels = {
            "submitter_role": _("Кто вы"),
            "name": _("Название заведения"),
            "kind": _("Тип заведения"),
            "address": _("Адрес"),
            "starts_at": _("Во сколько обычно начинается музыка"),
            "schedule_text": _("Расписание музыки"),
            "genre": _("Жанр"),
            "ru_uk_music": _("Бывают песни на русском или украинском"),
            "cover_text": _("Плата за вход"),
            "description": _("Пара слов о месте"),
            "website": _("Сайт"),
            "instagram": _("Instagram"),
            "facebook": _("Facebook"),
            "phone": _("Телефон"),
            "source_url": _("Где опубликовано расписание (ссылка)"),
            "submitter_name": _("Ваше имя"),
            "submitter_email": _("Ваш e-mail"),
        }
        help_texts = {
            "starts_at": _("Если в разные дни по-разному — оставьте пустым и напишите в расписании."),
            "schedule_text": _("Как есть, например: «пт и сб с 19:00 джазовое трио, по воскресеньям бранч с гитаристом»."),
            "genre": _("Не знаете — оставьте «не указано»."),
            "cover_text": _("Например: «бесплатно», «$10», «минимальный заказ $25». Не знаете — оставьте пустым."),
            "source_url": _("Страница на сайте заведения или пост в соцсети, где можно перепроверить расписание."),
            "submitter_email": _("Напишем, если будут вопросы. На сайте не публикуется."),
        }
        widgets = {
            "submitter_role": forms.RadioSelect,
            "starts_at": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "schedule_text": forms.Textarea(attrs={"rows": 3, "maxlength": 600}),
            "description": forms.Textarea(attrs={"rows": 3, "maxlength": 800}),
            "phone": forms.TextInput(attrs={"autocomplete": "tel", "inputmode": "tel"}),
            "website": forms.URLInput(attrs={"placeholder": "https://"}),
            "instagram": forms.URLInput(attrs={"placeholder": "https://instagram.com/…"}),
            "facebook": forms.URLInput(attrs={"placeholder": "https://facebook.com/…"}),
            "source_url": forms.URLInput(attrs={"placeholder": "https://"}),
            "submitter_name": forms.TextInput(attrs={"autocomplete": "name"}),
            "submitter_email": forms.EmailInput(attrs={"autocomplete": "email"}),
        }

    field_order = ["submitter_role", "name", "kind", "city_choice", "city_other", "address", "days", "starts_at",
                   "schedule_text", "genre", "ru_uk_music", "cover_text", "description", "website", "instagram",
                   "facebook", "phone", "source_url", "submitter_name", "submitter_email"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["submitter_role"].required = True
        self.fields["submitter_role"].choices = list(Venue.Role.choices)
        self.fields["submitter_name"].required = True
        self.fields["submitter_email"].required = True
        self.fields["schedule_text"].required = True
        self.fields["kind"].choices = [("", _("— выберите —")), *Kind.choices]
        self.fields["genre"].choices = [("", _("не указано")), *Genre.choices]
        cities = list(City.objects.filter(is_active=True))
        groups = [(label, [(c.slug, c.loc("name")) for c in cities if c.region == value])
                  for value, label in Region.choices]
        self.fields["city_choice"].choices = [("", _("— выберите —")), *[g for g in groups if g[1]],
                                              (OTHER_CITY, _("Другой город"))]

    def clean_schedule_text(self):
        text = self.cleaned_data["schedule_text"].strip()
        if len(text) < 8:
            raise forms.ValidationError(_("Напишите, когда играет музыка, — хотя бы дни и время."))
        return text

    def clean(self):
        data = super().clean()
        if data.get("city_choice") == OTHER_CITY and not (data.get("city_other") or "").strip():
            self.add_error("city_other", _("Напишите, какой город."))
        if not any(data.get(name) for name in CONTACT_FIELDS):
            raise forms.ValidationError(_("Укажите хотя бы одну ссылку или телефон заведения: сайт, Instagram, Facebook."))
        return data

    def save(self, commit=True):
        venue = super().save(commit=False)
        data = self.cleaned_data
        venue.status, venue.origin = Venue.Status.DRAFT, Venue.Origin.FORM
        choice = data.get("city_choice")
        venue.city = City.objects.filter(slug=choice).first() if choice and choice != OTHER_CITY else None
        for code, field, _short, _label in DAYS:
            setattr(venue, field, code in data.get("days", []))
        if choice == OTHER_CITY:
            venue.editor_note = f"Город из формы: {data['city_other'].strip()}"
        if commit:
            venue.save()
        return venue


class ReportForm(forms.ModelForm):
    company = forms.CharField(required=False, widget=forms.TextInput(attrs={"autocomplete": "off", "tabindex": "-1"}))

    class Meta:
        model = VenueReport
        fields = ["reason", "comment", "contact"]
        labels = {"reason": _("Что не так"), "comment": _("Что исправить"),
                  "contact": _("Как с вами связаться (необязательно)")}
        widgets = {"reason": forms.RadioSelect, "comment": forms.Textarea(attrs={"rows": 3, "maxlength": 1000})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["reason"].choices = list(VenueReport.Reason.choices)
