from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .access import is_moderator
from .interactive import lesson_details, public_block, revision, validate_blocks, validate_details
from .models import Course, Lesson, StudentAnswer
from users.models import CoursePurchase
from .views import readable_lessons


def can_edit(request, lesson):
    return request.user.is_superuser or is_moderator(request) or request.user.id in (lesson.owner_id, lesson.course.owner_id)


class LessonBlocksView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, lesson_id):
        lesson = get_object_or_404(readable_lessons(request).select_related('course'), pk=lesson_id)
        current = {str(a.block_id): a for a in StudentAnswer.objects.filter(user=request.user, lesson=lesson)}
        blocks = []
        for block in lesson.interactive_blocks:
            data = public_block(block)
            answer = current.get(block['id'])
            if block['type'] == 'quiz' and answer and answer.revision == revision(block):
                data['result'] = {'selected': answer.selected_option, 'is_correct': answer.is_correct, 'explanation': block['explanation']}
            blocks.append(data)
        return Response({'blocks': blocks, 'can_edit': can_edit(request, lesson)})


class LessonBlockEditorView(APIView):
    permission_classes = [IsAuthenticated]

    def get_lesson(self, request, lesson_id, lock=False):
        qs = Lesson.objects.select_related('course')
        if lock:
            qs = qs.select_for_update()
        lesson = get_object_or_404(qs, pk=lesson_id)
        if not can_edit(request, lesson):
            raise NotFound()
        return lesson

    @staticmethod
    def editor_payload(lesson):
        details = lesson_details(lesson)
        return {
            'lesson_id': lesson.pk,
            'name': lesson.name,
            'course_id': lesson.course_id,
            'course_name': lesson.course.name,
            'blocks': lesson.interactive_blocks,
            'revision': revision(lesson.interactive_blocks),
            'details': details,
            'details_revision': revision(details),
        }

    def get(self, request, lesson_id):
        lesson = self.get_lesson(request, lesson_id)
        return Response(self.editor_payload(lesson))

    @transaction.atomic
    def put(self, request, lesson_id):
        lesson = self.get_lesson(request, lesson_id, lock=True)
        if not isinstance(request.data, dict) or request.data.get('revision') != revision(lesson.interactive_blocks):
            return Response({'detail': 'Содержание изменилось. Откройте редактор заново.'}, status=409)
        blocks = validate_blocks(request.data.get('blocks'))
        changes = {}
        if blocks != lesson.interactive_blocks:
            changes['interactive_blocks'] = blocks
        if 'details' in request.data:
            current = lesson_details(lesson)
            if request.data.get('details_revision') != revision(current):
                return Response({'detail': 'Основные поля урока изменились. Откройте редактор заново.'}, status=409)
            details = validate_details(request.data['details'], current)
            changes.update({key: value for key, value in details.items() if value != current[key]})
        if changes:
            for key, value in changes.items():
                setattr(lesson, key, value)
            lesson.save(update_fields=list(changes))
        return Response(self.editor_payload(lesson))


class LessonQuizAnswerView(APIView):
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request, lesson_id):
        lesson = get_object_or_404(readable_lessons(request).select_related('course'), pk=lesson_id)
        # Lock separately: readable_lessons uses DISTINCT, unsupported with FOR UPDATE on PostgreSQL.
        lesson = get_object_or_404(Lesson.objects.select_for_update(), pk=lesson.pk)
        if not isinstance(request.data, dict):
            raise serializers.ValidationError('Некорректный ответ.')
        block = next((b for b in lesson.interactive_blocks if b['type'] == 'quiz' and b['id'] == request.data.get('block_id')), None)
        if block is None or request.data.get('revision') != revision(block):
            return Response({'detail': 'Вопрос изменился. Обновите урок.'}, status=409)
        selected = request.data.get('selected')
        if type(selected) is not int or not 0 <= selected < len(block['options']):
            raise serializers.ValidationError('Выберите допустимый вариант ответа.')
        correct = selected == block['correct']
        StudentAnswer.objects.update_or_create(user=request.user, lesson=lesson, block_id=block['id'], defaults={'revision': revision(block), 'selected_option': selected, 'is_correct': correct})
        return Response({'selected': selected, 'is_correct': correct, 'explanation': block['explanation']})


class FreeCourseEnrollView(APIView):
    """Free enrollment only; this endpoint never invokes Stripe."""
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request, course_id):
        course = get_object_or_404(Course.objects.select_for_update(), pk=course_id, is_published=True)
        if course.price > 0:
            return Response({'detail': 'Курс больше не бесплатный. Обновите страницу.'}, status=409)
        purchase, created = CoursePurchase.objects.get_or_create(
            user=request.user, course=course,
            defaults={'status': CoursePurchase.AccessStatus.ACTIVE},
        )
        if purchase.status != CoursePurchase.AccessStatus.ACTIVE:
            purchase.status = CoursePurchase.AccessStatus.ACTIVE
            purchase.save(update_fields=['status'])
        return Response({'access_granted': True, 'course_purchase_id': purchase.pk}, status=201 if created else 200)
