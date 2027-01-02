from django.conf import settings
from django.db import models


class Course(models.Model):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="courses",
        verbose_name="Владелец",
    )
    name = models.CharField(
        max_length=255,
        verbose_name="Название",
    )

    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        verbose_name="Цена",
    )

    price_czk = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name="Цена в CZK",
    )

    price_eur = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name="Цена в EUR",
    )

    preview = models.ImageField(
        upload_to="courses/previews/",
        blank=True,
        null=True,
        verbose_name="Превью",
    )

    description = models.TextField(
        verbose_name="Описание",
    )

    is_published = models.BooleanField(
        default=False,
        verbose_name="Опубликован",
    )

    def __str__(self):
        return self.name


class Lesson(models.Model):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="lessons",
        verbose_name="Владелец",
    )
    course = models.ForeignKey(
        Course,
        on_delete=models.CASCADE,
        related_name="lessons",
        verbose_name="Курс",
    )
    name = models.CharField(
        max_length=255,
        verbose_name="Название",
    )
    description = models.TextField(
        verbose_name="Описание",
    )
    preview = models.ImageField(
        upload_to="lessons/previews/",
        blank=True,
        null=True,
        verbose_name="Превью",
    )
    position = models.PositiveIntegerField(default=0, verbose_name="Порядок в курсе")
    theory = models.TextField(blank=True, verbose_name="Теория")
    code_example = models.TextField(blank=True, verbose_name="Пример кода")
    exercise = models.TextField(blank=True, verbose_name="Практическое задание")
    interactive_blocks = models.JSONField(default=list, blank=True, verbose_name="Интерактивные блоки")
    video_url = models.URLField(
        verbose_name="Ссылка на видео",
    )

    class Meta:
        ordering = ["position", "id"]

    def __str__(self):
        return self.name


class LessonProgress(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="lesson_progress", verbose_name="Пользователь")
    lesson = models.ForeignKey(Lesson, on_delete=models.CASCADE, related_name="progress_records", verbose_name="Урок")
    is_completed = models.BooleanField(default=False, verbose_name="Завершён")
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name="Дата завершения")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "lesson"], name="unique_user_lesson_progress")]
        ordering = ["lesson__course_id", "lesson__position", "lesson_id"]
        verbose_name = "Прогресс урока"
        verbose_name_plural = "Прогресс уроков"

    def __str__(self):
        return f"{self.user} - {self.lesson}"


class StudentAnswer(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    lesson = models.ForeignKey(Lesson, on_delete=models.CASCADE, related_name="student_answers")
    block_id = models.UUIDField()
    revision = models.CharField(max_length=64)
    selected_option = models.PositiveIntegerField()
    is_correct = models.BooleanField()
    answered_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "lesson", "block_id"], name="unique_student_lesson_block_answer")]
