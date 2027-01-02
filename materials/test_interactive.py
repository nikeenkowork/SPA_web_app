import json
from io import StringIO
from uuid import uuid4

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from rest_framework.test import APITestCase

from materials.interactive import revision
from materials.management.commands.populate_deployment_course import DATA
from materials.models import Course, Lesson, LessonProgress, StudentAnswer
from users.models import CoursePurchase, Payment, User


class InteractiveLessonTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(email='teacher@example.test', password='example-test-password')
        self.student = User.objects.create_user(email='student@example.test', password='example-test-password')
        self.other = User.objects.create_user(email='other@example.test', password='example-test-password')
        self.course = Course.objects.create(owner=self.owner, name='Course', description='Description', price=100, is_published=True)
        self.lesson = Lesson.objects.create(owner=self.owner, course=self.course, name='Lesson', description='Original description', theory='Original theory', video_url='https://www.youtube.com/watch?v=example', position=1)
        self.payment = Payment.objects.create(user=self.student, course=self.course, amount=100, payment_method=Payment.PaymentMethod.TRANSFER, status=Payment.PaymentStatus.PAID)
        self.purchase = CoursePurchase.objects.create(user=self.student, course=self.course, payment=self.payment)
        self.progress = LessonProgress.objects.create(user=self.student, lesson=self.lesson, is_completed=True)
        self.quiz = {'id': str(uuid4()), 'type': 'quiz', 'title': 'Question', 'body': 'Choose', 'options': ['One', 'Two'], 'correct': 1, 'explanation': 'Two is correct'}
        self.lesson.interactive_blocks = [self.quiz]
        self.lesson.save(update_fields=['interactive_blocks'])
        self.base = f'/api/lessons/{self.lesson.pk}/'

    def test_student_cannot_read_answers_or_edit(self):
        self.client.force_authenticate(self.student)
        data = self.client.get(self.base + 'blocks/').data
        self.assertFalse(data['can_edit'])
        self.assertNotIn('correct', data['blocks'][0])
        self.assertNotIn('explanation', data['blocks'][0])
        self.assertNotIn('interactive_blocks', self.client.get(self.base).data)
        self.assertNotIn('interactive_blocks', self.client.get(f'/api/courses/{self.course.pk}/').data['lessons'][0])
        self.assertEqual(self.client.get(self.base + 'blocks/edit/').status_code, 404)
        self.assertEqual(self.client.put(self.base + 'blocks/edit/', {'blocks': [], 'revision': revision([self.quiz])}, format='json').status_code, 404)

    def test_editor_validation_and_preservation(self):
        self.client.force_authenticate(self.owner)
        response = self.client.get(self.base + 'blocks/edit/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['blocks'][0]['correct'], 1)
        header = {'revision': response.data['revision']}
        block = {'id': str(uuid4()), 'type': 'text', 'title': 'New text', 'body': 'New content'}
        bad = {**block, 'type': 'image', 'url': 'javascript:alert(1)'}
        self.assertEqual(self.client.put(self.base + 'blocks/edit/', {**header, 'blocks': [bad]}, format='json').status_code, 400)
        self.assertEqual(self.client.put(self.base + 'blocks/edit/', {**header, 'blocks': [block, block]}, format='json').status_code, 400)
        self.assertEqual(self.client.put(self.base + 'blocks/edit/', {**header, 'blocks': [block, self.quiz]}, format='json').status_code, 200)
        self.assertEqual(self.client.put(self.base + 'blocks/edit/', {**header, 'blocks': []}, format='json').status_code, 409)
        self.lesson.refresh_from_db(); self.progress.refresh_from_db(); self.purchase.refresh_from_db(); self.payment.refresh_from_db()
        self.assertEqual(self.lesson.interactive_blocks, [block, self.quiz])
        self.assertEqual(self.lesson.theory, 'Original theory')
        self.assertEqual(self.lesson.video_url, 'https://www.youtube.com/watch?v=example')
        self.assertTrue(self.progress.is_completed)
        self.assertEqual(self.purchase.payment_id, self.payment.pk)
        self.assertEqual(self.payment.status, Payment.PaymentStatus.PAID)

    def test_quiz_is_graded_and_persisted_per_student(self):
        self.client.force_authenticate(self.student)
        url = self.base + 'quiz/'
        payload = {'block_id': self.quiz['id'], 'revision': revision(self.quiz)}
        self.assertEqual(self.client.post(url, {**payload, 'selected': 4}, format='json').status_code, 400)
        self.assertEqual(self.client.post(url, {**payload, 'revision': 'stale', 'selected': 1}, format='json').status_code, 409)
        wrong = self.client.post(url, {**payload, 'selected': 0}, format='json')
        self.assertFalse(wrong.data['is_correct'])
        good = self.client.post(url, {**payload, 'selected': 1}, format='json')
        self.assertTrue(good.data['is_correct'])
        self.assertEqual(StudentAnswer.objects.filter(user=self.student, lesson=self.lesson).count(), 1)
        self.assertTrue(self.client.get(self.base + 'blocks/').data['blocks'][0]['result']['is_correct'])
        self.client.force_authenticate(self.owner)
        self.assertNotIn('result', self.client.get(self.base + 'blocks/').data['blocks'][0])
        new = {**self.quiz, 'correct': 0}
        self.client.put(self.base + 'blocks/edit/', {'blocks': [new], 'revision': revision([self.quiz])}, format='json')
        self.client.force_authenticate(self.student)
        self.assertNotIn('result', self.client.get(self.base + 'blocks/').data['blocks'][0])

    def test_access_revocation_blocks_content_and_answers(self):
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(self.base + 'blocks/').status_code, 404)
        self.purchase.status = CoursePurchase.AccessStatus.REVOKED
        self.purchase.save(update_fields=['status'])
        self.client.force_authenticate(self.student)
        self.assertEqual(self.client.get(self.base + 'blocks/').status_code, 404)
        self.assertEqual(self.client.post(self.base + 'quiz/', {'block_id': self.quiz['id'], 'selected': 1, 'revision': revision(self.quiz)}, format='json').status_code, 404)
        self.assertFalse(StudentAnswer.objects.exists())

    def test_page_includes_editor_and_selection_buttons(self):
        response = self.client.get(f'/lessons/{self.lesson.pk}/')
        for marker in ('data-tab="theory"', 'data-tab="quiz"', 'openEditor', 'Проверить ответ'):
            self.assertContains(response, marker)
        self.assertNotContains(response, 'id="saveBlocks"')
        editor = self.client.get(f'/lessons/{self.lesson.pk}/edit/')
        for marker in ('id="saveBlocks"', 'id="addBlocks"', 'id="editorStatus"', 'id="legacyDetails"', 'AcademyAPI'):
            self.assertContains(editor, marker)
        self.assertNotContains(editor, self.quiz['explanation'])
        course_page = self.client.get(f'/courses/{self.course.pk}/')
        self.assertContains(course_page, 'id="program"')
        self.assertContains(course_page, '/enroll/')
        self.assertContains(self.client.get('/courses/'), 'Открыть курс')

    def test_separate_editor_allows_superuser_and_course_owner(self):
        admin = User.objects.create_superuser(email='admin@example.test', password='example-test-password')
        for owner in (admin, self.owner):
            self.client.force_authenticate(owner)
            result = self.client.get(self.base + 'blocks/edit/')
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.data['lesson_id'], self.lesson.pk)
            self.assertEqual(result.data['course_id'], self.course.pk)
            self.assertEqual(result.data['name'], self.lesson.name)
            self.assertEqual(result.data['details']['theory'], 'Original theory')
        self.client.force_authenticate(self.student)
        self.assertEqual(self.client.get(self.base + 'blocks/edit/').status_code, 404)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(self.base + 'blocks/edit/').status_code, 401)

    def test_edit_legacy_fields_explicitly_and_preserve_identity(self):
        self.client.force_authenticate(self.owner)
        url = self.base + 'blocks/edit/'
        content = self.client.get(url).data
        payload = {'revision': content['revision'], 'blocks': content['blocks'], 'details_revision': content['details_revision'], 'details': {**content['details'], 'theory': 'Updated theory', 'video_url': ''}}
        bad = {**payload, 'details': {**payload['details'], 'video_url': 'https://example.test/not-youtube'}}
        self.assertEqual(self.client.put(url, bad, format='json').status_code, 400)
        bad = {**payload, 'details': {**payload['details'], 'owner': self.student.pk}}
        self.assertEqual(self.client.put(url, bad, format='json').status_code, 400)
        self.assertEqual(self.client.put(url, payload, format='json').status_code, 200)
        self.assertEqual(self.client.put(url, payload, format='json').status_code, 409)
        self.lesson.refresh_from_db(); self.progress.refresh_from_db(); self.purchase.refresh_from_db()
        self.assertEqual(self.lesson.theory, 'Updated theory')
        self.assertEqual(self.lesson.video_url, '')
        self.assertEqual(self.lesson.name, 'Lesson')
        self.assertEqual(self.lesson.course_id, self.course.pk)
        self.assertEqual(self.lesson.owner_id, self.owner.pk)
        self.assertEqual(self.lesson.interactive_blocks, [self.quiz])
        self.assertTrue(self.progress.is_completed)
        self.assertEqual(self.purchase.payment_id, self.payment.pk)

    def test_stale_details_do_not_partially_save_blocks(self):
        self.client.force_authenticate(self.owner)
        url = self.base + 'blocks/edit/'
        content = self.client.get(url).data
        Lesson.objects.filter(pk=self.lesson.pk).update(theory='Another author edit')
        data = {'revision': content['revision'], 'blocks': [], 'details_revision': content['details_revision'], 'details': content['details']}
        self.assertEqual(self.client.put(url, data, format='json').status_code, 409)
        self.lesson.refresh_from_db()
        self.assertEqual(self.lesson.interactive_blocks, [self.quiz])
        self.assertEqual(self.lesson.theory, 'Another author edit')

    def test_free_enrollment_without_payment_and_in_my_courses(self):
        free = Course.objects.create(owner=self.owner, name='Free', description='Free course', price=0, is_published=True)
        self.client.force_authenticate(self.other)
        url = f'/api/courses/{free.pk}/enroll/'
        self.assertEqual(self.client.post(url, {}, format='json').status_code, 201)
        self.assertEqual(self.client.post(url, {}, format='json').status_code, 200)
        self.assertEqual(CoursePurchase.objects.filter(user=self.other, course=free, payment__isnull=True).count(), 1)
        self.assertFalse(Payment.objects.filter(user=self.other, course=free).exists())
        purchased = self.client.get('/api/courses/?purchased=true').data
        self.assertIn(free.pk, [row['id'] for row in purchased['results']])
        self.assertEqual(self.client.post(f'/api/courses/{self.course.pk}/enroll/', {}, format='json').status_code, 409)
        self.assertFalse(CoursePurchase.objects.filter(user=self.other, course=self.course).exists())
        free.is_published = False
        free.save(update_fields=['is_published'])
        self.assertEqual(self.client.post(url, {}, format='json').status_code, 404)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.post(url, {}, format='json').status_code, 401)


