from django.contrib import admin

from .models import Course, Lesson, LessonProgress


class LessonInline(admin.TabularInline):
    model = Lesson
    extra = 0
    fields = ("position", "name", "description", "video_url")
    ordering = ("position", "id")


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    list_display = ("name", "owner", "price", "is_published")
    list_filter = ("is_published",)
    search_fields = ("name", "description", "owner__email")
    inlines = (LessonInline,)


@admin.register(Lesson)
class LessonAdmin(admin.ModelAdmin):
    exclude = ("interactive_blocks",)
    list_display = ("name", "course", "position", "owner")
    list_filter = ("course",)
    search_fields = ("name", "description", "course__name")
    ordering = ("course", "position", "id")


@admin.register(LessonProgress)
class LessonProgressAdmin(admin.ModelAdmin):
    list_display = ("user", "lesson", "is_completed", "completed_at")
    list_filter = ("is_completed", "lesson__course")
    search_fields = ("user__email", "lesson__name", "lesson__course__name")
