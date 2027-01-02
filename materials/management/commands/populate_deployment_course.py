import json
import re
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from rest_framework.exceptions import ValidationError

from materials.interactive import validate_blocks
from materials.models import Course, Lesson

DATA = Path(__file__).resolve().parents[2] / 'data' / 'deployment_course.json'


def normalized(name):
    return re.sub(r'^\s*\d+[.)]\s*', '', name).strip().rstrip('.')


class Command(BaseCommand):
    help = 'Добавляет интерактивные материалы курса 1 без изменения исходных уроков и прогресса.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Проверить соответствие без записи в БД.')

    @transaction.atomic
    def handle(self, *args, **options):
        data = json.loads(DATA.read_text(encoding='utf-8'))
        course = Course.objects.select_for_update().filter(pk=data['course_id']).first()
        if course is None or course.name.strip() != data['course_name']:
            raise CommandError('Курс отсутствует или название не совпадает. Запись отменена.')
        lessons = list(Lesson.objects.select_for_update().filter(course=course).order_by('position', 'id'))
        rows = data['lessons']
        if [lesson.pk for lesson in lessons] != [row['lesson_id'] for row in rows] or any(normalized(lesson.name) != normalized(row['name']) for lesson, row in zip(lessons, rows)):
            raise CommandError('ID, порядок или названия уроков не совпадают. Запись отменена.')
        plans = []
        for lesson, row in zip(lessons, rows):
            try:
                blocks = validate_blocks(row['blocks'])
            except ValidationError as error:
                raise CommandError(f'Некорректное содержание урока {lesson.pk}: {error}') from error
            if lesson.interactive_blocks and lesson.interactive_blocks != blocks:
                raise CommandError(f'Урок {lesson.pk} уже содержит изменённые блоки. Запись отменена, используйте редактор.')
            plans.append((lesson, blocks))
        count = 0
        for lesson, blocks in plans:
            changed = lesson.interactive_blocks != blocks
            self.stdout.write(f'{lesson.pk}: {lesson.name} — {len(blocks)} блоков, ' + ('будет добавлено' if changed else 'без изменений'))
            if changed:
                count += 1
                if not options['dry_run']:
                    lesson.interactive_blocks = blocks
                    lesson.save(update_fields=['interactive_blocks'])
        self.stdout.write(self.style.SUCCESS(f"{'Проверка без записи' if options['dry_run'] else 'Готово'}: уроков к изменению — {count}."))
