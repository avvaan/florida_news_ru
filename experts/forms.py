from django import forms
from django.utils.translation import gettext_lazy as _

from core import honeypot

from . import text as texts
from .models import Answer, Article, Expert, Question, Topic


class AskForm(forms.ModelForm):
    """Вопрос посетителя. expert — страница, с которой пришли: тогда темы только его.
    only — тема с кнопки на главной («Вопрос священнику»): выбирать уже нечего, поле скрыто."""

    consent = forms.BooleanField(label=_(
        "Понимаю: вопрос и ответ появятся на сайте без моего имени, а ответ — общая информация, не консультация"))
    leave_blank = honeypot.field()

    class Meta:
        model = Question
        fields = ["topic", "text", "city", "email"]
        labels = {"topic": _("Тема"), "text": _("Ваш вопрос"), "city": _("Город"), "email": _("Ваш e-mail")}
        help_texts = {
            "text": _("Не пишите имена, телефоны, номера дел и документов. Что останется, мы уберём перед публикацией."),
            "city": _("Необязательно. Иногда от города зависит ответ."),
            "email": _("Пришлём код подтверждения и ссылку на ответ. Адрес не публикуем и специалисту не показываем."),
        }
        widgets = {
            "text": forms.Textarea(attrs={"rows": 8, "maxlength": 2000, "placeholder": _(
                "Что случилось, когда, что вы уже сделали и что хотите узнать")}),
            "email": forms.EmailInput(attrs={"autocomplete": "email", "inputmode": "email",
                                             "placeholder": "name@example.com"}),
            "city": forms.TextInput(attrs={"maxlength": 80, "autocomplete": "address-level2"}),
        }

    def __init__(self, *args, expert=None, only=None, known_email="", **kwargs):
        super().__init__(*args, **kwargs)
        topics = Topic.objects.filter(experts__in=Expert.objects.answering()).distinct()
        if expert is not None:
            topics = topics.filter(experts=expert)
        if only is not None:
            topics = topics.filter(pk=only.pk)
        field = self.fields["topic"]
        field.queryset = topics
        field.empty_label = _("Выберите тему")
        field.label_from_instance = lambda t: t.tr.name
        if (expert is not None or only is not None) and len(topics) == 1:
            field.initial, field.widget = topics[0].pk, forms.HiddenInput()
        self.fields["text"].required = True  # в модели пусто: текст стирается через 30 дней после ответа
        if known_email:
            del self.fields["email"]
        else:
            self.fields["email"].required = True

    def clean_text(self):
        value = self.cleaned_data["text"].strip()
        if len(value) < 20:
            raise forms.ValidationError(_("Опишите ситуацию чуть подробнее, чтобы специалист смог ответить."))
        return value

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()


class AnswerForm(forms.ModelForm):
    class Meta:
        model = Answer
        fields = ["text"]
        labels = {"text": _("Ваш ответ")}
        help_texts = {"text": _("Контакты добавлять не нужно: рядом с ответом стоит ссылка на вашу страницу. "
                                "Адреса официальных сайтов станут ссылками сами.")}
        widgets = {"text": forms.Textarea(attrs={"rows": 12, "maxlength": 8000})}

    def clean_text(self):
        value = self.cleaned_data["text"].strip()
        if len(texts.plain(value)) < 100:
            raise forms.ValidationError(_("Ответ слишком короткий. Напишите хотя бы пару предложений по существу."))
        return value


class ArticleForm(forms.Form):
    title = forms.CharField(label=_("Заголовок"), max_length=140)
    text = forms.CharField(label=_("Текст"), max_length=30000, required=False,
                           widget=forms.Textarea(attrs={"rows": 22, "maxlength": 30000}))

    def __init__(self, *args, final=False, **kwargs):
        self.final = final  # отправка на публикацию; черновик можно сохранить любым
        super().__init__(*args, **kwargs)

    def clean_title(self):
        return " ".join(self.cleaned_data["title"].split())

    def clean_text(self):
        value = self.cleaned_data["text"].strip()
        if self.final and len(texts.plain(value)) < Article.MIN_CHARS:
            raise forms.ValidationError(
                _("Для статьи нужно хотя бы %(n)s знаков. Сохраните черновик и допишите позже.")
                % {"n": Article.MIN_CHARS})
        return value


