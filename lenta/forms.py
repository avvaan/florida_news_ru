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


class MultipleImageInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleImageField(forms.FileField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleImageInput(attrs={"accept": "image/jpeg,image/png,image/webp"}))
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single = super().clean
        if isinstance(data, (list, tuple)):
            return [single(d, initial) for d in data if d]
        return [single(data, initial)] if data else []


class PostForm(forms.ModelForm):
    images = MultipleImageField(label=_("Фото"), required=False)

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
        self.image_bytes: list[bytes] = []
        self.fields["region"].queryset = Region.objects.all()
        self.fields["region"].empty_label = _("Вся Флорида")
        self.fields["region"].required = False

    def clean_title(self):
        return _no_links(" ".join(self.cleaned_data["title"].split()))

    def clean_images(self):
        from core import images

        from .models import PostImage

        uploads = self.cleaned_data.get("images") or []
        if len(uploads) > PostImage.MAX_PER_POST:
            raise forms.ValidationError(_("Не больше %(n)s фото к одному посту.") % {"n": PostImage.MAX_PER_POST})
        self.image_bytes = []
        for upload in uploads:
            try:
                self.image_bytes.append(images.prepare(upload))
            except images.ImageError as exc:
                raise forms.ValidationError(str(exc)) from exc
        return uploads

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


# --- Вход по логину и паролю -----------------------------------------------------

def clean_login_value(value: str, exclude_user=None) -> str:
    from . import auth

    login = auth.normalize(value)
    if not auth.LOGIN_RE.match(login):
        raise forms.ValidationError(_("Логин — от 3 до 30 латинских букв, цифр, точек, дефисов или "
                                      "подчёркиваний, начинается с буквы или цифры."))
    if login in auth.RESERVED:
        raise forms.ValidationError(_("Этот логин занят. Выберите другой."))
    if auth.login_taken(login, exclude_user=exclude_user):
        raise forms.ValidationError(_("Этот логин занят. Выберите другой."))
    return login


class NewPasswordMixin(forms.Form):
    password1 = forms.CharField(label=_("Пароль"), strip=False, widget=forms.PasswordInput(attrs={
        "autocomplete": "new-password"}))
    password2 = forms.CharField(label=_("Пароль ещё раз"), strip=False, widget=forms.PasswordInput(attrs={
        "autocomplete": "new-password"}))

    def password_user(self):
        """Пользователь для проверки «пароль не похож на логин и имя»."""
        from django.contrib.auth import get_user_model

        return get_user_model()(username=self.cleaned_data.get("login") or "")

    def clean(self):
        from django.contrib.auth.password_validation import validate_password

        data = super().clean()
        p1, p2 = data.get("password1"), data.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", _("Пароли не совпадают."))
        elif p1:
            try:
                validate_password(p1, user=self.password_user())
            except forms.ValidationError as exc:
                self.add_error("password1", exc)
        return data


class PasswordLoginForm(forms.Form):
    login = forms.CharField(label=_("Логин"), max_length=30, widget=forms.TextInput(attrs={
        "autocomplete": "username", "autocapitalize": "none", "spellcheck": "false"}))
    password = forms.CharField(label=_("Пароль"), strip=False, widget=forms.PasswordInput(attrs={
        "autocomplete": "current-password"}))


class RegisterForm(NewPasswordMixin, ProfileForm):
    login = forms.CharField(label=_("Логин"), max_length=30, help_text=_(
        "Латиница, цифры, точка, дефис или подчёркивание. Логин не показываем — на сайте видно только имя."),
        widget=forms.TextInput(attrs={"autocomplete": "username", "autocapitalize": "none", "spellcheck": "false"}))
    agree = forms.BooleanField(label=_("Согласен с правилами ленты"))
    company = forms.CharField(required=False, widget=forms.TextInput(attrs={"autocomplete": "off", "tabindex": "-1"}))

    class Meta(ProfileForm.Meta):
        fields = ["name", "city"]

    field_order = ["login", "password1", "password2", "name", "city", "agree"]

    def clean_login(self):
        return clean_login_value(self.cleaned_data["login"])


class SetLoginForm(NewPasswordMixin):
    """Кабинет: задать или сменить логин и пароль."""

    login = forms.CharField(label=_("Логин"), max_length=30, widget=forms.TextInput(attrs={
        "autocomplete": "username", "autocapitalize": "none", "spellcheck": "false"}))
    current = forms.CharField(label=_("Текущий пароль"), strip=False, required=False,
                              widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))
    field_order = ["login", "current", "password1", "password2"]

    def __init__(self, *args, user=None, need_current=False, **kwargs):
        self.user, self.need_current = user, need_current
        super().__init__(*args, **kwargs)
        if not need_current:
            del self.fields["current"]
        self.fields["password1"].label = _("Новый пароль")
        self.fields["password2"].label = _("Новый пароль ещё раз")

    def password_user(self):
        return self.user

    def clean_login(self):
        return clean_login_value(self.cleaned_data["login"], exclude_user=self.user)

    def clean_current(self):
        value = self.cleaned_data.get("current") or ""
        if self.need_current and not self.user.check_password(value):
            raise forms.ValidationError(_("Текущий пароль неверный."))
        return value


class EmailAddForm(forms.Form):
    email = forms.EmailField(label=_("E-mail для восстановления пароля"), widget=forms.EmailInput(attrs={
        "autocomplete": "email", "inputmode": "email", "placeholder": "name@example.com"}))


class RecoverForm(forms.Form):
    login = forms.CharField(label=_("Логин или e-mail"), max_length=254, widget=forms.TextInput(attrs={
        "autocomplete": "username", "autocapitalize": "none", "spellcheck": "false"}))
    company = forms.CharField(required=False, widget=forms.TextInput(attrs={"autocomplete": "off", "tabindex": "-1"}))
