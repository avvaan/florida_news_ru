from django import forms
from django.utils.translation import gettext_lazy as _

from .models import Reader

CONSENT_LABEL = _("Понимаю, что это общая информация, а не юридическая консультация")


class LoginForm(forms.Form):
    email = forms.EmailField(label=_("Ваш e-mail"), widget=forms.EmailInput(attrs={
        "autocomplete": "email", "inputmode": "email", "placeholder": "name@example.com"}))
    consent = forms.BooleanField(label=CONSENT_LABEL, error_messages={"required": _("Без этого согласия помощник "
                                                                                    "недоступен.")})
    company = forms.CharField(required=False, widget=forms.TextInput(attrs={"autocomplete": "off", "tabindex": "-1"}))


class CodeForm(forms.Form):
    code = forms.CharField(label=_("Код из письма"), max_length=6, min_length=6, widget=forms.TextInput(attrs={
        "autocomplete": "one-time-code", "inputmode": "numeric", "pattern": "[0-9]{6}", "placeholder": "123456"}))


class AskForm(forms.Form):
    """Сообщение в чат. Гость оставляет e-mail (проверяем, что адрес настоящий) и согласие — один раз за сессию."""

    def __init__(self, *args, max_chars: int = 800, need_email: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        self.need_email = need_email
        self.fields["question"] = forms.CharField(
            label=_("Ваш вопрос"), min_length=8, max_length=max_chars,
            widget=forms.Textarea(attrs={"rows": 2, "maxlength": max_chars, "placeholder": _(
                "Напишите вопрос, например: я приехал по parole, какие вообще есть варианты остаться?")}))
        if need_email:
            self.fields["email"] = forms.EmailField(label=_("Ваш e-mail"), widget=forms.EmailInput(attrs={
                "autocomplete": "email", "inputmode": "email", "placeholder": "name@example.com"}))
            self.fields["region"] = forms.ChoiceField(
                label=_("Где вы живёте"), required=False,
                choices=[("", _("Регион — по желанию"))] + list(Reader.Region.choices))
            self.fields["consent"] = forms.BooleanField(label=CONSENT_LABEL, error_messages={
                "required": _("Без этого согласия помощник недоступен.")})
            self.fields["company"] = forms.CharField(required=False, widget=forms.TextInput(
                attrs={"autocomplete": "off", "tabindex": "-1"}))

    def clean_email(self):
        from . import accounts, emailcheck

        email = accounts.normalize(self.cleaned_data["email"])
        if not emailcheck.is_real(email):
            raise forms.ValidationError(_("Такого адреса, похоже, не существует. Проверьте e-mail — нужен "
                                          "настоящий, на который можно ответить."))
        return email


class RegionForm(forms.Form):
    region = forms.ChoiceField(label=_("Ваш регион"), choices=Reader.Region.choices)
