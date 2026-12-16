"""Форма подписки с той же защитой от ботов, что и у комментариев: поле-ловушка и подписанная метка времени."""

import time

from django import forms
from django.core import signing

from news.models import Region

from .models import Subscriber

SALT = "newsletter.form"
MIN_SECONDS = 2
MAX_SECONDS = 24 * 3600


def make_stamp(now: float | None = None) -> str:
    return signing.Signer(salt=SALT).sign(str(int(now if now is not None else time.time())))


class SubscribeForm(forms.Form):
    email = forms.EmailField(label="E-mail", max_length=254, widget=forms.EmailInput(attrs={
        "autocomplete": "email", "placeholder": "you@example.com", "inputmode": "email",
    }))
    region = forms.ModelChoiceField(
        label="Ваш город", queryset=Region.objects.all(), empty_label="Выберите город",
        error_messages={"required": "Выберите город — от него зависят новости в письме."},
    )
    stamp = forms.CharField(widget=forms.HiddenInput)
    website = forms.CharField(required=False, widget=forms.TextInput(attrs={
        "autocomplete": "off", "tabindex": "-1",
    }))  # ловушка для ботов

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["stamp"].initial = make_stamp()

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()

    def clean_stamp(self):
        try:
            age = time.time() - int(signing.Signer(salt=SALT).unsign(self.cleaned_data["stamp"]))
        except (signing.BadSignature, ValueError) as exc:
            raise forms.ValidationError("Обновите страницу и попробуйте ещё раз.") from exc
        if age > MAX_SECONDS:
            raise forms.ValidationError("Форма устарела — отправьте её ещё раз.")
        if age < MIN_SECONDS:
            raise forms.ValidationError("Слишком быстро. Подождите пару секунд и отправьте ещё раз.")
        return self.cleaned_data["stamp"]

    @property
    def is_bot(self) -> bool:
        return bool(self.cleaned_data.get("website"))


class ManageForm(forms.ModelForm):
    class Meta:
        model = Subscriber
        fields = ["region", "urgent_alerts"]
        labels = {"region": "Ваш город", "urgent_alerts": "Присылать срочные письма (ураган, эвакуация)"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["region"].empty_label = None
        self.fields["region"].required = True