class SignupForm(forms.ModelForm):
    """Анкета нового специалиста по ссылке редакции. Остальное он заполнит в профиле."""

    show_email = forms.BooleanField(label=_("Показать этот e-mail на моей странице, чтобы читатели могли написать"),
                                    required=False)
    consent = forms.BooleanField(label=_(
        "Сведения верны. Согласен(на) с правилами выше и с тем, что мои ответы публикуются под моим именем"))

    class Meta:
        model = Expert
        fields = ["name", "headline", "topics", "license_text", "license_url", "email"]
        labels = {"name": _("Имя и фамилия"), "headline": _("Кто вы"), "topics": _("Темы"),
                  "license_text": _("Лицензия"), "license_url": _("Где проверить лицензию"), "email": _("Ваш e-mail")}
        help_texts = {
            "name": _("Так вас увидят читатели."),
            "headline": _("Одна строка под именем. Например: «Страховой агент, Тампа»"),
            "topics": _("По этим темам вы будете получать вопросы читателей."),
            "license_text": _("Если она нужна в вашей профессии. Например: «Florida Bar № 123456»"),
            "license_url": _("Необязательно. Ссылка на запись в официальном реестре."),
            "email": _("Сюда придёт код, а потом вопросы читателей."),
        }
        widgets = {
            "name": forms.TextInput(attrs={"autocomplete": "name"}),
            "topics": forms.CheckboxSelectMultiple,
            "license_url": forms.URLInput(attrs={"placeholder": "https://"}),
            "email": forms.EmailInput(attrs={"autocomplete": "email", "inputmode": "email",
                                             "placeholder": "name@example.com"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["topics"].label_from_instance = lambda t: t.tr.name

    def clean_name(self):
        return " ".join(self.cleaned_data["name"].split())

    def clean_headline(self):
        return " ".join(self.cleaned_data["headline"].split())

    def clean_email(self):
        from immigration.accounts import is_staff_email

        value = self.cleaned_data["email"].strip().lower()
        if is_staff_email(value):
            raise forms.ValidationError(_("С этим адресом создать кабинет не получится. Укажите другой e-mail."))
        return value

    def validate_unique(self):
        """Занятый e-mail объясняем сами, см. clean()."""

    def clean(self):
        data = super().clean()
        if data.get("email") and Expert.objects.filter(email=data["email"]).exists():
            self.add_error("email", _("Для этого адреса кабинет уже есть. Войдите по коду из письма "
                                      "или напишите редакции."))
        return data

    def for_session(self) -> dict:
        data = {name: self.cleaned_data[name] for name in self.Meta.fields if name != "topics"}
        data["public_email"] = data["email"] if self.cleaned_data["show_email"] else ""
        return {**data, "show_email": self.cleaned_data["show_email"], "topics": [t.pk for t in self.cleaned_data["topics"]]}


class ProfileForm(forms.ModelForm):
    """Что специалист правит сам. Имя, «кто это», лицензию и темы меняет редакция: за них отвечает сайт."""

    photo = forms.FileField(label=_("Новое фото"), required=False, help_text=_("JPG, PNG или WebP до 8 МБ"),
                            widget=forms.FileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}))

    class Meta:
        model = Expert
        fields = ["about", "company", "city", "languages", "phone", "public_email", "website", "accepts_questions"]
        labels = {"about": _("О себе"), "company": _("Компания"), "city": _("Город и где работаете"),
                  "languages": _("Языки"), "phone": _("Телефон"), "public_email": _("E-mail для читателей"),
                  "website": _("Сайт"),
                  "accepts_questions": _("Принимаю вопросы читателей")}
        help_texts = {"about": _("Опыт, с чем помогаете, кому. Абзацы — через пустую строку."),
                      "city": _("Например: «Тампа, работаю по всей Флориде»"),
                      "phone": _("Телефон, e-mail и сайт видны всем на вашей странице."),
                      "public_email": _("Можно тот же, на который приходят вопросы, или рабочий."),
                      "accepts_questions": "", "languages": "", "company": "", "website": ""}
        widgets = {"about": forms.Textarea(attrs={"rows": 8, "maxlength": 3000}),
                   "phone": forms.TextInput(attrs={"inputmode": "tel", "autocomplete": "tel"}),
                   "public_email": forms.EmailInput(attrs={"inputmode": "email", "placeholder": "name@example.com"}),
                   "website": forms.URLInput(attrs={"placeholder": "https://"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.photo_bytes: bytes | None = None

    def clean_photo(self):
        from core import images

        upload = self.cleaned_data.get("photo")
        if not upload:
            return None
        if not images.storage_available():
            raise forms.ValidationError(_("Загрузка фото сейчас не работает. Пришлите фото редакции."))
        try:
            self.photo_bytes = images.prepare(upload)
        except images.ImageError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return upload
