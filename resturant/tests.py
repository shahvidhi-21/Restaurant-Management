from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse


class AuthTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('staff', password='pass12345')
        self.good = {'username': 'staff', 'password': 'pass12345'}
        self.bad = {'username': 'staff', 'password': 'wrong-password'}

    def test_home_requires_login(self):
        response = self.client.get(reverse('home'))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('login'), response.url)

    def test_login_success(self):
        response = self.client.post(reverse('login'), self.good)
        self.assertRedirects(response, reverse('home'))

    def test_wrong_password_stays_on_login(self):
        response = self.client.post(reverse('login'), self.bad)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_inactive_user_cannot_login(self):
        self.user.is_active = False
        self.user.save()
        response = self.client.post(reverse('login'), self.good)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_safe_next_redirect_works(self):
        data = {**self.good, 'next': reverse('ingredient_list')}
        response = self.client.post(reverse('login'), data)
        self.assertRedirects(response, reverse('ingredient_list'))

    def test_external_next_is_ignored(self):
        data = {**self.good, 'next': 'https://evil.example.com/'}
        response = self.client.post(reverse('login'), data)
        self.assertRedirects(response, reverse('home'))

    def test_login_locked_after_five_failures(self):
        for _ in range(5):
            self.client.post(reverse('login'), self.bad)
        self.client.post(reverse('login'), self.good)   # correct password, but locked
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_logged_in_user_skips_login_page(self):
        self.client.login(**self.good)
        response = self.client.get(reverse('login'))
        self.assertRedirects(response, reverse('home'))

    def test_logout_needs_post(self):
        self.client.login(**self.good)
        self.assertEqual(self.client.get(reverse('logout')).status_code, 405)
        response = self.client.post(reverse('logout'))
        self.assertRedirects(response, reverse('login'))

class UserManagementTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'a@example.com', 'pass12345')
        self.other_admin = User.objects.create_superuser('boss2', 'b@example.com', 'pass12345')
        self.staff = User.objects.create_user('staff', password='pass12345')
        self.waiter = User.objects.create_user('waiter', password='pass12345', first_name='Wally')

    def login_admin(self):
        self.client.login(username='admin', password='pass12345')

    def test_anonymous_redirected_to_login(self):
        response = self.client.get(reverse('user_list'))
        self.assertEqual(response.status_code, 302)

    def test_staff_cannot_open_user_pages(self):
        self.client.login(username='staff', password='pass12345')
        self.assertEqual(self.client.get(reverse('user_list')).status_code, 403)
        self.assertEqual(self.client.get(reverse('user_add')).status_code, 403)
        response = self.client.post(reverse('user_toggle_active', args=[self.waiter.id]))
        self.assertEqual(response.status_code, 403)
        self.waiter.refresh_from_db()
        self.assertTrue(self.waiter.is_active)

    def test_admin_sees_staff_but_not_admins(self):
        self.login_admin()
        response = self.client.get(reverse('user_list'))
        self.assertContains(response, 'waiter')
        self.assertNotContains(response, 'boss2')

    def test_admin_creates_plain_staff_account(self):
        self.login_admin()
        self.client.post(reverse('user_add'), {
            'username': 'newstaff', 'first_name': 'New', 'last_name': 'Staff', 'email': '',
            'password1': 'Str0ng!Pass#2026', 'password2': 'Str0ng!Pass#2026',
        })
        created = User.objects.get(username='newstaff')
        self.assertFalse(created.is_staff)
        self.assertFalse(created.is_superuser)
        self.assertTrue(created.is_active)

    def test_weak_password_rejected(self):
        self.login_admin()
        self.client.post(reverse('user_add'), {
            'username': 'weakling', 'first_name': 'Weak',
            'password1': '12345678', 'password2': '12345678',
        })
        self.assertFalse(User.objects.filter(username='weakling').exists())

    def test_duplicate_username_ignores_case(self):
        self.login_admin()
        self.client.post(reverse('user_add'), {
            'username': 'STAFF', 'first_name': 'Copy',
            'password1': 'Str0ng!Pass#2026', 'password2': 'Str0ng!Pass#2026',
        })
        self.assertEqual(User.objects.filter(username__iexact='staff').count(), 1)

    def test_admin_can_edit_staff_details(self):
        self.login_admin()
        self.client.post(reverse('user_edit', args=[self.waiter.id]), {
            'first_name': 'Walter', 'last_name': 'Brown', 'email': 'w@example.com',
        })
        self.waiter.refresh_from_db()
        self.assertEqual(self.waiter.first_name, 'Walter')

    def test_deactivated_user_cannot_login(self):
        self.login_admin()
        self.client.post(reverse('user_toggle_active', args=[self.waiter.id]))
        self.waiter.refresh_from_db()
        self.assertFalse(self.waiter.is_active)
        self.client.logout()
        self.assertFalse(self.client.login(username='waiter', password='pass12345'))

    def test_toggle_needs_post(self):
        self.login_admin()
        response = self.client.get(reverse('user_toggle_active', args=[self.waiter.id]))
        self.assertEqual(response.status_code, 405)

    def test_admin_cannot_touch_another_admin(self):
        self.login_admin()
        response = self.client.post(reverse('user_toggle_active', args=[self.other_admin.id]))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get(reverse('user_edit', args=[self.other_admin.id])).status_code, 404)
        self.other_admin.refresh_from_db()
        self.assertTrue(self.other_admin.is_active)

    def test_admin_resets_staff_password(self):
        self.login_admin()
        self.client.post(reverse('user_reset_password', args=[self.waiter.id]), {
            'new_password1': 'NewStr0ng!Pass#77', 'new_password2': 'NewStr0ng!Pass#77',
        })
        self.client.logout()
        self.assertFalse(self.client.login(username='waiter', password='pass12345'))
        self.assertTrue(self.client.login(username='waiter', password='NewStr0ng!Pass#77'))