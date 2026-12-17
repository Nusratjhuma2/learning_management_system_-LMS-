from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from accounts.permissions import (
    deny_role_redirect,
    is_admin_user,
    is_course_manager,
    is_instructor_user,
    is_student_user,
)
from courses.models import Course
from courses.services.curriculum import (
    get_student_assignments_overview,
    is_assignment_accessible_by_module,
)
from discussions.models import Notification
from enrollments.services.certificate_service import update_enrollment_progress
from .forms import AssignmentForm, AssignmentSubmissionForm, GradingForm
from .models import Assignment, AssignmentSubmission


@login_required
def assignment_detail(request, pk):
    """View assignment details and submission status."""
    assignment = get_object_or_404(
        Assignment.objects.select_related('course', 'course__instructor', 'module'),
        pk=pk,
    )
    course = assignment.course
    is_instructor = is_course_manager(request.user, course)
    is_enrolled = is_student_user(request.user) and course.enrollments.filter(student=request.user).exists()

    if not is_instructor and not is_enrolled:
        messages.error(request, "You must be enrolled in this course to view this assignment.")
        return redirect('courses:course_detail', slug=course.slug)

    if not is_instructor:
        is_unlocked, lock_reason = is_assignment_accessible_by_module(assignment, request.user)
        if not is_unlocked:
            messages.warning(request, lock_reason or "This assignment is currently locked.")
            return redirect('courses:course_detail', slug=course.slug)

    submission = None
    submission_form = None
    if is_enrolled:
        submission = AssignmentSubmission.objects.filter(
            assignment=assignment,
            student=request.user,
        ).first()
        submission_form = AssignmentSubmissionForm(instance=submission)

    return render(request, 'assignments/assignment_detail.html', {
        'assignment': assignment,
        'course': course,
        'is_instructor': is_instructor,
        'is_enrolled': is_enrolled,
        'submission': submission,
        'submission_form': submission_form,
    })


@login_required
def submit_assignment(request, pk):
    """Handle student assignment file upload or text submission."""
    assignment = get_object_or_404(Assignment, pk=pk)
    course = assignment.course

    if not is_student_user(request.user):
        return deny_role_redirect(
            request,
            "Only enrolled students can submit assignments.",
            'assignments:assignment_detail',
            pk=assignment.pk,
        )

    if not course.enrollments.filter(student=request.user).exists():
        messages.error(request, "You are not enrolled in this course.")
        return redirect('courses:course_detail', slug=course.slug)

    is_unlocked, lock_reason = is_assignment_accessible_by_module(assignment, request.user)
    if not is_unlocked:
        messages.warning(request, lock_reason or "This assignment is currently locked.")
        return redirect('courses:course_detail', slug=course.slug)

    submission, created = AssignmentSubmission.objects.get_or_create(
        assignment=assignment,
        student=request.user,
    )

    if request.method == 'POST':
        form = AssignmentSubmissionForm(request.POST, request.FILES, instance=submission)
        if form.is_valid():
            sub = form.save(commit=False)
            sub.status = AssignmentSubmission.Status.SUBMITTED
            sub.submitted_at = timezone.now()
            sub.save()
            messages.success(request, "Your assignment was submitted successfully!")
            return redirect('assignments:assignment_detail', pk=assignment.pk)
    return redirect('assignments:assignment_detail', pk=assignment.pk)


@login_required
def assignment_create(request, course_slug):
    """Instructor or admin creates a new assignment for a course."""
    course = get_object_or_404(Course, slug=course_slug)
    if not is_course_manager(request.user, course):
        messages.error(request, "Permission denied.")
        return redirect('courses:course_detail', slug=course.slug)

    if request.method == 'POST':
        form = AssignmentForm(request.POST, request.FILES, course=course)
        if form.is_valid():
            assignment = form.save(commit=False)
            assignment.course = course
            if assignment.module and assignment.module.course_id != course.id:
                assignment.module = None
            assignment.save()
            messages.success(request, f"Assignment '{assignment.title}' created.")
            return redirect('courses:course_detail', slug=course.slug)
    else:
        initial = {}
        raw_mod_id = request.GET.get('module', '').strip()
        if raw_mod_id.isdigit():
            mod = course.modules.filter(pk=int(raw_mod_id)).first()
            if mod:
                initial['module'] = mod
        form = AssignmentForm(course=course, initial=initial)

    return render(request, 'assignments/assignment_form.html', {
        'form': form,
        'course': course,
        'title': 'Create Assignment',
    })


