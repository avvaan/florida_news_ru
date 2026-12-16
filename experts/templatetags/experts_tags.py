from django import template
from django.conf import settings
from django.templatetags.static import static

from experts import text as texts
from news.templatetags.news_extras import _jsonld, absolute, publisher

register = template.Library()


@register.inclusion_tag("experts/_text.html")
def expert_text(value):
    return {"blocks": texts.blocks(value)}


@register.filter
def plain(value) -> str:
    return texts.plain(value)


def person(expert) -> dict:
    data = {"@type": "Person", "@id": f"{absolute(expert.get_absolute_url())}#person", "name": expert.name,
            "jobTitle": expert.headline, "url": absolute(expert.get_absolute_url())}
    if expert.photo_url:
        data["image"] = expert.photo_url
    if expert.company:
        data["worksFor"] = {"@type": "Organization", "name": expert.company}
    if expert.phone:
        data["telephone"] = expert.phone
    if expert.public_email:
        data["email"] = expert.public_email
    if expert.website:
        data["sameAs"] = [expert.website]
    return data


@register.simple_tag
def expert_jsonld(expert) -> str:
    return _jsonld({"@context": "https://schema.org", "@type": "ProfilePage",
                    "url": absolute(expert.get_absolute_url()), "mainEntity": person(expert)})


@register.simple_tag
def expert_article_jsonld(article) -> str:
    return _jsonld({
        "@context": "https://schema.org", "@type": "Article", "headline": article.title,
        "description": texts.plain(article.text)[:200], "inLanguage": "ru",
        "mainEntityOfPage": absolute(article.get_absolute_url()),
        "datePublished": article.published_at.isoformat() if article.published_at else None,
        "dateModified": (article.revised_at or article.published_at).isoformat() if article.published_at else None,
        "image": article.expert.photo_url or f"{settings.SITE_URL}{static('covers/florida.jpg')}",
        "author": person(article.expert), "publisher": publisher(),
    })


@register.simple_tag
def question_jsonld(question, answers) -> str:
    items = [{"@type": "Answer", "text": texts.plain(a.text), "dateCreated": a.created_at.isoformat(),
              "url": absolute(a.get_absolute_url()), "author": person(a.expert)} for a in answers]
    main = {"@type": "Question", "name": question.title, "text": question.public_text,
            "dateCreated": question.created_at.isoformat(), "answerCount": len(items)}
    if items:
        main["acceptedAnswer"] = items[0]
    if items[1:]:
        main["suggestedAnswer"] = items[1:]
    return _jsonld({"@context": "https://schema.org", "@type": "QAPage", "mainEntity": main})
