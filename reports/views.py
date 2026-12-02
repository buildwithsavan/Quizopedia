from django.shortcuts import render, redirect, get_object_or_404
from django.http import JsonResponse
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth import login as auth_login, logout as auth_logout
from django.contrib.auth.forms import AuthenticationForm
from django.db.models import Count, Prefetch
from django.db import transaction
from django.contrib import messages
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from django.conf import settings
from datetime import timedelta
import random
import time
from .models import (
    Admin, Student, Question, Subject, Option, PendingProfileUpdate,
    StudentOTP, Contact, Feedback, TestAttempt, TestResult, StudentAnswer
)
from .forms import StudentProfileForm, ContactForm
from django.utils import timezone
from django.core.paginator import Paginator
from django.db.models import Q

OTP_RESEND_COOLDOWN = 30

def home(request):
    subjects = Subject.objects.annotate(question_count=Count('question')).order_by('name')
    is_authenticated_student = request.user.is_authenticated and not request.user.is_staff
    sender_name = ''
    sender_email = ''

    if is_authenticated_student:
        student = getattr(request.user, 'student_profile', None)
        sender_name = (
            (student.name if student and student.name else '')
            or request.user.get_full_name()
            or request.user.username
        )
        sender_email = (
            (student.email if student and student.email else '')
            or request.user.email
            or ''
        )

    return render(request, 'reports/home.html', {
        'subjects': subjects,
        'sender_name': sender_name,
        'sender_email': sender_email,
    })


@login_required
def dashboard(request):
    if not request.user.is_staff:
        return redirect('profile')

    total_students = Student.objects.count()
    total_questions = Question.objects.count()
    total_subjects = Subject.objects.count()
    pending_count = PendingProfileUpdate.objects.filter(status='pending').count()

    enrolled_students = Student.objects.all().order_by('id')

    return render(
        request,
        'reports/dashboard.html',
        {
            'total_students': total_students,
            'total_questions': total_questions,
            'total_subjects': total_subjects,
            'pending_count': pending_count,
            'enrolled_students': enrolled_students,
        }
    )

def _get_admin_recipient_emails():
    admin_emails = set()
    for adm in Admin.objects.exclude(email='').values_list('email', flat=True):
        if adm and '@' in adm:
            admin_emails.add(adm.strip())
    for staff in User.objects.filter(is_staff=True).exclude(email='').values_list('email', flat=True):
        if staff and '@' in staff:
            admin_emails.add(staff.strip())
    if settings.DEFAULT_FROM_EMAIL and '@' in settings.DEFAULT_FROM_EMAIL:
        admin_emails.add(settings.DEFAULT_FROM_EMAIL.strip())
    return list(admin_emails)


def _render_admin_inbox(request, model_cls, reply_url_prefix, page_mode):
    if not request.user.is_staff:
        return redirect('profile')

    status_filter = request.GET.get('status', 'all').strip().lower()

    all_items = model_cls.objects.select_related(
        'sender', 'replied_by'
    ).order_by('-submitted_at')

    total_count = all_items.count()
    pending_count = all_items.filter(is_replied=False).count()
    replied_count = all_items.filter(is_replied=True).count()

    if status_filter == 'pending':
        filtered_items = all_items.filter(is_replied=False)
    elif status_filter == 'replied':
        filtered_items = all_items.filter(is_replied=True)
    else:
        status_filter = 'all'
        filtered_items = all_items

    messages_data = {
        str(c.id): {
            'id': c.id,
            'name': c.name,
            'email': c.email,
            'subject': c.subject,
            'message': c.message,
            'submitted_at': c.submitted_at.strftime("%d %b %Y, %I:%M %p"),
            'is_replied': c.is_replied,
            'reply': c.reply or '',
            'replied_at': c.replied_at.strftime("%d %b %Y, %I:%M %p") if c.replied_at else '',
            'replied_by': c.replied_by.username if c.replied_by else '',
            'reply_url': f'{reply_url_prefix}{c.id}/',
        }
        for c in filtered_items
    }

    return render(
        request,
        'reports/admin_contact_messages.html',
        {
            'contact_messages': filtered_items,
            'messages_data': messages_data,
            'status_filter': status_filter,
            'total_count': total_count,
            'pending_count': pending_count,
            'replied_count': replied_count,
            'page_mode': page_mode,
        }
    )


def _handle_admin_inbox_detail(request, model_cls, obj_id, send_reply_fn, default_redirect_name, page_mode):
    if not request.user.is_staff:
        return redirect('profile')

    item = get_object_or_404(model_cls, pk=obj_id)

    if request.method == 'POST':
        reply_text = request.POST.get('reply', '').strip()

        if not reply_text:
            messages.error(
                request,
                'Please enter a reply message before submitting.'
            )
        else:
            try:
                send_reply_fn(item, reply_text)

                item.reply = reply_text
                item.is_replied = True
                item.replied_at = timezone.now()
                item.replied_by = request.user
                item.save()

                messages.success(
                    request,
                    f'Reply sent to {item.email} successfully!'
                )

            except Exception as e:
                messages.error(
                    request,
                    f'Email could not be sent. Please try again. Error: {e}'
                )

            next_url = request.POST.get('next')
            if next_url and next_url.startswith('/'):
                return redirect(next_url)

            return redirect(default_redirect_name)

    return render(
        request,
        'reports/admin_contact.html',
        {
            'contact': item,
            'page_mode': page_mode,
        }
    )


@login_required
def contact_messages(request):
    return _render_admin_inbox(request, Contact, '/contact-messages/', 'contact_messages')


@login_required
def contact_message_detail(request, contact_id):
    return _handle_admin_inbox_detail(
        request, Contact, contact_id, send_contact_reply_email, 'contact_messages', 'contact_messages'
    )


@login_required
def admin_feedback_list(request):
    return _render_admin_inbox(request, Feedback, '/feedback-messages/', 'feedback')


@login_required
def admin_feedback_detail(request, feedback_id):
    return _handle_admin_inbox_detail(
        request, Feedback, feedback_id, send_feedback_reply_email, 'admin_feedback_list', 'feedback'
    )


