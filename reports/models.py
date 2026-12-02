from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
from datetime import timedelta


class Admin(models.Model):
    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='admin_profile'
    )

    name = models.CharField(max_length=100)
    email = models.EmailField(max_length=50)
    phone = models.CharField(max_length=15)

    def __str__(self):
        return self.name


class Student(models.Model):

    APPROVAL_STATUS = [
    ('pending', 'Pending'),
    ('approved', 'Approved'),
    ]

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='student_profile'
    )

    name = models.CharField(max_length=100)
    email = models.EmailField(max_length=50)
    phone = models.CharField(max_length=15)

    approval_status = models.CharField(
        max_length=20,
        choices=APPROVAL_STATUS,
        default='approved'
    )

    pending_name = models.CharField(max_length=100, blank=True)
    pending_email = models.EmailField(max_length=50, blank=True)
    pending_phone = models.CharField(max_length=15, blank=True)

    def __str__(self):
        return self.name

class PendingProfileUpdate(models.Model):
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name='pending_profile_updates'
    )

    name = models.CharField(max_length=100)
    email = models.EmailField(max_length=50)
    phone = models.CharField(max_length=15)

    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ]

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='pending'
    )

    rejection_reason = models.TextField(blank=True, default='')
    submitted_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    @property
    def requested_changes_display(self):
        changes = []
        if self.email and self.email.strip().lower() != (self.student.email or '').strip().lower():
            changes.append('Email address')
        if self.name and self.name.strip() != (self.student.name or '').strip():
            changes.append('Name')
        if self.phone and self.phone.strip() != (self.student.phone or '').strip():
            changes.append('Phone number')
        if not changes:
            return 'Email address'
        return ', '.join(changes)

    def __str__(self):
        return f"Profile update for {self.student.name} ({self.status})"

class Subject(models.Model):
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True, default='')

    def __str__(self):
        return self.name

class StudentOTP(models.Model):
    student = models.ForeignKey(
        'Student',
        on_delete=models.CASCADE,
        related_name='otps'
    )
    otp = models.CharField(max_length=6)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    is_used = models.BooleanField(default=False)

    def is_expired(self):
        return timezone.now() >= self.expires_at

    def __str__(self):
        return f"OTP for {self.student.name}"


class Question(models.Model):
    subject = models.ForeignKey(Subject,on_delete=models.CASCADE)
    question_text = models.TextField()

    def __str__(self):
        return self.question_text

class Option(models.Model):
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name='options')
    option_text = models.CharField(max_length=200)
    is_answer = models.BooleanField(default=False)

    def __str__(self):
        return self.option_text

class Contact(models.Model):
    sender = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='contact_messages'
    )
    name = models.CharField(max_length=100)
    email = models.EmailField(max_length=254)
    subject = models.CharField(max_length=200)
    message = models.TextField()
    submitted_at = models.DateTimeField(auto_now_add=True)
    reply = models.TextField(blank=True, default='')
    replied_at = models.DateTimeField(null=True, blank=True)
    replied_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='contact_replies'
    )
    is_replied = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.subject} - {self.name}"


class TestAttempt(models.Model):
    STATUS_CHOICES = [
        ('in_progress', 'In Progress'),
        ('completed', 'Completed'),
        ('abandoned', 'Abandoned'),
    ]

    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name='test_attempts'
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.CASCADE,
        related_name='test_attempts'
    )
    start_time = models.DateTimeField(auto_now_add=True)
    end_time = models.DateTimeField(null=True, blank=True)
    is_completed = models.BooleanField(default=False)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='in_progress'
    )
    total_questions = models.PositiveIntegerField(default=0)
    score = models.FloatField(default=0.0)

    class Meta:
        ordering = ['-start_time']

    def __str__(self):
        return f"{self.student.name} - {self.subject.name} (Attempt #{self.id})"

    @property
    def duration(self):
        if self.start_time and self.end_time:
            return self.end_time - self.start_time
        return None


class TestResult(models.Model):
    test_attempt = models.OneToOneField(
        TestAttempt,
        on_delete=models.CASCADE,
        related_name='result'
    )
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name='test_results',
        null=True,
        blank=True
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.CASCADE,
        related_name='test_results',
        null=True,
        blank=True
    )
    total_questions = models.PositiveIntegerField(default=0)
    correct_answers = models.PositiveIntegerField(default=0)
    wrong_answers = models.PositiveIntegerField(default=0)
    score = models.FloatField(default=0.0)
    percentage = models.FloatField(default=0.0)
    passed = models.BooleanField(default=False)
    submitted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-submitted_at']

    def save(self, *args, **kwargs):
        if self.test_attempt:
            if not self.student:
                self.student = self.test_attempt.student
            if not self.subject:
                self.subject = self.test_attempt.subject
            if self.total_questions > 0 and self.percentage == 0.0 and self.correct_answers > 0:
                self.percentage = round((self.correct_answers / self.total_questions) * 100, 2)
        super().save(*args, **kwargs)

    def __str__(self):
        student_name = self.student.name if self.student else (self.test_attempt.student.name if self.test_attempt else "Unknown")
        subject_name = self.subject.name if self.subject else (self.test_attempt.subject.name if self.test_attempt else "Unknown")
        return f"Result: {student_name} - {subject_name} ({self.score} pts / {self.percentage}%)"

class StudentAnswer(models.Model):
    test_attempt = models.ForeignKey(
        TestAttempt,
        on_delete=models.CASCADE,
        related_name='student_answers'
    )
    question = models.ForeignKey(
        Question,
        on_delete=models.CASCADE
    )
    selected_option = models.ForeignKey(
        Option,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    class Meta:
        unique_together = ('test_attempt', 'question')

    def __str__(self):
        return f"{self.test_attempt} - {self.question}"


class Feedback(models.Model):
    sender = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='feedback_submissions'
    )
    name = models.CharField(max_length=100)
    email = models.EmailField(max_length=254)
    subject = models.CharField(max_length=200)
    message = models.TextField()
    submitted_at = models.DateTimeField(auto_now_add=True)
    reply = models.TextField(blank=True, default='')
    replied_at = models.DateTimeField(null=True, blank=True)
    replied_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='feedback_replies'
    )
    is_replied = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.subject} - {self.name}"
