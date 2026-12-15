from django.core.management.base import BaseCommand

from experts.service import tick


class Command(BaseCommand):
    help = "Эксперты: повторить сорвавшиеся проверки и письма, напомнить о вопросах без ответа, стереть личные данные"

    def handle(self, *args, **options):
        tick(self.stdout.write)
