from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from courses.models import Category, Course, Module
from enrollments.models import Enrollment
from quizzes.models import Choice, Question, Quiz, QuizAttempt

User = get_user_model()


class CourseQuizWorkflowTests(TestCase):
    """Verify course-scoped quiz creation, settings persistence, curriculum controls, and student completion."""

    def setUp(self):
        self.instructor = User.objects.create_user(
            username='inst_quiz',
            email='inst_quiz@example.com',
            password='Password123!',
            role=User.Role.INSTRUCTOR,
        )
        self.other_instructor = User.objects.create_user(
            username='other_inst_quiz',
            email='other_inst_quiz@example.com',
            password='Password123!',
            role=User.Role.INSTRUCTOR,
        )
        self.student = User.objects.create_user(
            username='stud_quiz',
            email='stud_quiz@example.com',
            password='Password123!',
            role=User.Role.STUDENT,
        )
        self.cat = Category.objects.create(name='Data Science', slug='data-science')
        self.course = Course.objects.create(
            title='Deep Learning',
            slug='dl-course',
            description='Neural networks course',
            instructor=self.instructor,
            category=self.cat,
            status=Course.Status.PUBLISHED,
            is_free=True,
        )
        self.other_course = Course.objects.create(
            title='Foreign Course',
            slug='foreign-course',
            description='Foreign course',
            instructor=self.other_instructor,
            category=self.cat,
            status=Course.Status.PUBLISHED,
            is_free=True,
        )
        self.mod_dl = Module.objects.create(course=self.course, title='Backpropagation', order=1)
        self.mod_foreign = Module.objects.create(course=self.other_course, title='Foreign Secret Module', order=1)
        Enrollment.objects.create(student=self.student, course=self.course)

    def test_instructor_sees_add_quiz_buttons_and_scoped_modules(self):
        detail_url = reverse('courses:course_detail', args=[self.course.slug])
        create_url = reverse('quizzes:quiz_create', args=[self.course.slug])

        self.client.force_login(self.instructor)
        resp = self.client.get(detail_url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '+ Add Quiz')
        self.assertContains(resp, f'{create_url}?module={self.mod_dl.id}')

        form_resp = self.client.get(f'{create_url}?module={self.mod_dl.id}')
        self.assertEqual(form_resp.status_code, 200)
        self.assertContains(form_resp, self.mod_dl.title)
        self.assertNotContains(form_resp, self.mod_foreign.title)

        self.client.force_login(self.student)
        student_resp = self.client.get(detail_url)
        self.assertEqual(student_resp.status_code, 200)
        self.assertNotContains(student_resp, '+ Add Quiz')
        self.assertNotContains(student_resp, create_url)

    def test_create_quiz_settings_questions_and_student_pass(self):
        self.client.force_login(self.instructor)
        create_url = reverse('quizzes:quiz_create', args=[self.course.slug])

        post_resp = self.client.post(
            create_url,
            {
                'module': self.mod_dl.id,
                'title': 'Module 1 Graded Quiz',
                'description': 'Covers chain rule and loss gradients.',
                'time_limit_minutes': 25,
                'pass_mark_percent': 80,
                'max_attempts': 2,
                'shuffle_questions': 'on',
                'shuffle_choices': 'on',
                'enforce_anticheat': 'on',
            },
        )
        quiz = Quiz.objects.get(course=self.course, title='Module 1 Graded Quiz')
        edit_url = reverse('quizzes:quiz_edit', args=[quiz.pk])
        self.assertRedirects(post_resp, edit_url)
        self.assertEqual(quiz.module_id, self.mod_dl.id)
        self.assertEqual(quiz.time_limit_minutes, 25)
        self.assertEqual(quiz.time_limit_mins, 25)
        self.assertEqual(quiz.pass_mark_percent, 80)
        self.assertEqual(quiz.passing_score, 80)
        self.assertEqual(quiz.max_attempts, 2)

        detail_url = reverse('courses:course_detail', args=[self.course.slug])
        inst_course_resp = self.client.get(detail_url)
        self.assertContains(inst_course_resp, quiz.title)
        self.assertContains(inst_course_resp, edit_url)
        self.assertContains(inst_course_resp, reverse('quizzes:quiz_attempts_list', args=[quiz.pk]))
        self.assertContains(inst_course_resp, reverse('quizzes:quiz_delete', args=[quiz.pk]))

        q_create_url = reverse('quizzes:question_create', args=[quiz.pk])
        q_resp = self.client.post(
            q_create_url,
            {
                'text': 'Which algorithm updates neural network weights using gradients?',
                'question_type': 'single_choice',
                'points': 1,
                'order': 1,
                'choice_1': 'Gradient Descent',
                'correct_1': 'on',
                'choice_2': 'Bubble Sort',
            },
        )
        self.assertRedirects(q_resp, edit_url)
        question = Question.objects.get(quiz=quiz)
        correct_choice = Choice.objects.get(question=question, is_correct=True)

        self.client.force_login(self.student)
        start_resp = self.client.get(f"{reverse('quizzes:quiz_detail', args=[quiz.pk])}?action=start")
        self.assertEqual(start_resp.status_code, 200)
        attempt = QuizAttempt.objects.get(quiz=quiz, student=self.student)

        submit_resp = self.client.post(
            reverse('quizzes:quiz_submit', args=[quiz.pk]),
            {
                'attempt_id': attempt.pk,
                f'question_{question.pk}': correct_choice.pk,
                'tab_switch_count': 0,
                'is_disqualified': 'false',
            },
        )
        attempt.refresh_from_db()
        self.assertTrue(attempt.passed)
        self.assertEqual(float(attempt.score), 100.0)
        self.assertRedirects(submit_resp, reverse('quizzes:quiz_result', args=[attempt.pk]))

        stud_course_resp = self.client.get(detail_url)
        self.assertContains(stud_course_resp, 'Passed')
        self.assertContains(stud_course_resp, 'Take Quiz')

    def test_unlimited_time_limit_zero_persists(self):
        self.client.force_login(self.instructor)
        create_url = reverse('quizzes:quiz_create', args=[self.course.slug])
        self.client.post(
            create_url,
            {
                'module': '',
                'title': 'Untimed Diagnostic Quiz',
                'description': 'No timer.',
                'time_limit_minutes': 0,
                'pass_mark_percent': 60,
                'max_attempts': 1,
            },
        )
        quiz = Quiz.objects.get(course=self.course, title='Untimed Diagnostic Quiz')
        self.assertIsNone(quiz.module)
        self.assertEqual(quiz.time_limit_minutes, 0)
        self.assertEqual(quiz.time_limit_mins, 0)
        self.assertEqual(quiz.pass_mark_percent, 60)
        self.assertEqual(quiz.passing_score, 60)
