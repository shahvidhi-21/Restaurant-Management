from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase,Client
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

class ChangePasswordTests(TestCase):
    OLD = 'OldPass!2026x'
    NEW = 'NewStr0ng!Pass#77'

    def setUp(self):
        self.user = User.objects.create_user('staff', password=self.OLD)
        self.url = reverse('change_password')

    def data(self, old=None, new1=None, new2=None):
        new1 = new1 or self.NEW
        return {
            'old_password': old or self.OLD,
            'new_password1': new1,
            'new_password2': new2 or new1,
        }

    def test_requires_login(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_success_changes_password_and_stays_logged_in(self):
        self.client.login(username='staff', password=self.OLD)
        response = self.client.post(self.url, self.data())
        self.assertRedirects(response, reverse('home'))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.NEW))
        self.assertEqual(self.client.get(reverse('home')).status_code, 200)

    def test_wrong_old_password_rejected(self):
        self.client.login(username='staff', password=self.OLD)
        self.client.post(self.url, self.data(old='not-my-password'))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.OLD))

    def test_same_password_rejected(self):
        self.client.login(username='staff', password=self.OLD)
        self.client.post(self.url, self.data(new1=self.OLD))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.OLD))

    def test_weak_password_rejected(self):
        self.client.login(username='staff', password=self.OLD)
        self.client.post(self.url, self.data(new1='12345678'))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.OLD))

    def test_mismatched_confirmation_rejected(self):
        self.client.login(username='staff', password=self.OLD)
        self.client.post(self.url, self.data(new2='Different!Pass#88'))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.OLD))

    def test_other_sessions_are_signed_out(self):
        other_device = Client()
        other_device.login(username='staff', password=self.OLD)
        self.assertEqual(other_device.get(reverse('home')).status_code, 200)

        self.client.login(username='staff', password=self.OLD)
        self.client.post(self.url, self.data())

        self.assertEqual(other_device.get(reverse('home')).status_code, 302)

from .models import Ingrident


class IngredientListTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'a@example.com', 'pass12345')
        self.staff = User.objects.create_user('staff', password='pass12345')
        self.rice = Ingrident.objects.create(name='Rice', unit='g', quantity=2000, low_stock_threshold=10)
        self.paneer = Ingrident.objects.create(name='Paneer', unit='g', quantity=1000, low_stock_threshold=10)
        self.bread = Ingrident.objects.create(name='Bread', unit='pcs', quantity=8, low_stock_threshold=10)

    def login_admin(self):
        self.client.login(username='admin', password='pass12345')

    def login_staff(self):
        self.client.login(username='staff', password='pass12345')

    def test_list_requires_login(self):
        self.assertEqual(self.client.get(reverse('ingredient_list')).status_code, 302)

    def test_staff_sees_list_without_action_buttons(self):
        self.login_staff()
        response = self.client.get(reverse('ingredient_list'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Rice')
        self.assertNotContains(response, reverse('ingredient_add'))
        self.assertNotContains(response, reverse('ingredient_edit', args=[self.rice.id]))
        self.assertNotContains(response, reverse('ingredient_delete', args=[self.rice.id]))

    def test_admin_sees_action_buttons(self):
        self.login_admin()
        response = self.client.get(reverse('ingredient_list'))
        self.assertContains(response, reverse('ingredient_add'))
        self.assertContains(response, reverse('ingredient_edit', args=[self.rice.id]))

    def test_summary_counts(self):
        self.login_admin()
        response = self.client.get(reverse('ingredient_list'))
        self.assertEqual(response.context['total_count'], 3)
        self.assertEqual(response.context['low_count'], 1)
        self.assertEqual(response.context['available_count'], 2)

    def test_search_by_name(self):
        self.login_admin()
        response = self.client.get(reverse('ingredient_list'), {'q': 'bre'})
        self.assertContains(response, 'Bread')
        self.assertNotContains(response, 'Rice')

    def test_low_stock_filter(self):
        self.login_admin()
        response = self.client.get(reverse('ingredient_list'), {'status': 'low'})
        self.assertContains(response, 'Bread')
        self.assertNotContains(response, 'Rice')
        self.assertNotContains(response, 'Paneer')

    def test_available_filter(self):
        self.login_admin()
        response = self.client.get(reverse('ingredient_list'), {'status': 'available'})
        self.assertContains(response, 'Rice')
        self.assertNotContains(response, 'Bread')

    def test_pagination_ten_per_page(self):
        for n in range(1, 13):
            Ingrident.objects.create(name=f'Item {n:02d}', unit='g', quantity=100, low_stock_threshold=10)
        self.login_admin()
        page1 = self.client.get(reverse('ingredient_list'))
        page2 = self.client.get(reverse('ingredient_list'), {'page': 2})
        self.assertEqual(len(page1.context['page_obj']), 10)
        self.assertEqual(len(page2.context['page_obj']), 5)


class IngredientDeleteTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'a@example.com', 'pass12345')
        self.staff = User.objects.create_user('staff', password='pass12345')
        self.rice = Ingrident.objects.create(name='Rice', unit='g', quantity=2000, low_stock_threshold=10)

    def test_get_shows_confirmation_and_keeps_data(self):
        self.client.login(username='admin', password='pass12345')
        response = self.client.get(reverse('ingredient_delete', args=[self.rice.id]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Ingrident.objects.filter(pk=self.rice.pk).exists())

    def test_post_deletes(self):
        self.client.login(username='admin', password='pass12345')
        self.client.post(reverse('ingredient_delete', args=[self.rice.id]))
        self.assertFalse(Ingrident.objects.filter(pk=self.rice.pk).exists())

    def test_staff_cannot_delete(self):
        self.client.login(username='staff', password='pass12345')
        self.assertEqual(self.client.get(reverse('ingredient_delete', args=[self.rice.id])).status_code, 403)
        self.assertEqual(self.client.post(reverse('ingredient_delete', args=[self.rice.id])).status_code, 403)
        self.assertTrue(Ingrident.objects.filter(pk=self.rice.pk).exists())

    def test_unknown_id_gives_404(self):
        self.client.login(username='admin', password='pass12345')
        self.assertEqual(self.client.post(reverse('ingredient_delete', args=[9999])).status_code, 404)

class IngredientFormTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'a@example.com', 'pass12345')
        self.staff = User.objects.create_user('staff', password='pass12345')
        self.rice = Ingrident.objects.create(name='Rice', unit='g', quantity=2000, low_stock_threshold=10)
        self.oil = Ingrident.objects.create(name='Oil', unit='ml', quantity=500, low_stock_threshold=10)

    def login_admin(self):
        self.client.login(username='admin', password='pass12345')

    def data(self, **changes):
        base = {'name': 'Salt', 'unit': 'g', 'quantity': 100, 'low_stock_threshold': 10}
        base.update(changes)
        return base

    def test_admin_pages_open(self):
        self.login_admin()
        self.assertEqual(self.client.get(reverse('ingredient_add')).status_code, 200)
        self.assertEqual(self.client.get(reverse('ingredient_edit', args=[self.rice.id])).status_code, 200)

    def test_staff_cannot_add_or_edit(self):
        self.client.login(username='staff', password='pass12345')
        r1 = self.client.post(reverse('ingredient_add'), self.data())
        r2 = self.client.post(reverse('ingredient_edit', args=[self.rice.id]), self.data(name='Hacked'))
        self.assertEqual(r1.status_code, 403)
        self.assertEqual(r2.status_code, 403)
        self.assertFalse(Ingrident.objects.filter(name='Salt').exists())
        self.rice.refresh_from_db()
        self.assertEqual(self.rice.name, 'Rice')

    def test_admin_adds_ingredient(self):
        self.login_admin()
        response = self.client.post(reverse('ingredient_add'), self.data())
        self.assertRedirects(response, reverse('ingredient_list'))
        self.assertTrue(Ingrident.objects.filter(name='Salt').exists())

    def test_name_is_trimmed_and_spaces_collapsed(self):
        self.login_admin()
        self.client.post(reverse('ingredient_add'), self.data(name='  Olive    Oil '))
        self.assertTrue(Ingrident.objects.filter(name='Olive Oil').exists())

    def test_duplicate_name_ignoring_case_rejected(self):
        self.login_admin()
        response = self.client.post(reverse('ingredient_add'), self.data(name='rICE'))
        self.assertEqual(response.status_code, 200)
        self.assertIn('name', response.context['form'].errors)
        self.assertEqual(Ingrident.objects.filter(name__iexact='rice').count(), 1)

    def test_bad_characters_in_name_rejected(self):
        self.login_admin()
        response = self.client.post(reverse('ingredient_add'), self.data(name='<script>alert(1)</script>'))
        self.assertIn('name', response.context['form'].errors)
        self.assertEqual(Ingrident.objects.count(), 2)

    def test_too_short_name_rejected(self):
        self.login_admin()
        response = self.client.post(reverse('ingredient_add'), self.data(name='a'))
        self.assertIn('name', response.context['form'].errors)

    def test_negative_quantity_rejected(self):
        self.login_admin()
        response = self.client.post(reverse('ingredient_add'), self.data(quantity=-5))
        self.assertIn('quantity', response.context['form'].errors)
        self.assertFalse(Ingrident.objects.filter(name='Salt').exists())

    def test_huge_quantity_rejected(self):
        self.login_admin()
        response = self.client.post(reverse('ingredient_add'), self.data(quantity=5_000_000))
        self.assertIn('quantity', response.context['form'].errors)

    def test_huge_threshold_rejected(self):
        self.login_admin()
        response = self.client.post(reverse('ingredient_add'), self.data(low_stock_threshold=5_000_000))
        self.assertIn('low_stock_threshold', response.context['form'].errors)

    def test_invalid_unit_rejected(self):
        self.login_admin()
        response = self.client.post(reverse('ingredient_add'), self.data(unit='kg'))
        self.assertIn('unit', response.context['form'].errors)

    def test_missing_unit_rejected(self):
        self.login_admin()
        response = self.client.post(reverse('ingredient_add'), self.data(unit=''))
        self.assertIn('unit', response.context['form'].errors)

    def test_edit_updates_values(self):
        self.login_admin()
        self.client.post(reverse('ingredient_edit', args=[self.rice.id]),
                         self.data(name='Basmati Rice', quantity=1500))
        self.rice.refresh_from_db()
        self.assertEqual(self.rice.name, 'Basmati Rice')
        self.assertEqual(self.rice.quantity, 1500)

    def test_edit_keeping_same_name_is_allowed(self):
        self.login_admin()
        response = self.client.post(reverse('ingredient_edit', args=[self.rice.id]),
                                    self.data(name='Rice', quantity=1800))
        self.assertRedirects(response, reverse('ingredient_list'))
        self.rice.refresh_from_db()
        self.assertEqual(self.rice.quantity, 1800)

    def test_edit_to_another_ingredients_name_rejected(self):
        self.login_admin()
        response = self.client.post(reverse('ingredient_edit', args=[self.rice.id]), self.data(name='oil'))
        self.assertIn('name', response.context['form'].errors)
        self.rice.refresh_from_db()
        self.assertEqual(self.rice.name, 'Rice')

    def test_edit_unknown_id_gives_404(self):
        self.login_admin()
        self.assertEqual(self.client.get(reverse('ingredient_edit', args=[9999])).status_code, 404)