def send_contact_submission_emails(contact, request=None):
    if contact.email:
        try:
            send_mail(
                subject=f'Quizopedia — Message Submitted: {contact.subject}',
                message=(
                    f'Hello {contact.name},\n\n'
                    'Thank you for contacting Quizopedia support. Your message has been received:\n\n'
                    f'Subject: {contact.subject}\n'
                    f'Date: {contact.submitted_at.strftime("%d %b %Y, %I:%M %p")}\n\n'
                    'Your Message:\n'
                    f'{contact.message}\n\n'
                    'Our administration team will review your message and reply soon.\n\n'
                    'Best regards,\n'
                    'The Quizopedia Team'
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[contact.email],
                fail_silently=True,
            )
        except Exception:
            pass

    admin_emails = _get_admin_recipient_emails()
    if admin_emails:
        try:
            send_mail(
                subject=f'Quizopedia — New Student Message: {contact.subject}',
                message=(
                    'Hello Admin,\n\n'
                    'A new contact message has been submitted on Quizopedia:\n\n'
                    f'Sender Name: {contact.name}\n'
                    f'Sender Email: {contact.email}\n'
                    f'Subject: {contact.subject}\n'
                    f'Date: {contact.submitted_at.strftime("%d %b %Y, %I:%M %p")}\n\n'
                    'Message:\n'
                    f'{contact.message}\n\n'
                    'You can view and reply to this message directly in the Quizopedia Admin Panel.\n\n'
                    'Best regards,\n'
                    'Quizopedia Notification System'
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=admin_emails,
                fail_silently=True,
            )
        except Exception:
            pass


def send_contact_reply_email(contact, reply_text):
    if not contact.email:
        raise ValueError('Student email address is missing.')

    send_mail(
        subject=f'Quizopedia — Response to your message: {contact.subject}',
        message=(
            f'Hello {contact.name},\n\n'
            'An administrator has replied to your message on Quizopedia:\n\n'
            '--------------------------------------------------\n'
            'Your Original Message:\n'
            f'Subject: {contact.subject}\n'
            f'{contact.message}\n\n'
            '--------------------------------------------------\n'
            'Admin Response:\n'
            f'{reply_text}\n\n'
            '--------------------------------------------------\n'
            'If you have further questions, feel free to submit '
            'another message through the Contact Us page.\n\n'
            'Best regards,\n'
            'The Quizopedia Team'
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[contact.email],
        fail_silently=False,
    )


def send_feedback_submission_emails(feedback_obj, request=None):
    if feedback_obj.email:
        try:
            send_mail(
                subject=f'Quizopedia — Thank You for Sharing Feedback: {feedback_obj.subject}',
                message=(
                    f'Hello {feedback_obj.name},\n\n'
                    'Thank you for sharing your valuable feedback with Quizopedia. '
                    'Your submission has been recorded and forwarded to our administration team:\n\n'
                    f'Topic: {feedback_obj.subject}\n'
                    f'Date: {feedback_obj.submitted_at.strftime("%d %b %Y, %I:%M %p")}\n\n'
                    'Your Feedback:\n'
                    f'{feedback_obj.message}\n\n'
                    'If your feedback requires follow-up, an administrator will reply directly to this email address.\n\n'
                    'Best regards,\n'
                    'The Quizopedia Team'
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[feedback_obj.email],
                fail_silently=True,
            )
        except Exception:
            pass

    admin_emails = _get_admin_recipient_emails()
    if admin_emails:
        try:
            send_mail(
                subject=f'Quizopedia — New Feedback Received: {feedback_obj.subject}',
                message=(
                    'Hello Admin,\n\n'
                    'New user feedback has been submitted on Quizopedia:\n\n'
                    f'Name: {feedback_obj.name}\n'
                    f'Email: {feedback_obj.email}\n'
                    f'Topic: {feedback_obj.subject}\n'
                    f'Date: {feedback_obj.submitted_at.strftime("%d %b %Y, %I:%M %p")}\n\n'
                    'Feedback:\n'
                    f'{feedback_obj.message}\n\n'
                    'You can view and respond to this feedback from the Feedback section in the Quizopedia Admin Panel.\n\n'
                    'Best regards,\n'
                    'Quizopedia Notification System'
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=admin_emails,
                fail_silently=True,
            )
        except Exception:
            pass


def send_feedback_reply_email(feedback_obj, reply_text):
    if not feedback_obj.email:
        raise ValueError('Sender email address is missing.')

    send_mail(
        subject=f'Quizopedia — Response to your feedback: {feedback_obj.subject}',
        message=(
            f'Hello {feedback_obj.name},\n\n'
            'Thank you again for sharing your feedback with Quizopedia. '
            'An administrator has sent the following response:\n\n'
            '--------------------------------------------------\n'
            'Your Feedback:\n'
            f'Topic: {feedback_obj.subject}\n'
            f'{feedback_obj.message}\n\n'
            '--------------------------------------------------\n'
            'Admin Response:\n'
            f'{reply_text}\n\n'
            '--------------------------------------------------\n'
            'We appreciate you helping us improve Quizopedia.\n\n'
            'Best regards,\n'
            'The Quizopedia Team'
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[feedback_obj.email],
        fail_silently=False,
    )

@login_required
def question_bank(request):
    if not request.user.is_staff:
        return redirect('profile')

    subjects = Subject.objects.all().order_by('name')
    selected_subject_id = request.GET.get('subject', '').strip()
    search_query = request.GET.get('q', '').strip()

    questions = Question.objects.select_related(
        'subject'
    ).prefetch_related(
        Prefetch('options', queryset=Option.objects.order_by('id'))
    )

    if selected_subject_id:
        questions = questions.filter(subject_id=selected_subject_id)

    if search_query:
        questions = questions.filter(
            Q(question_text__icontains=search_query)
            | Q(subject__name__icontains=search_query)
            | Q(options__option_text__icontains=search_query)
        ).distinct()

    questions = questions.order_by('subject__name', 'id')

    total_questions_count = questions.count()

    paginator = Paginator(questions, 10)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    try:
        elided_page_range = paginator.get_elided_page_range(
            page_obj.number, on_each_side=1, on_ends=1
        )
    except Exception:
        elided_page_range = paginator.page_range

    questions_data = {
        str(q.id): {
            'id': q.id,
            'subject_id': q.subject_id,
            'subject_name': q.subject.name,
            'question_text': q.question_text,
            'options': [
                {
                    'id': opt.id,
                    'text': opt.option_text,
                    'is_answer': opt.is_answer,
                }
                for opt in q.options.all()
            ],
        }
        for q in page_obj.object_list
    }

    return render(
        request,
        'reports/question_bank.html',
        {
            'subjects': subjects,
            'selected_subject_id': selected_subject_id,
            'search_query': search_query,
            'questions': page_obj.object_list,
            'questions_data': questions_data,
            'total_questions_count': total_questions_count,
            'page_obj': page_obj,
            'paginator': paginator,
            'elided_page_range': elided_page_range,
        }
    )




@login_required
def admin_list(request):
    if not request.user.is_staff:
        return redirect('profile')
    admins = Admin.objects.all().order_by('id')
    return render(request, 'reports/admin_list.html', {'admins': admins})

@login_required
def student_list(request):
    if not request.user.is_staff:
        return redirect('profile')
    students = Student.objects.all().order_by('id')

    return render(
        request,
        'reports/student_list.html',
        {
            'students': students,
        }
    )


@login_required
def pending_approvals(request):
    if not request.user.is_staff:
        return redirect('profile')

    pending_updates = PendingProfileUpdate.objects.filter(
        status='pending'
    ).select_related('student').order_by('-submitted_at')

    return render(
        request,
        'reports/pending_approvals.html',
        {
            'pending_updates': pending_updates,
        }
    )

@login_required
def profile(request):
    if request.user.is_staff:
        profile_obj = getattr(request.user, 'admin_profile', None)
        if not profile_obj:
            profile_obj, _ = Admin.objects.get_or_create(
                user=request.user,
                defaults={
                    'name': request.user.get_full_name() or request.user.username,
                    'email': request.user.email or '',
                    'phone': '',
                }
            )
        profile_type = 'Admin'
        pending_update = None
        update_history = []
    else:
        profile_obj = getattr(request.user, 'student_profile', None)
        if not profile_obj:
            profile_obj, _ = Student.objects.get_or_create(
                user=request.user,
                defaults={
                    'name': request.user.get_full_name() or request.user.username,
                    'email': request.user.email or '',
                    'phone': '',
                }
            )
        profile_type = 'Student'
        pending_update = PendingProfileUpdate.objects.filter(
            student=profile_obj, status='pending'
        ).order_by('-submitted_at').first()

        update_history = profile_obj.pending_profile_updates.order_by('-submitted_at')[:5]

    return render(
        request,
        'reports/profile.html',
        {
            'profile': profile_obj,
            'profile_type': profile_type,
            'pending_update': pending_update,
            'update_history': update_history,
        }
    )

@login_required
def admin_profile_update(request):
    if not request.user.is_staff:
        messages.error(request, "Only administrators can update admin profiles.")
        return redirect('profile')

    admin_obj = getattr(request.user, 'admin_profile', None)
    if not admin_obj:
        admin_obj, _ = Admin.objects.get_or_create(
            user=request.user,
            defaults={
                'name': request.user.get_full_name() or request.user.username,
                'email': request.user.email or '',
                'phone': '',
            }
        )

    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        email = request.POST.get('email', '').strip()
        phone = request.POST.get('phone', '').strip()

        if not name:
            messages.error(request, 'Full legal name is required.')
            return redirect('profile')

        if not email:
            messages.error(request, 'Email address is required.')
            return redirect('profile')

        admin_obj.name = name
        admin_obj.email = email
        admin_obj.phone = phone
        admin_obj.save()

        request.user.email = email
        name_parts = name.split(None, 1)
        request.user.first_name = name_parts[0]
        request.user.last_name = name_parts[1] if len(name_parts) > 1 else ''
        request.user.save()

        messages.success(request, 'Admin profile updated successfully!')
        return redirect('profile')

    return redirect('profile')

@login_required
def student_profile_update(request):
    if request.user.is_staff:
        return redirect('profile')

    student = getattr(request.user, 'student_profile', None)
    if not student:
        student, _ = Student.objects.get_or_create(
            user=request.user,
            defaults={
                'name': request.user.get_full_name() or request.user.username,
                'email': request.user.email or '',
                'phone': '',
                'approval_status': 'approved',
            }
        )

    pending_update = PendingProfileUpdate.objects.filter(
        student=student, status='pending'
    ).order_by('-submitted_at').first()

    if request.method == 'POST':
        form = StudentProfileForm(request.POST)
        if form.is_valid():
            new_name = form.cleaned_data['name'].strip()
            new_email = form.cleaned_data['email'].strip()
            new_phone = form.cleaned_data['phone'].strip()

            if (new_name == student.name and
                new_email == student.email and
                new_phone == student.phone):
                messages.info(
                    request,
                    'The details entered match your current active profile. No changes were submitted.'
                )
                return redirect('profile')

            if pending_update:
                pending_update.name = new_name
                pending_update.email = new_email
                pending_update.phone = new_phone
                pending_update.submitted_at = timezone.now()
                pending_update.save()
            else:
                pending_update = PendingProfileUpdate.objects.create(
                    student=student,
                    name=new_name,
                    email=new_email,
                    phone=new_phone,
                    status='pending',
                )

            student.pending_name = new_name
            student.pending_email = new_email
            student.pending_phone = new_phone
            student.approval_status = 'pending'
            student.save()

            if student.email:
                try:
                    send_mail(
                        subject='Quizopedia - Profile Update Request Submitted',
                        message=(
                            f'Hello {student.name},\n\n'
                            'We have received your profile update request on Quizopedia:\n'
                            f'- Requested Name: {pending_update.name}\n'
                            f'- Requested Email: {pending_update.email}\n'
                            f'- Requested Phone: {pending_update.phone}\n\n'
                            'Your changes are pending approval by an administrator. '
                            'You will receive another email notification once your request has been reviewed.\n\n'
                            'Best regards,\n'
                            'The Quizopedia Team'
                        ),
                        from_email=settings.DEFAULT_FROM_EMAIL,
                        recipient_list=[student.email],
                        fail_silently=True,
                    )
                except Exception:
                    pass

            messages.success(
                request,
                'Your profile update request has been successfully submitted and is awaiting administrator approval.'
            )
            return redirect('profile')
    else:
        initial_data = {
            'name': pending_update.name if pending_update else student.name,
            'email': pending_update.email if pending_update else student.email,
            'phone': pending_update.phone if pending_update else student.phone,
        }
        form = StudentProfileForm(initial=initial_data)

    update_history = student.pending_profile_updates.order_by('-submitted_at')[:5]

    return render(
        request,
        'reports/student_profile_update.html',
        {
            'form': form,
            'student': student,
            'pending_update': pending_update,
            'update_history': update_history,
        }
    )

@login_required
def student_withdraw_update(request):
    if request.user.is_staff:
        return redirect('dashboard')

    student = getattr(request.user, 'student_profile', None)
    if not student:
        return redirect('profile')

    if request.method == 'POST':
        pending = PendingProfileUpdate.objects.filter(
            student=student, status='pending'
        ).first()
        if pending:
            pending.delete()
        student.pending_name = ''
        student.pending_email = ''
        student.pending_phone = ''
        student.approval_status = 'approved'
        student.save()
        messages.success(
            request,
            'Your pending profile update request has been withdrawn. Your current profile remains active.'
        )

    return redirect('profile')

@login_required
def approve_student(request, student_id):
    if not request.user.is_staff:
        return redirect('home')

    student = get_object_or_404(Student, id=student_id)

    pending_update = PendingProfileUpdate.objects.filter(
        student=student,
        status='pending'
    ).order_by('-submitted_at').first()

    if pending_update:
        target_email = pending_update.email or student.email

        student.name = pending_update.name
        student.email = pending_update.email
        student.phone = pending_update.phone
        student.approval_status = 'approved'
            
        student.save()

        if student.user:
            student.user.email = student.email
            student.user.save()

        pending_update.status = 'approved'
        pending_update.reviewed_at = timezone.now()
        pending_update.save()

        if target_email:
            try:
                send_mail(
                    subject='Quizopedia - Profile Update Approved!',
                    message=(
                        f'Hello {student.name},\n\n'
                        'Great news! Your profile update request has been APPROVED by an administrator.\n\n'
                        'Your updated details are now active:\n'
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

        messages.success(
            request,
            f'Profile update for {student.name} approved successfully.'
        )

    redirect_to = request.GET.get('next') or request.POST.get('next') or request.META.get('HTTP_REFERER') or 'student_list'
    return redirect(redirect_to)


@login_required
def reject_student(request, student_id):
    if not request.user.is_staff:
        return redirect('home')

    student = get_object_or_404(Student, id=student_id)

    pending_update = PendingProfileUpdate.objects.filter(
        student=student,
        status='pending'
    ).order_by('-submitted_at').first()

    if pending_update:
        return redirect('reject_profile_update', update_id=pending_update.id)

    student.approval_status = 'approved'
    student.save()
    messages.success(request, f'Student {student.name} record updated.')
    redirect_to = request.GET.get('next') or request.POST.get('next') or request.META.get('HTTP_REFERER') or 'student_list'
    return redirect(redirect_to)


@login_required
def approve_profile_update(request, update_id):
    if not request.user.is_staff:
        return redirect('home')

    pending_update = get_object_or_404(
        PendingProfileUpdate,
        id=update_id,
        status='pending'
    )
    student = pending_update.student

    target_email = pending_update.email or student.email

    student.name = pending_update.name
    student.email = pending_update.email
    student.phone = pending_update.phone
    student.approval_status = 'approved'
    student.save()

    if student.user:
        student.user.email = student.email
        student.user.save()

    pending_update.status = 'approved'
    pending_update.reviewed_at = timezone.now()
    pending_update.save()

    if target_email:
        send_mail(
            subject='Quizopedia - Profile Update Approved!',
            message=(
                f'Hello {student.name},\n\n'
                'Your profile update request has been approved.\n\n'
                f'Name: {student.name}\n'
                f'Email: {student.email}\n'
                f'Phone: {student.phone}\n\n'
                'Best regards,\nThe Quizopedia Team'
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[target_email],
            fail_silently=True,
        )

    messages.success(request, 'Profile update approved successfully.')
    redirect_to = request.GET.get('next') or request.POST.get('next') or request.META.get('HTTP_REFERER') or 'pending_approvals'
    return redirect(redirect_to)


@login_required
def reject_profile_update(request, update_id):
    if not request.user.is_staff:
        return redirect('home')

    pending_update = get_object_or_404(
        PendingProfileUpdate,
        id=update_id,
        status='pending'
    )
    student = pending_update.student
    requested_change = pending_update.requested_changes_display

    if request.method == 'POST':
        rejection_reason = request.POST.get('rejection_reason', '').strip()
        if not rejection_reason:
            messages.error(request, 'Please provide a reason for rejection.')
            return redirect('reject_profile_update', update_id=update_id)

        pending_update.status = 'rejected'
        pending_update.rejection_reason = rejection_reason
        pending_update.reviewed_at = timezone.now()
        pending_update.save()

        student.approval_status = 'approved'
        student.save()

        recipients = list(set(filter(None, [student.email, pending_update.email])))

        if recipients:
            email_body = (
                f"Hello {student.name},\n\n"
                "Your profile update request has been reviewed and rejected.\n"
                f"Reason: {rejection_reason}\n\n"
                "Your existing profile information remains unchanged.\n\n"
                "Best regards,\n"
                "The Quizopedia Team"
            )
            try:
                send_mail(
                    subject="Quizopedia — Profile Update Request Rejected",
                    message=email_body,
                    from_email=settings.DEFAULT_FROM_EMAIL,
                    recipient_list=recipients,
                    fail_silently=False,
                )
            except Exception:
                pass

        messages.success(request, f'Profile update request for {student.name} was rejected.')
        return redirect('pending_approvals')

    return render(request, 'reports/reject_profile_update.html', {
        'pending_update': pending_update,
        'student': student,
        'requested_change': requested_change,
        'default_example_reason': 'The provided email address could not be verified.',
    })



@login_required
def create_question(request):
    if not request.user.is_staff:
        return redirect('home')

    subjects = Subject.objects.all().order_by('name')
    selected_subject_id = request.POST.get('subject') or request.GET.get('subject', '')

    if request.method == 'POST':
        subject_id = request.POST.get('subject', '').strip()
        question_text = request.POST.get('question_text', '').strip()
        options = [
            request.POST.get('option_1', '').strip(),
            request.POST.get('option_2', '').strip(),
            request.POST.get('option_3', '').strip(),
            request.POST.get('option_4', '').strip(),
        ]
        correct_option = request.POST.get('correct_option', '')

        errors = []

        try:
            subject = Subject.objects.get(pk=subject_id)
        except (Subject.DoesNotExist, ValueError, TypeError):
            subject = None
            errors.append('Please select a valid subject.')

        if not question_text:
            errors.append('Please enter the question.')

        if any(not option for option in options):
            errors.append('Please fill in all four options.')

        if correct_option not in {'1', '2', '3', '4'}:
            errors.append('Please select exactly one correct option.')

        if not errors:
            with transaction.atomic():
                question = Question.objects.create(
                    subject=subject,
                    question_text=question_text
                )

                Option.objects.bulk_create([
                    Option(
                        question=question,
                        option_text=option_text,
                        is_answer=(str(index) == correct_option)
                    )
                    for index, option_text in enumerate(options, start=1)
                ])

            messages.success(request, 'Question and all four options saved successfully!')
            return redirect('create_question')

        for error in errors:
            messages.error(request, error)

    return render(request, 'reports/create_question.html', {
        'subjects': subjects,
        'selected_subject_id': str(selected_subject_id),
    })


@login_required
def edit_question(request, question_id):
    if not request.user.is_staff:
        return redirect('home')

    question = get_object_or_404(Question, pk=question_id)
    subjects = Subject.objects.all().order_by('name')
    options = list(question.options.order_by('id'))

    if request.method == 'POST':
        subject_id = request.POST.get('subject', '').strip()
        question_text = request.POST.get('question_text', '').strip()
        option_texts = [
            request.POST.get(f'option_{i}', '').strip()
            for i in range(1, 5)
        ]
        correct_option = request.POST.get('correct_option', '')

        errors = []

        try:
            subject = Subject.objects.get(pk=subject_id)
        except (Subject.DoesNotExist, ValueError, TypeError):
            subject = None
            errors.append('Please select a valid subject.')

        if not question_text:
            errors.append('Please enter the question.')

        if any(not text for text in option_texts):
            errors.append('Please fill in all four options.')

        if correct_option not in {'1', '2', '3', '4'}:
            errors.append('Please select exactly one correct option.')

        if not errors:
            with transaction.atomic():
                question.subject = subject
                question.question_text = question_text
                question.save()

                for index, option_text in enumerate(option_texts, start=1):
                    if index <= len(options):
                        option = options[index - 1]
                        option.option_text = option_text
                        option.is_answer = (str(index) == correct_option)
                        option.save()
                    else:
                        Option.objects.create(
                            question=question,
                            option_text=option_text,
                            is_answer=(str(index) == correct_option)
                        )

                for extra_option in options[4:]:
                    extra_option.delete()

            messages.success(request, 'Question updated successfully!')
            next_url = request.POST.get('next')
            if next_url and next_url.startswith('/'):
                return redirect(next_url)
            return redirect('question_bank')

        for error in errors:
            messages.error(request, error)
        next_url = request.POST.get('next')
        if next_url and next_url.startswith('/'):
            return redirect(next_url)
        return redirect('question_bank')

    return render(request, 'reports/edit_question.html', {
        'question': question,
        'subjects': subjects,
        'options': options,
        'option_values': [
            request.POST.get(f'option_{i}', options[i - 1].option_text)
            if i <= len(options) else ''
            for i in range(1, 5)
        ],
        'correct_option': (
            request.POST.get('correct_option')
            or next(
                (
                    str(i)
                    for i, option in enumerate(options, start=1)
                    if option.is_answer
                ),
                ''
            )
        ),
    })




@login_required
def subject_list(request):
    if not request.user.is_staff:
        messages.error(request, "Only administrators can manage subjects.")
        return redirect('home')

    search_query = request.GET.get('search', '').strip()

    subjects = Subject.objects.all().order_by('name')

    if search_query:
        subjects = subjects.filter(name__icontains=search_query)

    paginator = Paginator(subjects, 5)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    return render(request, 'reports/subject_list.html', {
        'subjects': page_obj,
        'page_obj': page_obj,
        'search_query': search_query,
    })


@login_required
def subject_create(request):
    if not request.user.is_staff:
        messages.error(request, "Only administrators can manage subjects.")
        return redirect('home')

    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        description = request.POST.get('description', '').strip()

        if not name:
            messages.error(request, "Subject name is required.")
            return redirect('subject_list')
        elif Subject.objects.filter(name__iexact=name).exists():
            messages.error(request, "This subject already exists.")
            return redirect('subject_list')
        else:
            Subject.objects.create(
                name=name,
                description=description,
            )
            messages.success(request, "Subject created successfully.")
            return redirect('subject_list')

    return render(request, 'reports/subject_form.html', {
        'page_title': 'Add Subject',
    })


@login_required
def subject_update(request, subject_id):
    if not request.user.is_staff:
        messages.error(request, "Only administrators can manage subjects.")
        return redirect('home')

    subject = get_object_or_404(Subject, pk=subject_id)

    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        description = request.POST.get('description', '').strip()

        if not name:
            messages.error(request, "Subject name is required.")
            return redirect('subject_list')
        elif Subject.objects.filter(
            name__iexact=name
        ).exclude(pk=subject.pk).exists():
            messages.error(request, "Another subject already uses this name.")
            return redirect('subject_list')
        else:
            subject.name = name
            subject.description = description
            subject.save()
            messages.success(request, "Subject updated successfully.")
            return redirect('subject_list')

    return render(request, 'reports/subject_form.html', {
        'subject': subject,
        'page_title': 'Update Subject',
    })


@login_required
def subject_delete(request, subject_id):
    if not request.user.is_staff:
        messages.error(request, "Only administrators can manage subjects.")
        return redirect('home')

    subject = get_object_or_404(Subject, pk=subject_id)

    if request.method == 'POST':
        subject.delete()
        messages.success(request, "Subject deleted successfully.")
        return redirect('subject_list')

    return render(request, 'reports/subject_confirm_delete.html', {
        'subject': subject,
    })



def password_reset_request(request):
    
    if request.method == 'POST':
        email = request.POST.get('email', '').strip()
        user = User.objects.filter(email__iexact=email).first()

        if user:
            otp = f"{random.randint(100000, 999999)}"
            expiry = time.time() + 120  

            request.session['pw_reset_user_id'] = user.id
            request.session['pw_reset_email'] = user.email
            request.session['pw_reset_otp'] = otp
            request.session['pw_reset_expiry'] = expiry
            request.session['pw_reset_verified'] = False

            student_profile = getattr(user, 'student_profile', None)
            if student_profile:
                StudentOTP.objects.create(
                    student=student_profile,
                    otp=otp,
                    expires_at=timezone.now() + timedelta(seconds=120),
                    is_used=False
                )

            try:
                send_mail(
                    subject='Quizopedia - Password Reset OTP',
                    message=(
                        f'Hello {user.username},\n\n'
                        'A request was made to reset your Quizopedia account password.\n\n'
                        f'Your One-Time Password (OTP) is:\n\n'
                        f'    {otp}\n\n'
                        'This OTP is valid for 2 minutes. Please enter this code promptly.\n\n'
                        'If you did not request this, please ignore this email.\n\n'
                        'Best regards,\n'
                        'The Quizopedia Team'
                    ),
                    from_email=settings.DEFAULT_FROM_EMAIL,
                    recipient_list=[user.email],
                    fail_silently=False,
                )
                request.session['pw_reset_resend_after'] = time.time() + OTP_RESEND_COOLDOWN
                return redirect('password_reset_verify_otp')
            except Exception as e:
                messages.error(request, 'Unable to send email at this moment. Please try again.')
        else:
            messages.error(request, 'No registered user was found with that email address.')

    return render(request, 'reports/password_reset.html')



def password_reset_verify_otp(request):
    email = request.session.get('pw_reset_email')
    otp = request.session.get('pw_reset_otp')
    expiry = request.session.get('pw_reset_expiry', 0)

    if not email or not otp:
        return redirect('password_reset')
    now = time.time()
    remaining_seconds = max(0, int(expiry - now))
    is_expired = remaining_seconds <= 0

    if request.method == 'POST':
        entered_otp = request.POST.get('otp', '').strip()
        if now > expiry:
            is_expired = True
            remaining_seconds = 0
            messages.error(
                request,
                'Your OTP has expired! Please click "Resend OTP" below to receive a new code.'
            )
        elif entered_otp != str(otp):
            messages.error(
                request,
                'Invalid OTP code. Please check your email and try again.'
            )
        else:
            request.session['pw_reset_verified'] = True
            user_id = request.session.get('pw_reset_user_id')
            if user_id:
                u = User.objects.filter(id=user_id).first()
                if u and hasattr(u, 'student_profile'):
                    StudentOTP.objects.filter(student=u.student_profile, otp=entered_otp, is_used=False).update(is_used=True)
            return redirect('password_reset_new_password')
        
    resend_seconds = max(
        0,
        int(
            request.session.get('pw_reset_resend_after', 0)
            - time.time()
        )
    )
    return render(
        request,
        'reports/password_reset_verify_otp.html',
        {
            'email': email,
            'remaining_seconds': remaining_seconds,
            'is_expired': is_expired,
            'resend_seconds': resend_seconds,
        }
    )

def password_reset_resend_otp(request):
    
    if request.method != 'POST':
        return redirect('password_reset_verify_otp')

    email = request.session.get('pw_reset_email')
    user_id = request.session.get('pw_reset_user_id')
    
    if not email or not user_id:
        return redirect('password_reset')

    user = User.objects.filter(id=user_id, email__iexact=email).first()
    if not user:
        return redirect('password_reset')
    now = time.time()
    resend_after = request.session.get('pw_reset_resend_after', 0)
    remaining = int(resend_after - now)
    if remaining > 0:
        messages.warning(
            request,
            f'Please wait {remaining} seconds before requesting another OTP.'
        )
        return redirect('password_reset_verify_otp')

    new_otp = f"{random.randint(100000, 999999)}"

    try:
        send_mail(
            subject='Quizopedia - New Password Reset OTP',
            message=(
                f'Hello {user.username},\n\n'
                'Here is your new OTP for resetting your Quizopedia password:\n\n'
                f'    {new_otp}\n\n'
                'This OTP is valid for 2 minutes.\n\n'
                'Best regards,\n'
                'The Quizopedia Team'
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[user.email],
            fail_silently=False,
        )

        now = time.time()
        request.session['pw_reset_otp'] = new_otp
        request.session['pw_reset_expiry'] = now + 120
        request.session['pw_reset_resend_after'] = now + OTP_RESEND_COOLDOWN
        request.session['pw_reset_verified'] = False

        student_profile = getattr(user, 'student_profile', None)
        if student_profile:
            StudentOTP.objects.create(
                student=student_profile,
                otp=new_otp,
                expires_at=timezone.now() + timedelta(seconds=120),
                is_used=False
            )

        messages.success(request, f'A new OTP has been sent to {email}.')

    except Exception:
        messages.error(
            request,
            'Failed to send new OTP. Please try again later.'
        )

    return redirect('password_reset_verify_otp')


def password_reset_new_password(request):
    
    user_id = request.session.get('pw_reset_user_id')
    verified = request.session.get('pw_reset_verified')

    if not user_id or not verified:
        return redirect('password_reset')

    user = get_object_or_404(User, id=user_id)

    if request.method == 'POST':
        p1 = request.POST.get('password', '')
        p2 = request.POST.get('confirm_password', '')

        if not p1 or not p2:
            messages.error(request, 'Please provide both password fields.')
        elif p1 != p2:
            messages.error(request, 'Passwords do not match.')
        elif len(p1) < 4:
            messages.error(request, 'Password must be at least 4 characters.')
        else:
            user.set_password(p1)
            user.save()

            for key in [
                'pw_reset_user_id',
                'pw_reset_email',
                'pw_reset_otp',
                'pw_reset_expiry',
                'pw_reset_verified',
                'pw_reset_resend_after',
            ]:
                request.session.pop(key, None)

            return redirect('password_reset_complete')

    return render(request, 'reports/password_reset_new_password.html')


def password_reset_complete(request):
    
    return render(request, 'reports/password_reset_complete.html')

def admin_login(request):
    """Explicit login view for administrators."""
    if request.user.is_authenticated:
        if request.user.is_staff:
            return redirect('dashboard')
        return redirect('profile')
    return user_login(request, is_admin=True)


def user_login(request, is_admin=False):
   
    if request.user.is_authenticated:
        if request.user.is_staff:
            return redirect('dashboard')
        return redirect('profile')

    next_url = request.POST.get('next') or request.GET.get('next') or ''
    is_admin_mode = (
        is_admin or
        request.GET.get('role') == 'admin' or
        request.POST.get('role') == 'admin' or
        'dashboard' in next_url or
        'admin' in next_url or
        request.path == '/admin-login/'
    )

    if request.method == 'POST':
        post_data = request.POST.copy()
        raw_username = post_data.get('username', '').strip()
        matching_user = User.objects.filter(username__iexact=raw_username).first() or User.objects.filter(email__iexact=raw_username).first()
        if matching_user:
            post_data['username'] = matching_user.username

        form = AuthenticationForm(request, data=post_data)
        if form.is_valid():
            user = form.get_user()

            if user.is_staff:
        
                auth_login(request, user)
                if next_url:
                    return redirect(next_url)
                return redirect('dashboard')
            else:
                if is_admin_mode:
                    messages.error(
                        request,
                        'This account does not have administrator privileges. Please use Student Login.'
                    )
                    return render(request, 'reports/login.html', {
                        'form': form,
                        'next': next_url,
                        'is_admin_mode': is_admin_mode,
                    })

                auth_login(request, user)
                if next_url:
                    return redirect(next_url)
                return redirect('home')
    else:
        form = AuthenticationForm(request)

    return render(request, 'reports/login.html', {
        'form': form,
        'next': next_url,
        'is_admin_mode': is_admin_mode,
    })



def student_login_verify_otp(request):

    user_id = request.session.get('student_login_user_id')
    email = request.session.get('student_login_email')
    otp = request.session.get('student_login_otp')
    expiry = request.session.get('student_login_expiry', 0)

    if not user_id or not otp or not email:
        return redirect('login')

    now = time.time()
    remaining_seconds = max(0, int(expiry - now))
    is_expired = remaining_seconds <= 0

    if request.method == 'POST':
        entered_otp = request.POST.get('otp', '').strip()

        if now > expiry:
            is_expired = True
            remaining_seconds = 0
            messages.error(
                request,
                'Your OTP has expired! Please click "Resend OTP" below to receive a new code.'
            )
        elif entered_otp != str(otp):
            messages.error(
                request,
                'Invalid OTP code. Please check your email and try again.'
            )
        else:
            user = get_object_or_404(User, id=user_id)
            auth_login(request, user)
            student_profile = getattr(user, 'student_profile', None)
            if student_profile:
                StudentOTP.objects.filter(student=student_profile, otp=entered_otp, is_used=False).update(is_used=True)
            next_url = request.session.get('student_login_next')
            for key in [
                'student_login_user_id',
                'student_login_email',
                'student_login_otp',
                'student_login_expiry',
                'student_login_next',
                'student_login_resend_after',
            ]:
                request.session.pop(key, None)
            if next_url:
                return redirect(next_url)
            return redirect('profile')

    resend_seconds = max(
        0,
        int(
            request.session.get('student_login_resend_after', 0)
            - time.time()
        )
    )

    return render(
        request,
        'reports/student_login_verify_otp.html',
        {
            'email': email,
            'remaining_seconds': remaining_seconds,
            'is_expired': is_expired,
            'resend_seconds': resend_seconds,
        }
    )



def student_login_resend_otp(request):
    
    if request.method != 'POST':
        return redirect('student_login_verify_otp')

    user_id = request.session.get('student_login_user_id')
    email = request.session.get('student_login_email')

    if not user_id or not email:
        return redirect('login')

    user = User.objects.filter(
        id=user_id,
        email__iexact=email
    ).first()
    if not user:
        return redirect('login')

    now = time.time()
    resend_after = request.session.get('student_login_resend_after', 0)
    remaining = int(resend_after - now)

    if remaining > 0:
        messages.warning(
            request,
            f'Please wait {remaining} seconds before requesting another OTP.'
        )
        return redirect('student_login_verify_otp')

    new_otp = f"{random.randint(100000, 999999)}"

    try:
        send_mail(
            subject='Quizopedia - New Student Login OTP',
            message=(
                f'Hello {user.username},\n\n'
                'Here is your new OTP for signing into Quizopedia:\n\n'
                f'    {new_otp}\n\n'
                'This OTP is valid for 2 minutes.\n\n'
                'Best regards,\n'
                'The Quizopedia Team'
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[email],
            fail_silently=False,
        )

        now = time.time()
        request.session['student_login_otp'] = new_otp
        request.session['student_login_expiry'] = now + 120
        request.session['student_login_resend_after'] = now + OTP_RESEND_COOLDOWN

        student_profile = getattr(user, 'student_profile', None)
        if student_profile:
            StudentOTP.objects.create(
                student=student_profile,
                otp=new_otp,
                expires_at=timezone.now() + timedelta(seconds=120),
                is_used=False
            )

        messages.success(request, f'A new login OTP has been sent to {email}.')

    except Exception:
        messages.error(
            request,
            'Failed to send new OTP. Please try again later.'
        )

    return redirect('student_login_verify_otp')



def user_logout(request):
    
    auth_logout(request)
    return redirect('home')

@login_required
def delete_question(request, question_id):
    if not request.user.is_staff:
        return redirect('home')

    if request.method != 'POST':
        return redirect('question_bank')

    question = get_object_or_404(Question, pk=question_id)
    question.delete()

    messages.success(
        request,
        'Question and its options deleted successfully!'
    )
    next_url = request.POST.get('next')
    if next_url and next_url.startswith('/'):
        return redirect(next_url)
    return redirect('question_bank')

def _handle_public_inquiry(
    request, template_name, redirect_name, subject_prefix='', extra_context=None,
    model_cls=Contact, email_fn=send_contact_submission_emails
):
    """Shared handler for Contact Us, Report an Issue, and Feedback submissions."""
    if request.user.is_authenticated and request.user.is_staff:
        return redirect('dashboard')

    is_authenticated_student = request.user.is_authenticated
    student = None
    sender_name = ''
    sender_email = ''

    if is_authenticated_student:
        student = getattr(request.user, 'student_profile', None)
        if not student:
            student, _ = Student.objects.get_or_create(
                user=request.user,
                defaults={
                    'name': request.user.get_full_name() or request.user.username,
                    'email': request.user.email or '',
                    'phone': '',
                    'approval_status': 'approved',
                }
            )

        sender_name = (
            (student.name if student and student.name else '')
            or request.user.get_full_name()
            or request.user.username
        )
        sender_email = (
            (student.email if student and student.email else '')
            or request.user.email
            or ''
        )

    if request.method == 'POST':
        if is_authenticated_student:
            submit_name = sender_name
            submit_email = sender_email
        else:
            submit_name = request.POST.get('name', '').strip()
            submit_email = request.POST.get('email', '').strip()

        raw_subject = request.POST.get('subject', '').strip()
        message_text = request.POST.get('message', '').strip()

        errors = []
        if not submit_name:
            errors.append('Please enter your name.')
        if not submit_email:
            errors.append('Please enter your email address.')
        else:
            try:
                validate_email(submit_email)
            except ValidationError:
                errors.append('Please enter a valid email address.')
        if not raw_subject or not message_text:
            errors.append('Please enter both a subject and a message.')

        if errors:
            for err in errors:
                messages.error(request, err)
            next_anchor = request.POST.get('next_url', '').strip()
            if next_anchor and next_anchor.startswith('/'):
                return redirect(next_anchor)
        else:
            final_subject = f"{subject_prefix}{raw_subject}" if subject_prefix else raw_subject
            record = model_cls.objects.create(
                sender=request.user if is_authenticated_student else None,
                name=submit_name,
                email=submit_email,
                subject=final_subject[:200],
                message=message_text,
            )

            email_fn(record, request)

            messages.success(request, 'Your submission has been received successfully!')
            next_anchor = request.POST.get('next_url', '').strip()
            if next_anchor and next_anchor.startswith('/'):
                return redirect(next_anchor)
            return redirect(redirect_name)

    ctx = {
        'student': student,
        'sender_name': sender_name,
        'sender_email': sender_email,
        'form': ContactForm(),
    }
    if extra_context:
        ctx.update(extra_context)
    return render(request, template_name, ctx)


def contact_us(request):
    return _handle_public_inquiry(
        request,
        template_name='reports/contact_us.html',
        redirect_name='contact_us',
    )


def report_issue(request):
    return _handle_public_inquiry(
        request,
        template_name='reports/support_form.html',
        redirect_name='report_issue',
        subject_prefix='[Issue Report] ',
        extra_context={
            'page_title': 'Report an Issue',
            'page_subtitle': 'Found a bug, broken link, or unexpected error? Share the details below so our administrators can resolve it quickly.',
            'subject_label': 'Issue Summary',
            'subject_placeholder': 'e.g., Question option not loading on Science quiz',
            'message_label': 'Steps & Details',
            'message_placeholder': 'Describe what happened, the page URL, and any details that help us reproduce the issue...',
            'submit_label': 'Submit Issue Report',
        },
    )


def feedback(request):
    return _handle_public_inquiry(
        request,
        template_name='reports/support_form.html',
        redirect_name='feedback',
        model_cls=Feedback,
        email_fn=send_feedback_submission_emails,
        extra_context={
            'page_title': 'Share Your Feedback',
            'page_subtitle': 'We appreciate your thoughts on Quizopedia. Tell us what works well or what features would make learning better.',
            'subject_label': 'Feedback Topic',
            'subject_placeholder': 'e.g., Suggestion for Mathematics quiz explanations',
            'message_label': 'Your Feedback',
            'message_placeholder': 'Write your suggestions, comments, or improvement ideas...',
            'submit_label': 'Submit Feedback',
        },
    )


def faqs(request):
    faq_categories = [
        {
            'title': 'ACCOUNT & AUTHENTICATION',
            'items': [
                {
                    'question': 'WHO CAN START AND SUBMIT QUIZZES ON QUIZOPEDIA?',
                    'answer': 'Only logged-in and administrator-approved student accounts can start a quiz, submit answers, or access Test History. Visitors can browse the homepage, explore subjects, read documentation pages, and reach administrators through Contact Us or Feedback.',
                },
                {
                    'question': 'HOW DO I SIGN IN OR RECOVER A FORGOTTEN PASSWORD?',
                    'answer': 'Click Log In in the top navigation bar and sign in using your username or registered email address. If you forget your password, select Forgot Password on the login page to receive a 6-digit OTP on your registered email address and set a new password.',
                },
                {
                    'question': 'WHAT DOES PENDING ACCOUNT APPROVAL MEAN?',
                    'answer': 'When a student account is marked pending or requests a profile update, an administrator reviews and approves the request before quiz access or credential changes take effect. You can contact support via Contact Us if you need assistance.',
                },
            ],
        },
        {
            'title': 'QUIZZES & EVALUATION',
            'items': [
                {
                    'question': 'WHAT HAPPENS IF MY BROWSER REFRESHES DURING A QUIZ?',
                    'answer': 'Every time you select an answer option, Quizopedia saves your choice immediately to your active attempt using the StudentAnswer model. Reloading the quiz page restores all previously selected answers.',
                },
                {
                    'question': 'CAN I SKIP A QUESTION AND SUBMIT AN INCOMPLETE QUIZ?',
                    'answer': 'No. All questions in an assessment are compulsory. Both the browser quiz form and server validation ensure every question has a selected option before grading.',
                },
                {
                    'question': 'HOW ARE SCORES, PERCENTAGES, AND PASS/FAIL DETERMINED?',
                    'answer': 'Each correct answer earns 1 point. Percentage is calculated out of the total questions in that subject quiz, and a score of 50% or higher marks the attempt as Passed.',
                },
                {
                    'question': 'WHERE CAN I VIEW PAST SCORES AND ANSWER REVIEWS?',
                    'answer': 'Immediately after submitting, you see your Quiz Result with full question-by-question Answer Review. All past attempts are also listed on your Test History page with sorting, subject filtering, pagination, and View Result details.',
                },
            ],
        },
        {
            'title': 'PROFILES & SUPPORT',
            'items': [
                {
                    'question': 'HOW DO I UPDATE MY STUDENT PROFILE DETAILS?',
                    'answer': 'Open My Profile and click Edit Profile to submit updates to your name, email, or phone number. Once reviewed by an administrator, you will receive an email notification of the approval or rejection.',
                },
                {
                    'question': 'DO UNAUTHORIZED VISITORS RECEIVE CONFIRMATION WHEN SENDING CONTACT OR FEEDBACK?',
                    'answer': 'Yes. Both visitors and logged-in students can submit messages via Contact Us or Feedback. A confirmation email is sent to your submitted email address, administrators receive an alert, and any admin response is emailed directly back to you.',
                },
            ],
        },
    ]
    support_email = settings.DEFAULT_FROM_EMAIL or 'support@quizopedia.edu'
    return render(request, 'reports/faqs.html', {
        'faq_categories': faq_categories,
        'support_email': support_email,
    })


_STATIC_INFO_PAGES = {
    'about': {
        'breadcrumb': 'About Us',
        'title': 'About Quizopedia',
        'subtitle': 'Quizopedia is an academic quiz and student report card platform built with Django to streamline subject-wise testing, automated grading, and verified student-administrator workflows.',
        'sections': [
            {
                'heading': 'Platform Overview & Mission',
                'paragraphs': [
                    'Quizopedia bridges everyday classroom testing with structured digital assessment. Instead of scattered question sheets and manual score tallying, Quizopedia organizes curriculum content cleanly by academic subject and records every student test attempt in a centralized relational database.',
                    'Our goal is to give students a distraction-free environment to test their understanding across multiple disciplines while giving educators and administrators reliable oversight over curriculum quality, student approvals, and communication.',
                ],
            },
            {
                'heading': 'Academic Subjects & Question Bank Architecture',
                'paragraphs': [
                    'All questions in Quizopedia belong to curated subjects managed through the Admin Suite Subject Management and Question Bank modules. Currently the platform supports six active curriculum domains: Computer Application, English, Hindi, Mathematics, Science, and Social Science.',
                    'Each question is paired with four options where the designated correct answer is marked with strict validation (guaranteeing exactly one verified correct answer per question). Administrators can create, search, filter by subject, paginate, edit via modal popups, or remove questions seamlessly.',
                ],
            },
            {
                'heading': 'Automated Quiz Execution & Report Card Generation',
                'points': [
                    'Authorized Attempt Tracking: Each time an approved student starts a quiz, Quizopedia creates an active TestAttempt linked to their Student profile and selected Subject.',
                    'Real-Time Auto-Save: Every option selected by a student is stored immediately in StudentAnswer with a database-level uniqueness constraint on (test_attempt, question) to prevent duplicate entries.',
                    'Compulsory Submission Validation: Both browser validation and atomic backend checks confirm all questions are answered before computing scores.',
                    'Instant Evaluation & Answer Review: Upon submission, Quizopedia calculates correct answers, wrong answers, total score, percentage, and pass/fail status (>= 50% passing mark) inside a TestResult record, followed by a complete question-by-question Answer Review.',
                    'Student Test History Dashboard: Students and administrators can inspect chronological test history with subject filter pills, sorting by date, score, or subject, 10-per-page pagination, and detailed View Result modals.',
                ],
            },
            {
                'heading': 'Security, Approvals & Support Workflows',
                'paragraphs': [
                    'Quizopedia protects assessment integrity through role-separated authentication, OTP verification workflows, and administrator approval gates for new profile change requests. Both visitors and logged-in students can connect directly with administrators using Contact Us, Report an Issue, or Feedback, with two-way email alerts tracking every pending and replied inquiry.',
                ],
            },
        ],
    },
    'how_it_works': {
        'breadcrumb': 'How It Works',
        'title': 'How Quizopedia Works',
        'subtitle': 'A complete technical and user walkthrough of how students move from subject selection to verified scores and test history on Quizopedia.',
        'sections': [
            {
                'heading': '1. Account Verification & Subject Selection',
                'paragraphs': [
                    'Public visitors can explore available subjects on the Quizopedia homepage, review curriculum descriptions, and see active question counts. To prevent unauthorized test submissions, starting any quiz requires logging in with an approved student account.',
                    'Once authenticated, students click Start Quiz on any subject card with available questions to launch a dedicated TestAttempt session.',
                ],
            },
            {
                'heading': '2. Interactive Quiz Interface with Auto-Save',
                'paragraphs': [
                    'Quizopedia loads all questions for the selected subject alongside their four ordered multiple-choice options. As a student selects answers, a live completion progress bar updates at the top of the quiz and an asynchronous save request persists the StudentAnswer immediately in the database.',
                    'If the browser refreshes mid-quiz, previously saved choices are automatically restored so progress is never lost.',
                ],
            },
            {
                'heading': '3. Compulsory Completeness Check & Atomic Submission',
                'paragraphs': [
                    'All questions in a Quizopedia assessment are compulsory. Before submitting, client-side validation highlights any remaining unanswered questions. When Submit Quiz is pressed, the server verifies every question inside an atomic database transaction, computes final scores, marks TestAttempt as completed, and prevents duplicate re-submission.',
                ],
            },
            {
                'heading': '4. Evaluation Scoring, Answer Review & Test History',
                'points': [
                    'Scoring Formula: Each correctly answered question awards 1.0 point; total percentage is calculated as (correct_answers / total_questions) * 100.',
                    'Pass Criteria: Scores of 50.0% or above are recorded as Passed; scores below 50.0% are recorded as Failed.',
                    'Answer Review: Immediately after submitting, students view every question with their chosen option compared against the verified correct answer.',
                    'Test History Dashboard: Every completed quiz feeds directly into the student Test History dashboard with subject filtering, multi-column sorting, pagination, and View Result modals.',
                ],
            },
        ],
    },
    'faqs': {
        'breadcrumb': 'FAQs',
        'title': 'Frequently Asked Questions',
        'subtitle': 'Detailed answers covering student authorization, OTP authentication, quiz auto-saving, evaluation rules, profile approvals, and support channels.',
        'sections': [
            {
                'heading': 'Who is allowed to start and submit quizzes?',
                'paragraphs': [
                    'Only authenticated users linked to an approved Student profile (with administrator approval status set to Approved) can start a quiz, submit answers, or view Test History. Unauthenticated visitors who click Start Quiz are automatically directed to the Login page.',
                ],
            },
            {
                'heading': 'What happens if I refresh the page or lose connection during a quiz?',
                'paragraphs': [
                    'Every radio option selection triggers an immediate background save to the StudentAnswer model for your active TestAttempt. When you reload the quiz attempt URL, Quizopedia restores your previously checked options automatically.',
                ],
            },
            {
                'heading': 'Can I skip questions or submit an incomplete quiz?',
                'paragraphs': [
                    'No. All questions are compulsory across Quizopedia assessments. Clicking Submit Quiz with unanswered questions highlights the missing items on screen and blocks submission on both client and server until every question has a selected option.',
                ],
            },
            {
                'heading': 'How are quiz scores and pass/fail status calculated?',
                'points': [
                    'Each correct option adds 1 point to your score.',
                    'Percentage is computed out of total subject questions.',
                    'A percentage of 50% or greater marks the TestResult as Passed; below 50% marks it as Failed.',
                ],
            },
            {
                'heading': 'How do student profile updates and email OTP resets work?',
                'paragraphs': [
                    'When a student submits a profile update from My Profile, Quizopedia creates a PendingProfileUpdate request reviewed by administrators on the Pending Approvals panel. Password resets and login verifications generate time-limited 6-digit OTPs via Gmail SMTP with built-in resend cooldown protection.',
                ],
            },
            {
                'heading': 'Can visitors contact administrators without logging in?',
                'paragraphs': [
                    'Yes. Even without an active login session, visitors can access Contact Us, Report an Issue, and Feedback pages to send inquiries directly to Quizopedia administrators and receive email confirmation.',
                ],
            },
        ],
    },
    'help_center': {
        'breadcrumb': 'Help Center',
        'title': 'Help Center & User Guide',
        'subtitle': 'Practical guidance for students, visitors, and platform users on navigating Quizopedia smoothly.',
        'sections': [
            {
                'heading': 'Getting Started & Logging In',
                'points': [
                    'Student Sign-In: Click Log In in the top navigation bar and sign in using your username or registered email address.',
                    'Password Recovery: Use Password Reset from the login screen to receive a 6-digit OTP on your registered email and securely update your password.',
                    'Pending Account Access: If your student account is awaiting approval or needs activation help, contact an administrator anytime via Contact Us.',
                ],
            },
            {
                'heading': 'Taking Quizzes & Checking Results',
                'points': [
                    'Browse subjects under the Subjects section on the homepage and click Start Quiz.',
                    'Answer every question on the quiz page—your completion progress bar updates automatically as choices are saved.',
                    'After clicking Submit Quiz, review your Score, Percentage, Evaluation Result, and full Answer Review immediately.',
                    'Open Test History from the navigation bar or My Profile to sort attempts by date/score/subject, filter by subject pills, browse pages, and inspect View Result summaries.',
                ],
            },
            {
                'heading': 'Managing Your Student Profile',
                'paragraphs': [
                    'Authenticated students can open My Profile to check account details and submit profile update requests (name, email, phone). Pending requests appear with live status tracking and can be modified or withdrawn before administrator review.',
                ],
            },
            {
                'heading': 'Direct Support Options',
                'paragraphs': [
                    'Use Contact Us for general questions, Report an Issue for technical bugs or broken behavior, and Feedback to share ideas for improving Quizopedia. Logged-in students have their name and email captured automatically.',
                ],
            },
        ],
    },
    'privacy_policy': {
        'breadcrumb': 'Privacy Policy',
        'title': 'Privacy Policy',
        'subtitle': 'How Quizopedia collects, processes, protects, and manages personal and academic records across the platform.',
        'sections': [
            {
                'heading': '1. Information Collected by Quizopedia',
                'points': [
                    'Account & Identity Data: Student name, email address, phone number, Django user credentials, and profile approval status.',
                    'Academic Assessment Records: Subject-wise TestAttempt timestamps (start_time, end_time), individual StudentAnswer selections, and computed TestResult records (score, percentage, correct/wrong counts, pass/fail outcomes).',
                    'Security & Verification Logs: Expiring 6-digit OTP tokens (StudentOTP) used solely for login and password reset verification.',
                    'Support & Communication Logs: Messages submitted through Contact Us, Report an Issue, and Feedback, including optional administrator replies.',
                ],
            },
            {
                'heading': '2. How Your Data Is Used',
                'paragraphs': [
                    'Data stored in Quizopedia is strictly used to operate the educational testing platform: authenticating authorized users, delivering subject-wise quizzes, grading submitted attempts accurately, displaying personal Test History dashboards, reviewing pending profile updates, and responding to user support inquiries via email.',
                ],
            },
            {
                'heading': '3. Data Isolation & Role-Based Access Control',
                'paragraphs': [
                    'Every student view—including active quiz attempts, completed quiz results, Answer Review, profile updates, and Test History—enforces strict server-side ownership checks. Logged-in students can only view and modify their own data. Administrative dashboards, question banks, approval queues, and contact message management are isolated exclusively to staff accounts.',
                ],
            },
            {
                'heading': '4. Inquiries Regarding Student Records',
                'paragraphs': [
                    'If you notice inaccurate account details or wish to request record corrections, submit an update from My Profile or contact an administrator directly via Contact Us.',
                ],
            },
        ],
    },
    'terms_conditions': {
        'breadcrumb': 'Terms & Conditions',
        'title': 'Terms & Conditions',
        'subtitle': 'Platform rules, academic conduct standards, and usage terms governing Quizopedia.',
        'sections': [
            {
                'heading': '1. Authorized Use & Eligibility',
                'paragraphs': [
                    'Access to assessments, profile tools, and Test History dashboards is restricted to authorized student accounts approved by Quizopedia administrators. Public visitors may browse the homepage, review documentation pages, and contact administrators without logging in.',
                ],
            },
            {
                'heading': '2. Academic Integrity & Quiz Rules',
                'points': [
                    'Students must complete quizzes independently using their own authenticated account.',
                    'All questions within an attempt are compulsory and must be answered honestly prior to submission.',
                    'Once a TestAttempt is submitted and evaluated, answers and scores are permanently locked in TestResult to preserve report card integrity.',
                    'Users must not attempt to bypass authentication checks, inspect other students’ attempt URLs, or manipulate quiz submissions.',
                ],
            },
            {
                'heading': '3. Content & Platform Administration',
                'paragraphs': [
                    'All curriculum subjects, quiz questions, answer keys, and approval statuses are maintained by authorized administrators. Administrators reserve the right to update question banks, review profile modification requests, and moderate support communications.',
                ],
            },
            {
                'heading': '4. Reporting Issues & Policy Updates',
                'paragraphs': [
                    'If you encounter technical discrepancies, inaccurate quiz options, or platform bugs, please notify the team promptly using Report an Issue or Contact Us. Quizopedia may update these terms as new academic features are introduced.',
                ],
            },
        ],
    },
}


def info_page(request, page_key):
    page = _STATIC_INFO_PAGES.get(page_key)
    if not page:
        return redirect('home')
    return render(request, 'reports/info_page.html', {
        'breadcrumb': page['breadcrumb'],
        'page_title': page['title'],
        'page_subtitle': page['subtitle'],
        'sections': page['sections'],
        'page_key': page_key,
    })


@login_required
def student_test_history(request, student_id=None):
    if not request.user.is_staff:
        student = getattr(request.user, 'student_profile', None)
        if not student:
            student, _ = Student.objects.get_or_create(
                user=request.user,
                defaults={
                    'name': request.user.get_full_name() or request.user.username,
                    'email': request.user.email or '',
                    'approval_status': 'approved',
                }
            )
        is_admin_view = False
        all_students = []
    else:
        is_admin_view = True
        student = None
        if student_id:
            student = get_object_or_404(Student, pk=student_id)
        elif request.GET.get('student_id'):
            try:
                student = Student.objects.get(pk=int(request.GET.get('student_id')))
            except (ValueError, Student.DoesNotExist):
                student = None

        if not student:
            student = Student.objects.filter(test_attempts__isnull=False).distinct().first()
            if not student:
                student = Student.objects.first()

        all_students = Student.objects.all().order_by('name')

    if not student:
        return render(request, 'reports/student_test_history.html', {
            'student': None,
            'all_students': [],
            'attempts': [],
            'all_attempts': [],
            'total_attempts': 0,
            'completed_attempts': 0,
            'passed_count': 0,
            'failed_count': 0,
            'avg_percentage': 0,
            'avg_score': 0,
            'highest_score': 0,
            'highest_percentage': 0,
            'pass_rate': 0,
            'subject_summary': [],
            'attempted_subjects': [],
            'selected_subject_id': None,
            'sort_by': 'date_desc',
            'is_admin_view': is_admin_view,
            'active_page': 'test_history',
        })

    attempts_qs = student.test_attempts.select_related('subject', 'result').all()

    selected_subject_id = request.GET.get('subject')
    if selected_subject_id and selected_subject_id.isdigit():
        filtered_attempts = attempts_qs.filter(subject_id=int(selected_subject_id))
    else:
        filtered_attempts = attempts_qs

    sort_by = request.GET.get('sort', 'date_desc')
    if sort_by == 'date_asc':
        filtered_attempts = filtered_attempts.order_by('start_time')
    elif sort_by == 'score_desc':
        filtered_attempts = filtered_attempts.order_by('-score', '-start_time')
    elif sort_by == 'score_asc':
        filtered_attempts = filtered_attempts.order_by('score', '-start_time')
    elif sort_by == 'subject_asc':
        filtered_attempts = filtered_attempts.order_by('subject__name', '-start_time')
    elif sort_by == 'subject_desc':
        filtered_attempts = filtered_attempts.order_by('-subject__name', '-start_time')
    else:
        sort_by = 'date_desc'
        filtered_attempts = filtered_attempts.order_by('-start_time')

    total_attempts = attempts_qs.count()
    completed_attempts = attempts_qs.filter(is_completed=True).count()

    results_list = []
    for att in attempts_qs:
        res = getattr(att, 'result', None)
        if res:
            results_list.append(res)

    results_count = len(results_list)
    passed_count = sum(1 for r in results_list if r.passed)
    failed_count = sum(1 for r in results_list if not r.passed)
    avg_percentage = round(sum(r.percentage for r in results_list) / results_count, 1) if results_count else 0.0
    avg_score = round(sum(r.score for r in results_list) / results_count, 1) if results_count else 0.0
    highest_score = max((r.score for r in results_list), default=0.0)
    highest_percentage = max((r.percentage for r in results_list), default=0.0)
    pass_rate = round((passed_count / results_count) * 100, 1) if results_count else 0.0

    attempted_subject_ids = attempts_qs.values_list('subject_id', flat=True).distinct()
    attempted_subjects = Subject.objects.filter(id__in=attempted_subject_ids).order_by('name')

    subject_summary = []
    for subj in attempted_subjects:
        subj_attempts = [a for a in attempts_qs if a.subject_id == subj.id]
        subj_results = [a.result for a in subj_attempts if hasattr(a, 'result') and a.result]
        subj_total = len(subj_attempts)
        subj_passed = sum(1 for r in subj_results if r.passed)
        subj_failed = sum(1 for r in subj_results if not r.passed)
        subj_avg_pct = round(sum(r.percentage for r in subj_results) / len(subj_results), 1) if subj_results else 0.0
        subj_avg_score = round(sum(r.score for r in subj_results) / len(subj_results), 1) if subj_results else 0.0
        subj_high_score = max((r.score for r in subj_results), default=0.0)

        subject_summary.append({
            'subject': subj,
            'total_attempts': subj_total,
            'passed_count': subj_passed,
            'failed_count': subj_failed,
            'avg_percentage': subj_avg_pct,
            'avg_score': subj_avg_score,
            'highest_score': subj_high_score,
            'attempts': subj_attempts,
        })

    paginator = Paginator(filtered_attempts, 10)
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)

    try:
        elided_page_range = paginator.get_elided_page_range(
            page_obj.number, on_each_side=1, on_ends=1
        )
    except Exception:
        elided_page_range = paginator.page_range

    context = {
        'student': student,
        'all_students': all_students,
        'page_obj': page_obj,
        'paginator': paginator,
        'elided_page_range': elided_page_range,
        'attempts': page_obj,
        'all_attempts': attempts_qs,
        'total_attempts': total_attempts,
        'completed_attempts': completed_attempts,
        'passed_count': passed_count,
        'failed_count': failed_count,
        'avg_percentage': avg_percentage,
        'avg_score': avg_score,
        'highest_score': highest_score,
        'highest_percentage': highest_percentage,
        'pass_rate': pass_rate,
        'subject_summary': subject_summary,
        'attempted_subjects': attempted_subjects,
        'selected_subject_id': int(selected_subject_id) if (selected_subject_id and selected_subject_id.isdigit()) else None,
        'sort_by': sort_by,
        'is_admin_view': is_admin_view,
        'active_page': 'test_history',
    }
    return render(request, 'reports/student_test_history.html', context)


@login_required
def test_attempt_detail(request, attempt_id):
    attempt = get_object_or_404(TestAttempt.objects.select_related('student', 'subject', 'result'), pk=attempt_id)
    if not request.user.is_staff:
        student = getattr(request.user, 'student_profile', None)
        if not student or attempt.student_id != student.id:
            return JsonResponse({'error': 'Permission denied'}, status=403)

    res = getattr(attempt, 'result', None)
    return JsonResponse({
        'id': attempt.id,
        'student_name': attempt.student.name,
        'student_email': attempt.student.email,
        'subject': attempt.subject.name,
        'date': attempt.start_time.strftime('%d %b %Y, %I:%M %p') if attempt.start_time else '',
        'score': attempt.score,
        'total_questions': res.total_questions if res else attempt.total_questions,
        'correct_answers': res.correct_answers if res else 0,
        'wrong_answers': res.wrong_answers if res else 0,
        'percentage': res.percentage if res else attempt.score,
        'passed': res.passed if res else (attempt.score >= 3.0),
        'is_completed': attempt.is_completed,
    })


def _get_authorized_student(user):
    if not user.is_authenticated or user.is_staff:
        return None
    student = getattr(user, 'student_profile', None)
    if not student or student.approval_status != 'approved':
        return None
    return student


@login_required
def start_quiz(request, subject_id):
    subject = get_object_or_404(Subject, pk=subject_id)

    if request.user.is_staff:
        messages.error(request, "Administrators cannot take student quizzes.")
        return redirect('home')

    student = getattr(request.user, 'student_profile', None)
    if not student:
        messages.error(request, "Quiz access is restricted to authorized students only.")
        return redirect('home')

    if student.approval_status != 'approved':
        messages.error(request, "Your student account is awaiting approval. You cannot take quizzes yet.")
        return redirect('home')

    questions = Question.objects.filter(subject=subject).order_by('id')

    total_questions = questions.count()

    if total_questions == 0:
        messages.warning(request,"No questions are available for this subject.")
        return redirect('home')

    attempt = TestAttempt.objects.create(student=student,subject=subject,total_questions=total_questions)
    return redirect('take_quiz', attempt_id=attempt.id)

@login_required
def take_quiz(request, attempt_id):
    attempt = get_object_or_404(
        TestAttempt.objects.select_related('subject', 'student'),
        pk=attempt_id
    )

    student = _get_authorized_student(request.user)
    if not student or attempt.student_id != student.id:
        messages.error(request, "You do not have permission to access this quiz attempt.")
        return redirect('home')

    if attempt.is_completed or hasattr(attempt, 'result'):
        return redirect('quiz_result', attempt_id=attempt.id)

    questions = list(
        Question.objects.filter(subject=attempt.subject)
        .prefetch_related(Prefetch('options', queryset=Option.objects.order_by('id')))
        .order_by('id')
    )

    if request.method == 'POST':
        action = request.POST.get('action', 'submit_quiz')

        if action == 'save_answer':
            q_id = request.POST.get('question_id')
            opt_id = request.POST.get('option_id')
            question = get_object_or_404(Question, pk=q_id, subject=attempt.subject)
            selected_option = None
            if opt_id:
                selected_option = Option.objects.filter(pk=opt_id, question=question).first()

            StudentAnswer.objects.update_or_create(
                test_attempt=attempt,
                question=question,
                defaults={'selected_option': selected_option},
            )
            return JsonResponse({
                'status': 'ok',
                'question_id': question.id,
                'selected_option_id': selected_option.id if selected_option else None,
            })

        missing_questions = []
        parsed_answers = {}
        for idx, question in enumerate(questions, start=1):
            raw_opt_id = request.POST.get(f'question_{question.id}')
            selected_option = None
            if raw_opt_id and str(raw_opt_id).isdigit():
                selected_option = Option.objects.filter(
                    pk=int(raw_opt_id),
                    question=question
                ).first()

            if selected_option is None:
                missing_questions.append(idx)
            else:
                parsed_answers[question.id] = selected_option
                StudentAnswer.objects.update_or_create(
                    test_attempt=attempt,
                    question=question,
                    defaults={'selected_option': selected_option},
                )

        if missing_questions:
            remaining_str = ', '.join(f'Question {n}' for n in missing_questions)
            messages.error(
                request,
                f"All questions are compulsory. Please answer: {remaining_str}."
            )
            return redirect('take_quiz', attempt_id=attempt.id)

        with transaction.atomic():
            locked_attempt = TestAttempt.objects.select_for_update().get(pk=attempt.id)
            if locked_attempt.is_completed or hasattr(locked_attempt, 'result'):
                return redirect('quiz_result', attempt_id=locked_attempt.id)

            correct_answers = 0
            total_questions = len(questions)

            for question in questions:
                selected_option = parsed_answers[question.id]
                StudentAnswer.objects.update_or_create(
                    test_attempt=locked_attempt,
                    question=question,
                    defaults={'selected_option': selected_option},
                )

                if selected_option and selected_option.is_answer:
                    correct_answers += 1

            wrong_answers = max(total_questions - correct_answers, 0)
            score = float(correct_answers)
            percentage = round((correct_answers / total_questions) * 100, 2) if total_questions > 0 else 0.0
            passed = percentage >= 50.0

            locked_attempt.end_time = timezone.now()
            locked_attempt.is_completed = True
            locked_attempt.status = 'completed'
            locked_attempt.total_questions = total_questions
            locked_attempt.score = score
            locked_attempt.save()

            TestResult.objects.update_or_create(
                test_attempt=locked_attempt,
                defaults={
                    'student': student,
                    'subject': locked_attempt.subject,
                    'total_questions': total_questions,
                    'correct_answers': correct_answers,
                    'wrong_answers': wrong_answers,
                    'score': score,
                    'percentage': percentage,
                    'passed': passed,
                },
            )

        messages.success(request, f"Quiz submitted! You scored {score} out of {total_questions} ({percentage}%).")
        return redirect('quiz_result', attempt_id=attempt.id)

    saved_answers = {
        ans.question_id: ans.selected_option_id
        for ans in StudentAnswer.objects.filter(test_attempt=attempt)
    }
    for q in questions:
        q.saved_option_id = saved_answers.get(q.id)

    return render(request, 'reports/take_quiz.html', {
        'attempt': attempt,
        'subject': attempt.subject,
        'student': student,
        'questions': questions,
        'total_questions': len(questions),
        'saved_answers': saved_answers,
    })

@login_required
def quiz_result(request, attempt_id):
    attempt = get_object_or_404(
        TestAttempt.objects.select_related('subject', 'student', 'result'),
        pk=attempt_id
    )

    if not request.user.is_staff:
        student = _get_authorized_student(request.user)
        if not student or attempt.student_id != student.id:
            messages.error(request, "You do not have permission to view this quiz result.")
            return redirect('home')

    if not attempt.is_completed:
        return redirect('take_quiz', attempt_id=attempt.id)

    result = getattr(attempt, 'result', None)
    answers_map = {
        ans.question_id: ans
        for ans in StudentAnswer.objects.filter(test_attempt=attempt).select_related('selected_option', 'question')
    }
    questions = (
        Question.objects.filter(subject=attempt.subject)
        .prefetch_related(Prefetch('options', queryset=Option.objects.order_by('id')))
        .order_by('id')
    )

    question_review = []
    for index, q in enumerate(questions, start=1):
        ans = answers_map.get(q.id)
        selected_option = ans.selected_option if ans else None
        correct_option = next((opt for opt in q.options.all() if opt.is_answer), None)
        is_correct = bool(selected_option and selected_option.is_answer)
        question_review.append({
            'number': index,
            'question': q,
            'options': list(q.options.all()),
            'selected_option': selected_option,
            'correct_option': correct_option,
            'is_correct': is_correct,
        })

    return render(request, 'reports/quiz_result.html', {
        'attempt': attempt,
        'result': result,
        'subject': attempt.subject,
        'student': attempt.student,
        'question_review': question_review,
    })
