from django import forms
from django.utils.translation import gettext_lazy as _

from comments.forms import LINK_RE
from news.models import Region

from .models import Post, PostComment, Profile


def _no_links(text: str) -> str:
    if LINK_RE.search(text):
        raise forms.ValidationError(_("Ссылки в ленте не публикуем — уберите их, пожалуйста."))
    return text


class LoginForm(forms.Form):
    email = forms.EmailField(label=_("Ваш e-mail"), widget=forms.EmailInput(attrs={
        "autocomplete": "email", "inputmode": "email", "placeholder": "name@example.com"}))
    company = forms.CharField(required=False, widget=forms.TextInput(attrs={"autocomplete": "off", "tabindex": "-1"}))


class CodeForm(forms.Form):
    code = forms.CharField(label=_("Код из письма"), max_length=6, min_length=6, widget=forms.TextInput(attrs={
        "autocomplete": "one-time-code", "inputmode": "numeric", "pattern": "[0-9]{6}", "placeholder": "123456"}))


class ProfileForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = ["name", "city", "blog_title", "about"]
        labels = {"name": _("Имя на сайте"), "city": _("Город"), "blog_title": _("Название блога"),
                  "about": _("О себе и о чём ваш блог")}
        help_texts = {"name": _("Так вас будут видеть другие. Можно имя или имя и первую букву фамилии."),
                      "blog_title": _("Необязательно. Например: «Жизнь в Тампе с тремя детьми»")}
        widgets = {"about": forms.Textarea(attrs={"rows": 3, "maxlength": 300}),
                   "name": forms.TextInput(attrs={"maxlength": 60, "autocomplete": "nickname"})}

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if len(name) < 2:
            raise forms.ValidationError(_("Укажите имя."))
        return _no_links(name)

    def clean_about(self):
        return _no_links(self.cleaned_data["about"].strip())

    def clean_blog_title(self):
        return _no_links(" ".join(self.cleaned_data["blog_title"].split()))


class SetupForm(ProfileForm):
    agree = forms.BooleanField(label=_("Согласен с правилами ленты"))


class PostForm(forms.ModelForm):
    class Meta:
        model = Post
        fields = ["title", "text", "region"]
        labels = {"title": _("Заголовок (необязательно)"), "text": _("Что у вас нового?"), "region": _("Где")}
        widgets = {
            "title": forms.TextInput(attrs={"maxlength": 120, "placeholder": _("Для записи в блоге")}),
            "text": forms.Textarea(attrs={"rows": 4, "maxlength": 5000,
                                          "placeholder": _("Расскажите, спросите совета, поделитесь находкой…")}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["region"].queryset = Region.objects.all()
        self.fields["region"].empty_label = _("Вся Флорида")
        self.fields["region"].required = False

    def clean_title(self):
        return _no_links(" ".join(self.cleaned_data["title"].split()))

    def clean_text(self):
        text = self.cleaned_data["text"].strip()
        if len(text) < 10:
            raise forms.ValidationError(_("Слишком коротко — напишите хотя бы пару слов."))
        return _no_links(text)


class CommentForm(forms.ModelForm):
    parent = forms.IntegerField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = PostComment
        fields = ["text"]
        labels = {"text": _("Комментарий")}
        widgets = {"text": forms.Textarea(attrs={"rows": 3, "maxlength": 2000})}

    def clean_text(self):
        text = self.cleaned_data["text"].strip()
        if len(text) < 2:
            raise forms.ValidationError(_("Комментарий пустой."))
        return _no_links(text)
