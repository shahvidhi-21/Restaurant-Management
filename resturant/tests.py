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