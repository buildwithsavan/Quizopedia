from django.contrib import admin
from .models import (
    Admin, Student, Subject, Question, Option, StudentOTP,
    PendingProfileUpdate, Contact, Feedback, TestAttempt, TestResult
)

from django.core.mail import send_mail
from django.conf import settings
from .models import StudentAnswer

admin.site.register(Admin)
admin.site.register(StudentAnswer)

@admin.register(Student)
class StudentAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'email', 'phone', 'approval_status', 'pending_name', 'pending_email')
    list_filter = ('approval_status',)
    actions = ['approve_profiles', 'reject_profiles']

    @admin.action(description='Approve selected student profile updates')
    def approve_profiles(self, request, queryset):
        count = 0
        for student in queryset.filter(approval_status='pending'):
            target_email = student.pending_email or student.email
            student.name = student.pending_name or student.name
            student.email = student.pending_email or student.email
            student.phone = student.pending_phone or student.phone
            student.approval_status = 'approved'
            student.pending_name = ''
            student.pending_email = ''
            student.pending_phone = ''
            student.save()

            if student.user:
                student.user.email = student.email
                student.user.save()

            if target_email:
                try:
                    send_mail(
                        subject='Quizopedia - Profile Update Approved!',
                        message=(
                            f'Hello {student.name},\n\n'
                            'Your profile update request on Quizopedia has been APPROVED by an administrator.\n\n'
                            f'- Name: {student.name}\n'
                            f'- Email: {student.email}\n'
                            f'- Phone: {student.phone}\n\n'
                            'Best regards,\n'
                            'The Quizopedia Team'
                        ),
                        from_email=settings.DEFAULT_FROM_EMAIL,
                        recipient_list=[target_email],
                        fail_silently=True,
                    )
                except Exception:
                    pass
            count += 1
        self.message_user(request, f"{count} student profile(s) approved and notified.")

    @admin.action(description='Reject selected student profile updates')
    def reject_profiles(self, request, queryset):
        count = 0
        for student in queryset.filter(approval_status='pending'):
            target_email = student.pending_email or student.email
            student.approval_status = 'approved'
            student.pending_name = ''
            student.pending_email = ''
            student.pending_phone = ''
            student.save()

            if target_email:
                try:
                    send_mail(
                        subject='Quizopedia - Profile Update Request Declined',
                        message=(
                            f'Hello {student.name},\n\n'
                            'Your profile update request was reviewed and declined by an administrator.\n\n'
                            'Your existing profile information remains in place.\n\n'
                            'Best regards,\n'
                            'The Quizopedia Team'
                        ),
                        from_email=settings.DEFAULT_FROM_EMAIL,
                        recipient_list=[target_email],
                        fail_silently=True,
                    )
                except Exception:
                    pass
            count += 1
        self.message_user(request, f"{count} student profile(s) rejected and notified.")


@admin.register(Subject)
class SubjectAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'description')

class OptionInline(admin.TabularInline):
    model = Option
    extra = 4
    min_num = 4
    fields = ('option_text', 'is_answer')

@admin.register(Question)
class QuestionAdmin(admin.ModelAdmin):
    list_display = ('id', 'subject', 'question_text')
    list_filter = ('subject',)
    inlines = [OptionInline]


@admin.register(Option)
class OptionAdmin(admin.ModelAdmin):
    list_display = ('question', 'option_text', 'is_answer')
    list_filter = ('is_answer',)


@admin.register(StudentOTP)
class StudentOTPAdmin(admin.ModelAdmin):
    list_display = ('student', 'otp', 'created_at', 'expires_at', 'is_used')
    list_filter = ('is_used', 'created_at')


@admin.register(PendingProfileUpdate)
class PendingProfileUpdateAdmin(admin.ModelAdmin):
    list_display = ('student', 'name', 'email', 'phone', 'status', 'submitted_at', 'reviewed_at')
    list_filter = ('status', 'submitted_at')


@admin.register(Contact)
class ContactAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'email', 'subject', 'is_replied', 'submitted_at', 'replied_at')
    list_filter = ('is_replied', 'submitted_at')
    search_fields = ('name', 'email', 'subject', 'message')


@admin.register(Feedback)
class FeedbackAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'email', 'subject', 'is_replied', 'submitted_at', 'replied_at')
    list_filter = ('is_replied', 'submitted_at')
    search_fields = ('name', 'email', 'subject', 'message')


@admin.register(TestAttempt)
class TestAttemptAdmin(admin.ModelAdmin):
    list_display = ('id', 'student', 'subject', 'status', 'is_completed', 'score', 'total_questions', 'start_time')
    list_filter = ('status', 'is_completed', 'subject', 'start_time')
    search_fields = ('student__name', 'subject__name')


@admin.register(TestResult)
class TestResultAdmin(admin.ModelAdmin):
    list_display = ('id', 'student', 'subject', 'score', 'percentage', 'passed', 'correct_answers', 'total_questions', 'submitted_at')
    list_filter = ('passed', 'subject', 'submitted_at')
    search_fields = ('student__name', 'subject__name')