class PopulateInteractiveCourseTests(TestCase):
    def setUp(self):
        self.data = json.loads(DATA.read_text(encoding='utf-8'))
        self.owner = User.objects.create_user(email='owner-seed@example.test', password='example-test-password')
        self.student = User.objects.create_user(email='student-seed@example.test', password='example-test-password')
        self.course = Course.objects.create(id=1, owner=self.owner, name=self.data['course_name'], description='Original', price=0, is_published=True)
        for row in self.data['lessons']:
            Lesson.objects.create(id=row['lesson_id'], owner=self.owner, course=self.course, name=f"{row['lesson_id']}. {row['name']}", description='Original', position=row['lesson_id'], video_url='https://youtu.be/example')
        self.progress = LessonProgress.objects.create(user=self.student, lesson_id=1, is_completed=True)
        self.purchase = CoursePurchase.objects.create(user=self.student, course=self.course)

    def test_dry_run_and_population_idempotent(self):
        call_command('populate_deployment_course', dry_run=True, stdout=StringIO())
        self.assertTrue(all(not lesson.interactive_blocks for lesson in self.course.lessons.all()))
        call_command('populate_deployment_course', stdout=StringIO())
        original = list(self.course.lessons.values_list('id', 'interactive_blocks'))
        self.assertEqual(len(original), 7)
        self.assertTrue(all(len(blocks) == 7 for _, blocks in original))
        call_command('populate_deployment_course', stdout=StringIO())
        self.assertEqual(original, list(self.course.lessons.values_list('id', 'interactive_blocks')))
        self.assertTrue(self.course.lessons.filter(video_url='https://youtu.be/example').count() == 7)
        self.assertTrue(LessonProgress.objects.get(pk=self.progress.pk).is_completed)
        self.assertTrue(CoursePurchase.objects.filter(pk=self.purchase.pk).exists())

    def test_preflight_mismatch_changes_nothing(self):
        Lesson.objects.filter(pk=7).update(name='Mismatch')
        with self.assertRaises(CommandError):
            call_command('populate_deployment_course', stdout=StringIO())
        self.assertTrue(all(not lesson.interactive_blocks for lesson in self.course.lessons.all()))

    def test_existing_teacher_edits_are_not_overwritten(self):
        custom = [{'id': str(uuid4()), 'type': 'text', 'title': 'Teacher title', 'body': 'Teacher content'}]
        Lesson.objects.filter(pk=7).update(interactive_blocks=custom)
        with self.assertRaises(CommandError):
            call_command('populate_deployment_course', stdout=StringIO())
        self.assertEqual(Lesson.objects.get(pk=7).interactive_blocks, custom)
        self.assertEqual(Lesson.objects.get(pk=1).interactive_blocks, [])
