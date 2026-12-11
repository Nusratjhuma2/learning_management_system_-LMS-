from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from discussions.models import Notification

User = get_user_model()


class AutoMarkNotificationsReadTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.student = User.objects.create_user(
            username='notif_student',
            email='notif_student@example.com',
            password='Password123!',
            role='student',
        )
        self.instructor = User.objects.create_user(
            username='notif_instructor',
            email='notif_instructor@example.com',
            password='Password123!',
            role='instructor',
        )
        self.admin = User.objects.create_user(
            username='notif_admin',
            email='notif_admin@example.com',
            password='Password123!',
            role='admin',
        )

    def test_viewing_notifications_auto_marks_read_for_all_roles(self):
        other_user = User.objects.create_user(
            username='other_user',
            email='other@example.com',
            password='Password123!',
            role='student',
        )
        Notification.objects.create(recipient=other_user, title='Untouched notification')

        for actor in (self.student, self.instructor, self.admin):
            Notification.objects.create(recipient=actor, title=f'Unread 1 for {actor.username}')
            Notification.objects.create(recipient=actor, title=f'Unread 2 for {actor.username}')

            self.client.force_login(actor)
            res = self.client.get(reverse('discussions:notifications_list'))
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.context['unread_notifications_count'], 0)
            self.assertFalse(
                Notification.objects.filter(recipient=actor, is_read=False).exists(),
                f'Expected all notifications for {actor.role} to be marked read automatically.',
            )

        # Other users' unread notifications remain untouched
        self.assertTrue(Notification.objects.filter(recipient=other_user, is_read=False).exists())
