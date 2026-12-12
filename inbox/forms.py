from __future__ import annotations

from email.utils import getaddresses

from django import forms
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from .models import MailSettings

MAX_UPLOAD = 20 * 1024 * 1024  # почтовые серверы (и Zoho) обычно не принимают письма больше 20–25 МБ


class SettingsForm(forms.ModelForm):
    password = forms.CharField(
        label="пароль", required=False, strip=False,
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
        help_text="Для Zoho — «пароль приложения» (Zoho Accounts → Security → App Passwords). "
        "Оставьте пустым, чтобы не менять сохранённый",
    )
    forget_password = forms.BooleanField(label="удалить сохранённый пароль", required=False)

    class Meta:
        model = MailSettings
        fields = ["enabled", "address", "from_name", "password", "smtp_host", "smtp_port", "smtp_security",
                  "imap_host", "imap_port", "signature", "save_sent_copy"]
        widgets = {"signature": forms.Textarea(attrs={"rows": 3})}

    def save(self, commit=True):
        obj = super().save(commit=False)
        if self.cleaned_data.get("forget_password"):
            obj.password = ""
        elif self.cleaned_data.get("password"):
            obj.password = self.cleaned_data["password"]
        if commit:
            obj.save()
        return obj


class TestSendForm(forms.Form):
    to = forms.EmailField(label="куда отправить тестовое письмо")


def parse_addresses(value: str, required: bool = False) -> list[str]:
    """«Имя <a@b.c>, d@e.f» → список адресов для заголовков; ошибка — с неверным адресом."""
    value = (value or "").replace(";", ",").strip()
    if not value:
        if required:
            raise ValidationError("Укажите хотя бы один адрес.")
        return []
    out = []
    for name, addr in getaddresses([value]):
        if not addr:
            continue
        try:
            validate_email(addr)
        except ValidationError as exc:
            raise ValidationError(f"Неверный адрес: {addr}") from exc
        out.append(f"{name} <{addr}>" if name else addr)
    if required and not out:
        raise ValidationError("Укажите хотя бы один адрес.")
    if len(out) > 50:
        raise ValidationError("Не больше 50 адресов в одном поле.")
    return out


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput())
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single = super().clean
        if isinstance(data, (list, tuple)):
            return [single(d, initial) for d in data if d]
        return [single(data, initial)] if data else []


class ComposeForm(forms.Form):
    to = forms.CharField(label="Кому", widget=forms.TextInput(attrs={"autocomplete": "off"}))
    cc = forms.CharField(label="Копия", required=False)
    bcc = forms.CharField(label="Скрытая копия", required=False)
    subject = forms.CharField(label="Тема", max_length=300, required=False)
    body = forms.CharField(label="Текст", widget=forms.Textarea(attrs={"rows": 18}), required=False, strip=False)
    files = MultipleFileField(label="Вложения", required=False)
    keep_attachments = forms.BooleanField(label="переслать вложения исходного письма", required=False,
                                          initial=True)
    mode = forms.CharField(required=False, widget=forms.HiddenInput)
    uid = forms.IntegerField(required=False, widget=forms.HiddenInput)
    folder = forms.CharField(required=False, widget=forms.HiddenInput)

    def clean_to(self):
        return parse_addresses(self.cleaned_data["to"], required=True)

    def clean_cc(self):
        return parse_addresses(self.cleaned_data["cc"])

    def clean_bcc(self):
        return parse_addresses(self.cleaned_data["bcc"])

    def clean_files(self):
        files = self.cleaned_data.get("files") or []
        if sum(f.size for f in files) > MAX_UPLOAD:
            raise ValidationError("Вложения больше 20 МБ: почтовый сервер такое письмо не примет.")
        return files
