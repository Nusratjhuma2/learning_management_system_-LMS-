from django.core.signing import TimestampSigner
from django.db.models import Max
from django.urls import reverse
from django.utils import timezone

from accounts.permissions import is_course_manager, is_student_user
from assignments.models import Assignment, AssignmentSubmission
from courses.models import Module
from enrollments.models import Enrollment
from lessons.models import LessonProgress
from quizzes.models import Quiz, QuizAttempt


def _format_duration(seconds):
    """Format seconds into mm:ss or hh:mm:ss string."""
    if not seconds or seconds <= 0:
        return ''
    mins, secs = divmod(int(seconds), 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def _user_bypasses_locks(course, user):
    """Course author and platform administrators bypass student progression locks."""
    return is_course_manager(user, course)


def _get_module_completion_counts(module, completed_lesson_ids, passed_quiz_ids):
    """Return (completed_count, total_count, is_completed) for a single Module."""
    lessons = list(module.lessons.all())
    quizzes = list(module.quizzes.all())
    total_items = len(lessons) + len(quizzes)
    completed_items = (
        sum(1 for lesson in lessons if lesson.id in completed_lesson_ids)
        + sum(1 for quiz in quizzes if quiz.id in passed_quiz_ids)
    )
    is_completed = True if total_items == 0 else (completed_items >= total_items)
    return completed_items, total_items, is_completed


def get_module_unlock_status(module, user):
    """
    Determine whether `module` is unlocked for `user`.
    Module N unlocks only once every earlier Module (< order/id) in the same course
    has all its lessons completed and quizzes passed.
    """
    if module is None:
        return True, ""

    course = module.course
    if _user_bypasses_locks(course, user):
        return True, ""

    if not user or not user.is_authenticated:
        return False, "Sign in and enroll to access course modules."

    if not Enrollment.objects.filter(student=user, course=course).exists():
        return False, "Enroll in this course to unlock modules."

    ordered_modules = list(
        course.modules.prefetch_related('lessons', 'quizzes').order_by('order', 'id')
    )
    completed_lesson_ids = set(
        LessonProgress.objects.filter(
            student=user, lesson__course=course, is_completed=True
        ).values_list('lesson_id', flat=True)
    )
    passed_quiz_ids = set(
        QuizAttempt.objects.filter(
            student=user, quiz__course=course, passed=True
        ).values_list('quiz_id', flat=True)
    )

    for prev_mod in ordered_modules:
        if prev_mod.id == module.id:
            break
        done_count, total_count, is_done = _get_module_completion_counts(
            prev_mod, completed_lesson_ids, passed_quiz_ids
        )
        if not is_done:
            return (
                False,
                f"Complete module '{prev_mod.title}' ({done_count}/{total_count} completed) to unlock '{module.title}'.",
            )

    return True, ""


def is_lesson_accessible_by_module(lesson, user):
    """Check sequential module lock (plus drip lock) for a lesson."""
    if _user_bypasses_locks(lesson.course, user):
        return True, ""

    unlocked, reason = get_module_unlock_status(lesson.module, user)
    if not unlocked:
        return False, reason

    if lesson.drip_days > 0 and user and user.is_authenticated:
        enrollment = Enrollment.objects.filter(student=user, course=lesson.course).first()
        if enrollment:
            days_enrolled = (timezone.now() - enrollment.enrolled_at).days
            if days_enrolled < lesson.drip_days:
                unlock_in = lesson.drip_days - days_enrolled
                return (
                    False,
                    f"This lesson unlocks in {unlock_in} day{'s' if unlock_in > 1 else ''}.",
                )

    return True, ""


def is_quiz_accessible_by_module(quiz, user):
    """Check sequential module lock for a quiz."""
    return get_module_unlock_status(quiz.module, user)


def is_assignment_accessible_by_module(assignment, user):
    """Check sequential module lock for an assignment."""
    return get_module_unlock_status(assignment.module, user)


def build_course_curriculum_state(course, user):
    """
    Build structured module/lecture/quiz/assignment hierarchy, completion progress,
    sequential module unlock states, and short-window playback metadata.
    """
    modules = list(
        course.modules.prefetch_related(
            'lessons__transcript_segments',
            'quizzes__questions',
            'quizzes__attempts',
            'assignments__submissions',
        ).order_by('order', 'id')
    )
    standalone_lessons = list(
        course.lessons.filter(module__isnull=True).prefetch_related('transcript_segments').order_by('order', 'id')
    )
    standalone_quizzes = list(
        course.quizzes.filter(module__isnull=True).prefetch_related('questions', 'attempts').order_by('created_at', 'id')
    )
    standalone_assignments = list(
        course.assignments.filter(module__isnull=True).prefetch_related('submissions').order_by('due_date', 'id')
    )

    is_authenticated = bool(user and user.is_authenticated)
    is_privileged = _user_bypasses_locks(course, user)
    is_student = is_student_user(user)
    enrollment = (
        Enrollment.objects.filter(student=user, course=course).first()
        if is_student else None
    )
    is_enrolled = bool(enrollment)
    has_course_access = is_enrolled or is_privileged

    completed_lesson_ids = set()
    progress_map = {}
    passed_quiz_ids = set()
    best_quiz_scores = {}
    submission_map = {}

    if is_authenticated:
        for lp in LessonProgress.objects.filter(student=user, lesson__course=course):
            progress_map[lp.lesson_id] = lp
            if lp.is_completed:
                completed_lesson_ids.add(lp.lesson_id)

        attempts = (
            QuizAttempt.objects.filter(student=user, quiz__course=course)
            .values('quiz_id')
            .annotate(best_score=Max('score'))
        )
        for row in attempts:
            best_quiz_scores[row['quiz_id']] = round(float(row['best_score'] or 0), 1)
        passed_quiz_ids = set(
            QuizAttempt.objects.filter(
                student=user, quiz__course=course, passed=True
            ).values_list('quiz_id', flat=True)
        )
        for sub in AssignmentSubmission.objects.filter(student=user, assignment__course=course):
            submission_map[sub.assignment_id] = sub

    signer = TimestampSigner(salt='hls') if has_course_access else None

    def _serialize_lesson(lesson, section_unlocked):
        lp = progress_map.get(lesson.id)
        is_completed = lesson.id in completed_lesson_ids
        watched_seconds = lp.watched_seconds if lp else 0
        last_position_seconds = lp.last_position_seconds if lp else 0

        drip_locked = False
        drip_unlock_days = 0
        if lesson.drip_days > 0 and enrollment and not is_privileged:
            days_enrolled = (timezone.now() - enrollment.enrolled_at).days
            if days_enrolled < lesson.drip_days:
                drip_locked = True
                drip_unlock_days = lesson.drip_days - days_enrolled

        lesson_unlocked = has_course_access and section_unlocked and not drip_locked
        can_preview = (not has_course_access) and lesson.is_free_preview
        can_open = lesson_unlocked or can_preview

        has_video = bool(lesson.is_embed_video or lesson.has_direct_video)
        video_kind = ''
        video_src = ''
        if has_video and lesson_unlocked:
            if lesson.is_embed_video:
                video_kind = 'embed'
                video_src = lesson.embed_video_url
            elif lesson.hls_playlist_relpath and signer and is_authenticated:
                video_kind = 'hls'
                token = signer.sign(f"{user.id}:{lesson.id}")
                base_url = reverse('lessons:hls_manifest', args=[course.slug, lesson.id])
                video_src = f"{base_url}?token={token}"
            elif lesson.raw_video and signer and is_authenticated:
                video_kind = 'direct'
                token = signer.sign(f"{user.id}:{lesson.id}")
                base_url = reverse('lessons:protected_stream', args=[course.slug, lesson.id])
                video_src = f"{base_url}?token={token}"
            elif lesson.raw_video:
                video_kind = 'direct'
                video_src = lesson.raw_video.url
            elif lesson.video_url:
                video_kind = 'direct'
                video_src = lesson.video_url

        file_url = ''
        if lesson.file_upload and lesson_unlocked:
            try:
                file_url = lesson.file_upload.url
            except Exception:
                file_url = ''

        transcript_cues = []
        if lesson_unlocked and has_video:
            segs = list(lesson.transcript_segments.all())
            if segs:
                transcript_cues = [
                    {
                        'id': seg.id,
                        'order': seg.order,
                        'start': float(seg.start_seconds),
                        'end': float(seg.end_seconds),
                        'formatted_start': seg.formatted_start,
                        'text': seg.text,
                    }
                    for seg in segs
                ]
            else:
                from lessons.services.transcript_generator import (
                    _build_default_cues_for_lesson,
                    parse_transcript_lines,
                )
                target_span = lesson.transcript_duration_seconds or lesson.duration_seconds or 0
                raw_cues = []
                if (lesson.text_content or '').strip():
                    raw_cues = parse_transcript_lines(
                        lesson.text_content,
                        total_duration_seconds=lesson.duration_seconds or 0,
                        target_duration_seconds=lesson.transcript_duration_seconds or None,
                    )
                elif lesson.raw_video or lesson.is_embed_video:
                    raw_cues = _build_default_cues_for_lesson(lesson, target_span)
                for idx, cue in enumerate(raw_cues, start=1):
                    start_s = float(cue['start_seconds'])
                    total_i = max(int(start_s), 0)
                    mins, secs = divmod(total_i, 60)
                    hours, mins = divmod(mins, 60)
                    fmt = f"{hours}:{mins:02d}:{secs:02d}" if hours > 0 else f"{mins:02d}:{secs:02d}"
                    transcript_cues.append({
                        'id': idx,
                        'order': cue.get('order', idx),
                        'start': start_s,
                        'end': float(cue['end_seconds']),
                        'formatted_start': fmt,
                        'text': cue['text'],
                    })

        return {
            'id': lesson.id,
            'order': lesson.order,
            'title': lesson.title,
            'lesson_type': lesson.lesson_type,
            'type_label': lesson.get_lesson_type_display() or lesson.get_content_type_display(),
            'summary': lesson.text_content,
            'is_free_preview': lesson.is_free_preview,
            'min_watch_percent': lesson.min_watch_percent,
            'duration_seconds': lesson.duration_seconds,
            'transcript_duration_seconds': lesson.transcript_duration_seconds,
            'duration_display': _format_duration(lesson.duration_seconds),
            'watched_seconds': watched_seconds,
            'last_position_seconds': last_position_seconds,
            'is_completed': is_completed,
            'is_unlocked': lesson_unlocked,
            'drip_locked': drip_locked,
            'drip_unlock_days': drip_unlock_days,
            'can_open': can_open,
            'has_video': has_video,
            'video_kind': video_kind,
            'video_src': video_src,
            'video_qualities': lesson.video_qualities or [],
            'transcript_cues': transcript_cues,
            'file_url': file_url,
            'detail_url': reverse('lessons:lesson_detail', args=[course.slug, lesson.id]),
            'edit_url': reverse('lessons:lesson_update', args=[course.slug, lesson.id]),
            'delete_url': reverse('lessons:lesson_delete', args=[course.slug, lesson.id]),
            'mark_completed_url': reverse('lessons:mark_completed_api', args=[lesson.id]),
            'heartbeat_url': reverse('lessons:heartbeat_api', args=[lesson.id]),
        }

    def _serialize_quiz(quiz, section_unlocked):
        is_passed = quiz.id in passed_quiz_ids
        return {
            'id': quiz.id,
            'title': quiz.title,
            'description': quiz.description,
            'time_limit_minutes': quiz.time_limit_minutes,
            'pass_mark_percent': quiz.pass_mark_percent,
            'total_questions': len(quiz.questions.all()),
            'attempts_count': len(quiz.attempts.all()) if is_privileged else 0,
            'is_passed': is_passed,
            'best_score': best_quiz_scores.get(quiz.id),
            'is_unlocked': has_course_access and section_unlocked,
            'detail_url': reverse('quizzes:quiz_detail', args=[quiz.id]),
            'edit_url': reverse('quizzes:quiz_edit', args=[quiz.id]),
            'attempts_url': reverse('quizzes:quiz_attempts_list', args=[quiz.id]),
            'delete_url': reverse('quizzes:quiz_delete', args=[quiz.id]),
        }

    def _serialize_assignment(assignment, section_unlocked):
        sub = submission_map.get(assignment.id)
        all_subs = list(assignment.submissions.all()) if is_privileged else []
        pending_count = sum(1 for s in all_subs if s.status == AssignmentSubmission.Status.SUBMITTED)
        return {
            'id': assignment.id,
            'title': assignment.title,
            'description': assignment.description,
            'max_score': assignment.max_score,
            'due_date': assignment.due_date,
            'is_past_due': assignment.is_past_due,
            'repo_url_required': assignment.repo_url_required,
            'total_submissions': len(all_subs),
            'pending_grading_count': pending_count,
            'submission_status': sub.status if sub else None,
            'submission_score': sub.score if sub else None,
            'is_unlocked': has_course_access and section_unlocked,
            'detail_url': reverse('assignments:assignment_detail', args=[assignment.id]),
            'submissions_url': reverse('assignments:submissions_list', args=[assignment.id]),
            'edit_url': reverse('assignments:assignment_update', args=[assignment.id]),
            'delete_url': reverse('assignments:assignment_delete', args=[assignment.id]),
        }

    sections = []
    previous_modules_completed = True
    blocking_module_info = None
    first_expanded_assigned = False

    total_lessons = 0
    completed_lessons = 0
    total_quizzes = 0
    completed_quizzes = 0
    total_assignments = 0

    for idx, module in enumerate(modules, start=1):
        mod_lessons = list(module.lessons.all().order_by('order', 'id'))
        mod_quizzes = sorted(module.quizzes.all(), key=lambda q: (q.created_at, q.id))
        mod_assignments = sorted(module.assignments.all(), key=lambda a: (a.due_date is None, a.due_date or timezone.now(), a.id))

        done_count, item_count, mod_completed = _get_module_completion_counts(
            module, completed_lesson_ids, passed_quiz_ids
        )
        mod_unlocked = is_privileged or (has_course_access and previous_modules_completed)
        lock_reason = ""
        if has_course_access and not mod_unlocked and blocking_module_info:
            b_title, b_done, b_total = blocking_module_info
            lock_reason = f"Complete \"{b_title}\" ({b_done}/{b_total} completed) to unlock this module."

        serialized_lessons = [_serialize_lesson(l, mod_unlocked) for l in mod_lessons]
        serialized_quizzes = [_serialize_quiz(q, mod_unlocked) for q in mod_quizzes]
        serialized_assignments = [_serialize_assignment(a, mod_unlocked) for a in mod_assignments]

        lesson_done_in_mod = sum(1 for item in serialized_lessons if item['is_completed'])
        quiz_done_in_mod = sum(1 for item in serialized_quizzes if item['is_passed'])

        total_lessons += len(serialized_lessons)
        completed_lessons += lesson_done_in_mod
        total_quizzes += len(serialized_quizzes)
        completed_quizzes += quiz_done_in_mod
        total_assignments += len(serialized_assignments)

        progress_percent = int(round((done_count / item_count) * 100)) if item_count > 0 else 0

        # Auto-expand the first unlocked incomplete module (or first module)
        expand_by_default = False
        if not first_expanded_assigned and mod_unlocked and not mod_completed:
            expand_by_default = True
            first_expanded_assigned = True

        sections.append({
            'key': f"module-{module.id}",
            'id': module.id,
            'is_standalone': False,
            'number': idx,
            'title': module.title,
            'description': module.description,
            'lessons': serialized_lessons,
            'quizzes': serialized_quizzes,
            'assignments': serialized_assignments,
            'lessons_count': len(serialized_lessons),
            'quizzes_count': len(serialized_quizzes),
            'assignments_count': len(serialized_assignments),
            'completed_count': done_count,
            'total_count': item_count,
            'progress_percent': progress_percent,
            'is_completed': mod_completed,
            'is_unlocked': mod_unlocked,
            'lock_reason': lock_reason,
            'expand_by_default': expand_by_default,
            'delete_url': reverse('courses:module_delete', args=[course.slug, module.id]),
        })

        if previous_modules_completed and not mod_completed:
            blocking_module_info = (module.title, done_count, item_count)
        previous_modules_completed = previous_modules_completed and mod_completed

    # Standalone lessons / quizzes / assignments (module=None)
    if standalone_lessons or standalone_quizzes or standalone_assignments:
        s_lessons = [_serialize_lesson(l, True) for l in standalone_lessons]
        s_quizzes = [_serialize_quiz(q, True) for q in standalone_quizzes]
        s_assignments = [_serialize_assignment(a, True) for a in standalone_assignments]
        s_done = sum(1 for l in s_lessons if l['is_completed']) + sum(1 for q in s_quizzes if q['is_passed'])
        s_total = len(s_lessons) + len(s_quizzes)

        total_lessons += len(s_lessons)
        completed_lessons += sum(1 for l in s_lessons if l['is_completed'])
        total_quizzes += len(s_quizzes)
        completed_quizzes += sum(1 for q in s_quizzes if q['is_passed'])
        total_assignments += len(s_assignments)

        s_completed = s_total > 0 and s_done >= s_total
        s_percent = int(round((s_done / s_total) * 100)) if s_total > 0 else 0
        expand_by_default = not first_expanded_assigned
        if expand_by_default:
            first_expanded_assigned = True

        sections.append({
            'key': 'module-core',
            'id': None,
            'is_standalone': True,
            'number': len(modules) + 1 if modules else 1,
            'title': 'Additional Lectures & Resources' if modules else 'Core Course Lectures',
            'description': 'Structured course lectures and learning materials.' if not modules else 'Unassigned course lectures and assessments.',
            'lessons': s_lessons,
            'quizzes': s_quizzes,
            'assignments': s_assignments,
            'lessons_count': len(s_lessons),
            'quizzes_count': len(s_quizzes),
            'assignments_count': len(s_assignments),
            'completed_count': s_done,
            'total_count': s_total,
            'progress_percent': s_percent,
            'is_completed': s_completed,
            'is_unlocked': has_course_access,
            'lock_reason': '',
            'expand_by_default': expand_by_default,
        })

    if not first_expanded_assigned and sections:
        sections[0]['expand_by_default'] = True

    total_items = total_lessons + total_quizzes
    completed_items = completed_lessons + completed_quizzes
    overall_progress_percent = int(round((completed_items / total_items) * 100)) if total_items > 0 else 0
    completed_modules_count = sum(1 for s in sections if not s['is_standalone'] and s['is_completed'])

    # Find first playable unlocked video for quick-play button
    first_playable_lesson = None
    for sec in sections:
        if not sec['is_unlocked']:
            continue
        for les in sec['lessons']:
            if les['has_video'] and les['video_src']:
                first_playable_lesson = les
                break
        if first_playable_lesson:
            break

    return {
        'sections': sections,
        'total_modules': len(modules),
        'completed_modules': completed_modules_count,
        'total_lessons': total_lessons,
        'completed_lessons': completed_lessons,
        'total_quizzes': total_quizzes,
        'completed_quizzes': completed_quizzes,
        'total_assignments': total_assignments,
        'total_items': total_items,
        'completed_items': completed_items,
        'overall_progress_percent': overall_progress_percent,
        'has_course_access': has_course_access,
        'first_playable_lesson': first_playable_lesson,
    }


def _build_student_module_unlock_lookup(user, course_ids):
    """Return (unlocked_module_ids, lock_reasons_by_module_id) across enrolled courses."""
    if not course_ids or not user or not user.is_authenticated:
        return set(), {}

    completed_lesson_ids = set(
        LessonProgress.objects.filter(
            student=user,
            lesson__course_id__in=course_ids,
            is_completed=True,
        ).values_list('lesson_id', flat=True)
    )
    passed_quiz_ids = set(
        QuizAttempt.objects.filter(
            student=user,
            quiz__course_id__in=course_ids,
            passed=True,
        ).values_list('quiz_id', flat=True)
    )

    modules = list(
        Module.objects.filter(course_id__in=course_ids)
        .prefetch_related('lessons', 'quizzes')
        .order_by('course_id', 'order', 'id')
    )

    unlocked_module_ids = set()
    lock_reasons = {}
    course_prev_done = {}
    course_blocking_reason = {}

    for module in modules:
        cid = module.course_id
        prev_done = course_prev_done.get(cid, True)
        if prev_done:
            unlocked_module_ids.add(module.id)
        else:
            lock_reasons[module.id] = course_blocking_reason.get(
                cid,
                f"Complete previous modules to unlock '{module.title}'.",
            )

        done_count, total_count, is_done = _get_module_completion_counts(
            module, completed_lesson_ids, passed_quiz_ids
        )
        if prev_done and not is_done:
            course_blocking_reason[cid] = (
                f"Complete module '{module.title}' ({done_count}/{total_count} completed) before unlocking next modules."
            )
        course_prev_done[cid] = prev_done and is_done

    return unlocked_module_ids, lock_reasons


def _get_student_enrolled_courses(user):
    """Return ordered list of active enrolled Course objects for a student."""
    enrollments = (
        Enrollment.objects.filter(student=user)
        .select_related('course', 'course__instructor')
        .order_by('-enrolled_at', 'course__title')
    )
    return [enr.course for enr in enrollments]


def get_student_assignments_overview(user, status_filter='all', course_slug=''):
    """Aggregate all assignments across a student's enrolled courses with submission & lock state."""
    enrolled_courses = _get_student_enrolled_courses(user)
    course_ids = [c.id for c in enrolled_courses]
    unlocked_module_ids, lock_reasons = _build_student_module_unlock_lookup(user, course_ids)

    assignments_qs = (
        Assignment.objects.filter(course_id__in=course_ids)
        .select_related('course', 'module')
        .order_by('due_date', '-created_at')
    )
    submissions_by_assignment = {
        sub.assignment_id: sub
        for sub in AssignmentSubmission.objects.filter(
            student=user,
            assignment__course_id__in=course_ids,
        )
    }

    counts = {
        'total': 0,
        'pending': 0,
        'submitted': 0,
        'graded': 0,
        'overdue': 0,
    }
    all_items = []
    filtered_items = []

    for asn in assignments_qs:
        sub = submissions_by_assignment.get(asn.id)
        is_unlocked = (asn.module_id is None) or (asn.module_id in unlocked_module_ids)
        lock_reason = '' if is_unlocked else lock_reasons.get(asn.module_id, 'Complete prior module items to unlock.')

        if sub and sub.status == AssignmentSubmission.Status.GRADED:
            status_key = 'graded'
            status_label = 'Graded'
        elif sub and sub.status == AssignmentSubmission.Status.SUBMITTED:
            status_key = 'submitted'
            status_label = 'Submitted'
        elif asn.is_past_due:
            status_key = 'overdue'
            status_label = 'Past Due'
        else:
            status_key = 'pending'
            status_label = 'Pending Submission'

        counts['total'] += 1
        if status_key == 'graded':
            counts['graded'] += 1
        elif status_key == 'submitted':
            counts['submitted'] += 1
        else:
            counts['pending'] += 1
            if status_key == 'overdue':
                counts['overdue'] += 1

        item = {
            'assignment': asn,
            'course': asn.course,
            'module': asn.module,
            'submission': sub,
            'status_key': status_key,
            'status_label': status_label,
            'is_unlocked': is_unlocked,
            'lock_reason': lock_reason,
            'detail_url': reverse('assignments:assignment_detail', args=[asn.id]),
        }
        all_items.append(item)

        if course_slug and asn.course.slug != course_slug:
            continue
        if status_filter == 'pending' and status_key not in ('pending', 'overdue'):
            continue
        if status_filter == 'submitted' and status_key != 'submitted':
            continue
        if status_filter == 'graded' and status_key != 'graded':
            continue
        if status_filter == 'overdue' and status_key != 'overdue':
            continue
        filtered_items.append(item)

    return {
        'items': filtered_items,
        'all_items': all_items,
        'counts': counts,
        'courses': enrolled_courses,
        'active_status': status_filter,
        'active_course': course_slug,
    }


def get_student_quizzes_overview(user, status_filter='all', course_slug=''):
    """Aggregate all quizzes across a student's enrolled courses with attempts & lock state."""
    enrolled_courses = _get_student_enrolled_courses(user)
    course_ids = [c.id for c in enrolled_courses]
    unlocked_module_ids, lock_reasons = _build_student_module_unlock_lookup(user, course_ids)

    quizzes_qs = (
        Quiz.objects.filter(course_id__in=course_ids)
        .select_related('course', 'module')
        .prefetch_related('questions')
        .order_by('course__title', 'module__order', 'created_at', 'id')
    )
    student_attempts = list(
        QuizAttempt.objects.filter(student=user, quiz__course_id__in=course_ids)
        .select_related('quiz', 'quiz__course')
        .order_by('-started_at')
    )

    attempts_by_quiz = {}
    for attempt in student_attempts:
        attempts_by_quiz.setdefault(attempt.quiz_id, []).append(attempt)

    counts = {
        'total': 0,
        'todo': 0,
        'passed': 0,
        'retry': 0,
        'exhausted': 0,
        'avg_best_score': 0,
    }
    best_scores_for_avg = []
    all_items = []
    filtered_items = []

    for quiz in quizzes_qs:
        q_attempts = attempts_by_quiz.get(quiz.id, [])
        attempt_count = len(q_attempts)
        latest_attempt = q_attempts[0] if q_attempts else None
        has_passed = any(a.passed for a in q_attempts)
        best_score = max((round(float(a.score or 0), 1) for a in q_attempts), default=None)
        if best_score is not None:
            best_scores_for_avg.append(best_score)

        attempts_exhausted = quiz.max_attempts > 0 and attempt_count >= quiz.max_attempts
        attempts_remaining = max(0, quiz.max_attempts - attempt_count) if quiz.max_attempts > 0 else None
        is_unlocked = (quiz.module_id is None) or (quiz.module_id in unlocked_module_ids)
        lock_reason = '' if is_unlocked else lock_reasons.get(quiz.module_id, 'Complete prior module items to unlock.')

        if has_passed:
            status_key = 'passed'
            status_label = 'Passed'
        elif not is_unlocked:
            status_key = 'locked'
            status_label = 'Module Locked'
        elif attempts_exhausted:
            status_key = 'exhausted'
            status_label = 'Attempts Exhausted'
        elif attempt_count > 0:
            status_key = 'retry'
            status_label = 'Retry Available'
        else:
            status_key = 'available'
            status_label = 'Not Attempted'

        counts['total'] += 1
        if has_passed:
            counts['passed'] += 1
        else:
            counts['todo'] += 1
            if status_key == 'retry':
                counts['retry'] += 1
            elif status_key == 'exhausted':
                counts['exhausted'] += 1

        item = {
            'quiz': quiz,
            'course': quiz.course,
            'module': quiz.module,
            'total_questions': len(quiz.questions.all()),
            'attempt_count': attempt_count,
            'attempts_remaining': attempts_remaining,
            'best_score': best_score,
            'latest_attempt': latest_attempt,
            'has_passed': has_passed,
            'attempts_exhausted': attempts_exhausted,
            'is_unlocked': is_unlocked,
            'lock_reason': lock_reason,
            'status_key': status_key,
            'status_label': status_label,
            'detail_url': reverse('quizzes:quiz_detail', args=[quiz.id]),
            'result_url': reverse('quizzes:quiz_result', args=[latest_attempt.id]) if latest_attempt else '',
        }
        all_items.append(item)

        if course_slug and quiz.course.slug != course_slug:
            continue
        if status_filter == 'todo' and has_passed:
            continue
        if status_filter == 'passed' and not has_passed:
            continue
        if status_filter == 'retry' and status_key != 'retry':
            continue
        filtered_items.append(item)

    if best_scores_for_avg:
        counts['avg_best_score'] = round(sum(best_scores_for_avg) / len(best_scores_for_avg), 1)

    return {
        'items': filtered_items,
        'all_items': all_items,
        'counts': counts,
        'recent_attempts': student_attempts[:10],
        'courses': enrolled_courses,
        'active_status': status_filter,
        'active_course': course_slug,
    }


def get_student_course_work_summary(user, course_ids):
    """Return compact per-course assignment & quiz completion stats for enrolled course cards."""
    summary = {
        cid: {
            'total_assignments': 0,
            'pending_assignments': 0,
            'submitted_assignments': 0,
            'graded_assignments': 0,
            'total_quizzes': 0,
            'passed_quizzes': 0,
        }
        for cid in course_ids
    }
    if not course_ids or not user or not user.is_authenticated:
        return summary

    sub_status_by_assignment = {
        row['assignment_id']: row['status']
        for row in AssignmentSubmission.objects.filter(
            student=user,
            assignment__course_id__in=course_ids,
        ).values('assignment_id', 'status')
    }
    for row in Assignment.objects.filter(course_id__in=course_ids).values('id', 'course_id'):
        stats = summary[row['course_id']]
        stats['total_assignments'] += 1
        sub_status = sub_status_by_assignment.get(row['id'])
        if sub_status == AssignmentSubmission.Status.GRADED:
            stats['graded_assignments'] += 1
        elif sub_status == AssignmentSubmission.Status.SUBMITTED:
            stats['submitted_assignments'] += 1
        else:
            stats['pending_assignments'] += 1

    passed_quiz_ids = set(
        QuizAttempt.objects.filter(
            student=user,
            quiz__course_id__in=course_ids,
            passed=True,
        ).values_list('quiz_id', flat=True)
    )
    for row in Quiz.objects.filter(course_id__in=course_ids).values('id', 'course_id'):
        stats = summary[row['course_id']]
        stats['total_quizzes'] += 1
        if row['id'] in passed_quiz_ids:
            stats['passed_quizzes'] += 1

    return summary
