"""Ищем e-mail бизнеса на его собственном сайте: главная и страница контактов.

Берём только адреса с того же домена, что и сайт, или личную почту (gmail и т.п.), найденную на сайте.
Страницы на чужих платформах (соцсети, сети клиник, каталоги) не разбираем: там чужие адреса.
"""

import html
import logging
import re
from urllib.parse import urljoin, urlsplit

import requests
from django.conf import settings
from django.utils import timezone

from sources.fetch import RobotsCache

log = logging.getLogger(__name__)

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24}")
MAILTO_RE = re.compile(r"mailto:([^\"'?>\s]+)", re.I)
LINK_RE = re.compile(r"<a\s[^>]*href=[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
CONTACT_WORDS = ("contact", "kontakt", "контакт", "about", "o-nas", "о нас", "связ")

FREE_MAIL = {
    "gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "icloud.com", "aol.com", "live.com", "me.com",
    "mail.ru", "yandex.ru", "ya.ru", "ukr.net", "proton.me", "protonmail.com", "msn.com", "comcast.net",
}
# Сайты, где у бизнеса только страница, а почта на ней — платформы, а не бизнеса.
PLATFORMS = {
    "facebook.com", "instagram.com", "yelp.com", "google.com", "goo.gl", "linkedin.com", "t.me", "vk.com",
    "tiktok.com", "youtube.com", "nextdoor.com", "healthgrades.com", "zocdoc.com", "adventhealth.com",
    "orlandohealth.com", "baptisthealth.net", "jacksonhealth.org", "mountsinai.org", "clevelandclinic.org",
    "zillow.com", "realtor.com", "avvo.com", "justia.com", "thumbtack.com", "angi.com", "linktr.ee",
}
JUNK_PARTS = ("example.", "sentry", "wixpress", "domain.com", "email.com", "yourdomain", "godaddy", "@2x", ".png",
              ".jpg", ".jpeg", ".gif", ".webp", ".svg", "noreply", "no-reply", "privacy@", "abuse@")
MAX_PAGES = 3
MAX_BYTES = 600_000


def site_domain(url: str) -> str:
    return urlsplit(url).netloc.lower().split(":")[0].removeprefix("www.")


def same_site(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain) or domain.endswith("." + host)


def scannable(url: str) -> bool:
    """Свой сайт бизнеса: не платформа и не глубокая страница на чужом большом сайте."""
    if not url.startswith(("http://", "https://")):
        return False
    domain = site_domain(url)
    if any(same_site(domain, p) for p in PLATFORMS):
        return False
    segments = [s for s in urlsplit(url).path.split("/") if s]
    return len(segments) <= 1


def extract_emails(page: str, domain: str) -> list[str]:
    """Адреса со страницы: сначала из mailto, потом из текста; только свой домен или личная почта."""
    text = html.unescape(page)
    found = [m.split("?")[0] for m in MAILTO_RE.findall(text)] + EMAIL_RE.findall(text)
    result = []
    for raw in found:
        email = raw.strip().strip(".").lower()
        if not EMAIL_RE.fullmatch(email) or any(j in email for j in JUNK_PARTS):
            continue
        host = email.rsplit("@", 1)[1]
        if (same_site(host, domain) or host in FREE_MAIL) and email not in result:
            result.append(email)
    # Свой домен лучше личной почты.
    return sorted(result, key=lambda e: 0 if same_site(e.rsplit("@", 1)[1], domain) else 1)


def contact_links(page: str, base_url: str, domain: str) -> list[str]:
    links = []
    for href, label in LINK_RE.findall(page):
        target = urljoin(base_url, html.unescape(href.strip()))
        haystack = (href + " " + re.sub(r"<[^>]+>", " ", label)).lower()
        if (target.startswith("http") and same_site(site_domain(target), domain)
                and any(w in haystack for w in CONTACT_WORDS) and target not in links):
            links.append(target)
    return links


def _get(session: requests.Session, robots: RobotsCache, url: str) -> str:
    if not robots.allowed(url):
        return ""
    try:
        resp = session.get(url, timeout=settings.FETCH_TIMEOUT)
        if resp.status_code >= 400 or "html" not in resp.headers.get("Content-Type", "text/html"):
            return ""
        return resp.content[:MAX_BYTES].decode("utf-8", "ignore")
    except (requests.RequestException, OSError, ValueError) as exc:
        log.info("outreach: %s не открылся: %s", url, exc)
        return ""


def make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": settings.FETCH_USER_AGENT, "Accept": "text/html,*/*;q=0.5"})
    return session


def find_email(url: str, session: requests.Session | None = None, robots: RobotsCache | None = None) -> str:
    if not scannable(url):
        return ""
    session = session or make_session()
    robots = robots or RobotsCache(session)
    domain = site_domain(url)
    queue, seen = [url], set()
    while queue and len(seen) < MAX_PAGES:
        page_url = queue.pop(0)
        if page_url in seen:
            continue
        seen.add(page_url)
        page = _get(session, robots, page_url)
        if emails := extract_emails(page, domain):
            return emails[0]
        if page_url == url:
            queue.extend(contact_links(page, url, domain))
    return ""


def fill_emails(listings, session: requests.Session | None = None) -> int:
    """Ищет почту у переданных записей и сохраняет; возвращает, сколько нашли."""
    session = session or make_session()
    robots = RobotsCache(session)
    found = 0
    for listing in listings:
        email = find_email(listing.url, session, robots) if listing.url else ""
        listing.email_checked_at = timezone.now()
        fields = ["email_checked_at"]
        if email:
            listing.email = email
            fields.append("email")
            found += 1
        listing.save(update_fields=fields)
    return found
