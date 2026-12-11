from django import forms
from django.utils.translation import gettext_lazy as _

from livemusic.models import City, Region

from .models import OCCASIONS, Cuisine, Price, Restaurant, RestaurantReport

OTHER_CITY = "other"
CONTACT_FIELDS = ("website", "instagram", "facebook", "phone")


class RestaurantSubmitForm(forms.ModelForm):
    """«Добавить ресторан»: владелец или гость. Создаёт черновик — публикует только редактор."""

    company = forms.CharField(required=False, widget=forms.TextInput(attrs={"autocomplete": "off", "tabindex": "-1"}))
    city_choice = forms.ChoiceField(label=_("Город"))
    city_other = forms.CharField(label=_("Другой город"), required=False, max_length=80)
    occasions = forms.MultipleChoiceField(
        label=_("Для какого повода подходит"), required=False, widget=forms.CheckboxSelectMultiple,
        choices=[(code, label) for code, _field, label in OCCASIONS],
    )
    agree = forms.BooleanField(
        label=_("Данные верны. Понимаю, что редакция проверит их перед публикацией и может переписать описание"),
    )

    class Meta:
        model = Restaurant
        fields = ["submitter_role", "name", "cuisine", "address", "description", "price", "speaks_ru_uk", "hours_text",
                  "website", "instagram", "facebook", "phone", "submitter_name", "submitter_email"]
        labels = {
            "submitter_role": _("Кто вы"),
            "name": _("Название ресторана или кафе"),
            "cuisine": _("Кухня"),
            "address": _("Адрес"),
            "description": _("Чем хорошо это место"),
            "price": _("Цены"),
            "speaks_ru_uk": _("Говорят по-русски или по-украински"),
            "hours_text": _("Часы работы"),
            "website": _("Сайт"),
            "instagram": _("Instagram"),
            "facebook": _("Facebook"),
            "phone": _("Телефон"),
            "submitter_name": _("Ваше имя"),
            "submitter_email": _("Ваш e-mail"),
        }
        help_texts = {
            "description": _("2–4 предложения своими словами: что за место, что заказать, для какого повода."),
            "hours_text": _("Как на сайте ресторана, например: «ежедневно 11:00–22:00». Не знаете — оставьте пустым."),
            "submitter_email": _("Напишем, если будут вопросы. На сайте не публикуется."),
        }
        widgets = {
            "submitter_role": forms.RadioSelect,
            "description": forms.Textarea(attrs={"rows": 4, "maxlength": 1000}),
            "phone": forms.TextInput(attrs={"autocomplete": "tel", "inputmode": "tel"}),
            "website": forms.URLInput(attrs={"placeholder": "https://"}),
            "instagram": forms.URLInput(attrs={"placeholder": "https://instagram.com/…"}),
            "facebook": forms.URLInput(attrs={"placeholder": "https://facebook.com/…"}),
            "submitter_name": forms.TextInput(attrs={"autocomplete": "name"}),
            "submitter_email": forms.EmailInput(attrs={"autocomplete": "email"}),
        }

    field_order = ["submitter_role", "name", "cuisine", "city_choice", "city_other", "address", "description",
                   "occasions", "price", "speaks_ru_uk", "hours_text", "website", "instagram", "facebook", "phone",
                   "submitter_name", "submitter_email"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["submitter_role"].required = True
        self.fields["submitter_role"].choices = list(Restaurant.Role.choices)
        for name in ("submitter_name", "submitter_email", "description"):
            self.fields[name].required = True
        self.fields["cuisine"].choices = [("", _("не указано")), *Cuisine.choices]
        self.fields["price"].choices = [("", _("не знаю")), *Price.choices]
        cities = list(City.objects.filter(is_active=True))
        groups = [(label, [(c.slug, c.loc("name")) for c in cities if c.region == value]) for value, label in Region.choices]
        self.fields["city_choice"].choices = [("", _("— выберите —")), *[g for g in groups if g[1]],
                                              (OTHER_CITY, _("Другой город"))]

    def clean_description(self):
        text = self.cleaned_data["description"].strip()
        if len(text) < 40:
            raise forms.ValidationError(_("Расскажите о месте чуть подробнее — хотя бы пару предложений."))
        return text

    def clean(self):
        data = super().clean()
        if data.get("city_choice") == OTHER_CITY and not (data.get("city_other") or "").strip():
            self.add_error("city_other", _("Напишите, какой город."))
        if not any(data.get(name) for name in CONTACT_FIELDS):
            raise forms.ValidationError(_("Укажите хотя бы одну ссылку или телефон ресторана: сайт, Instagram, Facebook."))
        return data

    def save(self, commit=True):
        item = super().save(commit=False)
        data = self.cleaned_data
        item.status, item.origin = Restaurant.Status.DRAFT, Restaurant.Origin.FORM
        choice = data.get("city_choice")
        item.city = City.objects.filter(slug=choice).first() if choice and choice != OTHER_CITY else None
        for code, field, _label in OCCASIONS:
            setattr(item, field, code in data.get("occasions", []))
        if choice == OTHER_CITY:
            item.editor_note = f"Город из формы: {data['city_other'].strip()}"
        if commit:
            item.save()
        return item


class ReportForm(forms.ModelForm):
    company = forms.CharField(required=False, widget=forms.TextInput(attrs={"autocomplete": "off", "tabindex": "-1"}))

    class Meta:
        model = RestaurantReport
        fields = ["reason", "comment", "contact"]
        labels = {"reason": _("Что не так"), "comment": _("Что исправить"),
                  "contact": _("Как с вами связаться (необязательно)")}
        widgets = {"reason": forms.RadioSelect, "comment": forms.Textarea(attrs={"rows": 3, "maxlength": 1000})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["reason"].choices = list(RestaurantReport.Reason.choices)
