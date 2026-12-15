from html import unescape

from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.utils.html import strip_tags

from .markup import Block
from .models import Guide


def blocks_with_partner_links(guide: Guide) -> list[Block]:
    """Блоки гайда плюс ссылки на памятки партнёров в конце разделов, указанных у памяток в also_in."""
    blocks = list(guide.blocks)
    for memo in Guide.objects.published().filter(also_in__startswith=guide.slug).order_by("published_at"):
        slug, heading = memo.also_in_target
        if slug != guide.slug:
            continue
        start = next(
            (i for i, b in enumerate(blocks) if b.kind == "h2" and unescape(strip_tags(b.text)) == heading), None,
        )
        if start is None:
            continue
        end = next((i for i in range(start + 1, len(blocks)) if blocks[i].kind == "h2"), len(blocks))
        blocks.insert(end, Block("partner", text=memo.title, items=[memo]))
    return blocks


def guide_list(request):
    sections = Guide.objects.by_section()
    all_guides = [g for section in sections for g in section["guides"]]
    return render(request, "guides/list.html", {"sections": sections, "all_guides": all_guides})


def guide_detail(request, slug):
    guide = get_object_or_404(Guide.objects.prefetch_related("sources", "topics"), slug=slug)
    if not guide.is_published and not request.user.is_staff:
        raise Http404
    published = Guide.objects.published().exclude(pk=guide.pk)
    others = list(published.filter(section=guide.section).order_by("order", "title")[:8]) if guide.section else []
    if len(others) < 4:
        others += list(published.exclude(pk__in=[g.pk for g in others]).order_by("order", "title")[: 6 - len(others)])
    return render(request, "guides/detail.html", {"guide": guide, "others": others,
                                                  "blocks": blocks_with_partner_links(guide),
                                                  "is_preview": not guide.is_published})