@login_required
def assignment_update(request, pk):
    """Instructor or admin edits an assignment."""
    assignment = get_object_or_404(Assignment.objects.select_related('course'), pk=pk)
    if not is_course_manager(request.user, assignment.course):
        messages.error(request, "Permission denied.")
        return redirect('courses:course_detail', slug=assignment.course.slug)

    if request.method == 'POST':
        form = AssignmentForm(request.POST, request.FILES, instance=assignment, course=assignment.course)
        if form.is_valid():
            updated = form.save(commit=False)
            if updated.module and updated.module.course_id != assignment.course_id:
                updated.module = None
            updated.save()
            messages.success(request, "Assignment updated successfully.")
            return redirect('assignments:assignment_detail', pk=assignment.pk)
    else:
        form = AssignmentForm(instance=assignment, course=assignment.course)

    return render(request, 'assignments/assignment_form.html', {
        'form': form,
        'course': assignment.course,
        'title': 'Edit Assignment',
    })


@login_required
def assignment_delete(request, pk):
    """Instructor or admin deletes an assignment."""
    assignment = get_object_or_404(Assignment.objects.select_related('course'), pk=pk)
    course = assignment.course
    if not is_course_manager(request.user, course):
        messages.error(request, "Permission denied.")
        return redirect('courses:course_detail', slug=course.slug)

    if request.method == 'POST':
        assignment.delete()
        messages.success(request, "Assignment deleted.")
        return redirect('courses:course_detail', slug=course.slug)

    return render(request, 'assignments/assignment_confirm_delete.html', {'assignment': assignment})


@login_required
def submissions_list(request, pk):
    """Instructor or admin reviews all submissions for an assignment."""
    assignment = get_object_or_404(Assignment.objects.select_related('course'), pk=pk)
    if not is_course_manager(request.user, assignment.course):
        messages.error(request, "Permission denied.")
        return redirect('courses:course_detail', slug=assignment.course.slug)

    filter_status = request.GET.get('status', 'all')
    submissions = assignment.submissions.select_related('student')
    if filter_status == 'submitted':
        submissions = submissions.filter(status='submitted')
    elif filter_status == 'graded':
        submissions = submissions.filter(status='graded')

    return render(request, 'assignments/submissions_list.html', {
        'assignment': assignment,
        'submissions': submissions,
        'filter_status': filter_status,
    })


@login_required
def grade_submission(request, submission_id):
    """Instructor or admin grades an individual student submission."""
    submission = get_object_or_404(
        AssignmentSubmission.objects.select_related('assignment', 'assignment__course', 'student'),
        pk=submission_id,
    )
    course = submission.assignment.course
    if not is_course_manager(request.user, course):
        messages.error(request, "Permission denied.")
        return redirect('courses:course_detail', slug=course.slug)

    if request.method == 'POST':
        form = GradingForm(request.POST, instance=submission)
        if form.is_valid():
            sub = form.save(commit=False)
            sub.status = AssignmentSubmission.Status.GRADED
            sub.graded_at = timezone.now()
            sub.save()
            Notification.objects.create(
                recipient=submission.student,
                title=f"Your assignment '{submission.assignment.title}' was graded{(': ' + str(sub.score)) if getattr(sub, 'score', None) is not None else ''}"[:200],
                link=reverse('assignments:assignment_detail', args=[submission.assignment.pk]),
            )
            update_enrollment_progress(submission.student, course)
            messages.success(request, f"Graded submission for {submission.student.username} successfully.")
            return redirect('assignments:submissions_list', pk=submission.assignment.pk)
    else:
        form = GradingForm(instance=submission)

    return render(request, 'assignments/grade_submission.html', {
        'submission': submission,
        'form': form,
    })


@login_required
def instructor_assignments_list(request):
    """Instructor or admin overview of published assignments."""
    if not (is_instructor_user(request.user) or is_admin_user(request.user)):
        return deny_role_redirect(request, "Permission denied.")

    if is_admin_user(request.user):
        assignments = Assignment.objects.all().select_related('course').prefetch_related('submissions')
    else:
        assignments = Assignment.objects.filter(
            course__instructor=request.user
        ).select_related('course').prefetch_related('submissions')
    return render(request, 'assignments/instructor_assignments.html', {
        'assignments': assignments,
    })


@login_required
def student_assignments_list(request):
    """Student workspace listing all assignments across enrolled courses with submission statuses."""
    if not is_student_user(request.user):
        return deny_role_redirect(
            request,
            "My Assignments is available only for student accounts.",
        )

    status_filter = request.GET.get('status', 'all').strip().lower()
    if status_filter not in {'all', 'pending', 'submitted', 'graded', 'overdue'}:
        status_filter = 'all'
    course_slug = request.GET.get('course', '').strip()

    overview = get_student_assignments_overview(
        request.user,
        status_filter=status_filter,
        course_slug=course_slug,
    )
    return render(request, 'assignments/student_assignments.html', overview)
