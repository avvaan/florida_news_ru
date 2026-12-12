from django.shortcuts import get_object_or_404, render
from django.views.decorators.csrf import csrf_exempt

from . import mailer
from .models import OutreachEmail


@csrf_exempt  # кнопка «Отписаться» в почтовом клиенте (RFC 8058) шлёт POST без нашей cookie
def unsubscribe(request, token):
    record = get_object_or_404(OutreachEmail, token=token)
    done = request.method == "POST"
    if done:
        mailer.unsubscribe(record)
    return render(request, "outreach/unsubscribe.html", {"record": record, "done": done})
