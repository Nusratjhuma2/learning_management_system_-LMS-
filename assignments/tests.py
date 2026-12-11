from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from assignments.models import Assignment, AssignmentSubmission
from courses.models import Category, Course, Module
from enrollments.models import Enrollment

User = get_user_model()


class CourseAssignmentWorkflowTests(TestCase):
    """Verify course-scoped assignment creation, curriculum listing, submission, and grading."""

    def setUp(self):
        self.instructor = User.objects.create_user(
            username='inst_assign',
            email='inst_assign@example.com',
            password='Password123!',
            role=User.Role.INSTRUCTOR,
        )
        self.other_instructor = User.objects.create_user(
            username='other_inst_assign',
            email='other_inst_assign@example.com',
            password='Password123!',
            role=User.Role.INSTRUCTOR,
        )
        self.student = User.objects.create_user(
            username='stud_assign',
            email='stud_assign@example.com',
            password='Password123!',
            role=User.Role.STUDENT,
        )
        self.cat = Category.objects.create(name='AI Engineering', slug='ai-engineering')
        self.course = Course.objects.create(
            title='Machine Learning',
            slug='ml-course',
            description='Core ML course',
            instructor=self.instructor,
            category=self.cat,
            status=Course.Status.PUBLISHED,
            is_free=True,
        )
        self.other_course = Course.objects.create(
            title='Other Course',
            slug='other-course',
            description='Foreign course',
            instructor=self.other_instructor,
            category=self.cat,
            status=Course.Status.PUBLISHED,
            is_free=True,
        )
        self.mod_ml = Module.objects.create(course=self.course, title='Linear Regression', order=1)
        self.mod_foreign = Module.objects.create(course=self.other_course, title='Foreign Module Secret', order=1)
        Enrollment.objects.create(student=self.student, course=self.course)

    def test_instructor_sees_add_assignment_buttons_and_scoped_modules(self):
        self.client.force_login(self.instructor)
        detail_url = reverse('courses:course_detail', args=[self.course.slug])
        create_url = reverse('assignments:assignment_create', args=[self.course.slug])

        detail_html = self.client.get(detail_url).content.decode('utf-8')
        self.assertIn(create_url, detail_html)
        self.assertIn('+ Add Assignment', detail_html)
        self.assertIn(f'{create_url}?module={self.mod_ml.id}', detail_html)

        # Assignment form must only display modules belonging to this course
        form_resp = self.client.get(f'{create_url}?module={self.mod_ml.id}')
        self.assertEqual(form_resp.status_code, 200)
        form_html = form_resp.content.decode('utf-8')
        self.assertIn('Linear Regression', form_html)
        self.assertNotIn('Foreign Module Secret', form_html)

    def test_create_assignment_appears_in_course_detail_and_student_can_submit(self):
        self.client.force_login(self.instructor)
        create_url = reverse('assignments:assignment_create', args=[self.course.slug])
        res = self.client.post(create_url, {
            'module': self.mod_ml.id,
            'title': 'Gradient Descent Lab',
            'description': 'Implement batch gradient descent in Python.',
            'max_score': 100,
        })
        self.assertRedirects(res, reverse('courses:course_detail', args=[self.course.slug]))

        assignment = Assignment.objects.get(course=self.course, title='Gradient Descent Lab')
        self.assertEqual(assignment.module, self.mod_ml)

        # Enrolled student sees the assignment inside the course curriculum & can submit
        self.client.force_login(self.student)
        stud_detail = self.client.get(reverse('courses:course_detail', args=[self.course.slug])).content.decode('utf-8')
        self.assertIn('Gradient Descent Lab', stud_detail)
        self.assertIn(reverse('assignments:assignment_detail', args=[assignment.id]), stud_detail)
        self.assertNotIn('+ Add Assignment', stud_detail)

        submit_res = self.client.post(
            reverse('assignments:submit_assignment', args=[assignment.id]),
            {
                'submission_text': 'Completed vectorized gradient descent.',
                'repo_url': 'https://github.com/example/gd-lab',
            },
        )
        self.assertRedirects(submit_res, reverse('assignments:assignment_detail', args=[assignment.id]))
        sub = AssignmentSubmission.objects.get(assignment=assignment, student=self.student)
        self.assertEqual(sub.status, AssignmentSubmission.Status.SUBMITTED)

        # Instructor sees submission count and can grade it
        self.client.force_login(self.instructor)
        inst_detail = self.client.get(reverse('courses:course_detail', args=[self.course.slug])).content.decode('utf-8')
        self.assertIn('1 submission', inst_detail)
        self.assertIn('1 pending', inst_detail)

        grade_res = self.client.post(
            reverse('assignments:grade_submission', args=[sub.id]),
            {'score': 95, 'feedback': 'Clean solution.'},
        )
        self.assertRedirects(grade_res, reverse('assignments:submissions_list', args=[assignment.id]))
        sub.refresh_from_db()
        self.assertEqual(sub.status, AssignmentSubmission.Status.GRADED)
        self.assertEqual(sub.score, 95.0)
