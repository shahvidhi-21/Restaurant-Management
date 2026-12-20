from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import reverse
from django.db import connection
from django.test.utils import CaptureQueriesContext
from .models import Ingrident, MenuItem, Recipe, Order, OrderItem, OrderConsumption
from datetime import datetime, timedelta
from django.utils import timezone
from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError
from django.test.utils import CaptureQueriesContext
from .views import claim_pending_order
from .services import (OrderError, calculate_ingredient_needs, cancel_order,
                       complete_order, confirm_order)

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

class MenuItemTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'a@example.com', 'pass12345')
        self.staff = User.objects.create_user('staff', password='pass12345')
        self.rice = MenuItem.objects.create(name='Paneer Rice', category='main', price=Decimal('180.00'))
        self.sandwich = MenuItem.objects.create(name='Paneer Sandwich', category='snack', price=Decimal('120.00'))
        self.old = MenuItem.objects.create(name='Old Special', category='other', price=Decimal('90.00'), is_active=False)

    def login_admin(self):
        self.client.login(username='admin', password='pass12345')

    def login_staff(self):
        self.client.login(username='staff', password='pass12345')

    def data(self, **changes):
        base = {'name': 'Cold Coffee', 'category': 'beverage', 'price': '90.00', 'is_active': 'on'}
        base.update(changes)
        return base

    # ---- list and visibility ----
    def test_list_requires_login(self):
        self.assertEqual(self.client.get(reverse('menu_list')).status_code, 302)

    def test_staff_sees_only_active_items(self):
        self.login_staff()
        response = self.client.get(reverse('menu_list'))
        self.assertContains(response, 'Paneer Rice')
        self.assertContains(response, 'Paneer Sandwich')
        self.assertNotContains(response, 'Old Special')

    def test_staff_cannot_see_inactive_by_changing_filter(self):
        self.login_staff()
        response = self.client.get(reverse('menu_list'), {'status': 'inactive'})
        self.assertNotContains(response, 'Old Special')

    def test_staff_has_no_action_buttons(self):
        self.login_staff()
        response = self.client.get(reverse('menu_list'))
        self.assertNotContains(response, reverse('menu_add'))
        self.assertNotContains(response, reverse('menu_edit', args=[self.rice.id]))
        self.assertNotContains(response, reverse('menu_toggle_active', args=[self.rice.id]))

    def test_admin_sees_all_items(self):
        self.login_admin()
        response = self.client.get(reverse('menu_list'))
        self.assertContains(response, 'Paneer Rice')
        self.assertContains(response, 'Old Special')

    def test_search_category_and_status_filters(self):
        self.login_admin()
        r1 = self.client.get(reverse('menu_list'), {'q': 'sand'})
        self.assertContains(r1, 'Paneer Sandwich')
        self.assertNotContains(r1, 'Paneer Rice')
        r2 = self.client.get(reverse('menu_list'), {'category': 'main'})
        self.assertContains(r2, 'Paneer Rice')
        self.assertNotContains(r2, 'Paneer Sandwich')
        r3 = self.client.get(reverse('menu_list'), {'status': 'inactive'})
        self.assertContains(r3, 'Old Special')
        self.assertNotContains(r3, 'Paneer Rice')

    # ---- add ----
    def test_admin_adds_item(self):
        self.login_admin()
        response = self.client.post(reverse('menu_add'), self.data())
        item = MenuItem.objects.get(name='Cold Coffee')
        self.assertRedirects(response, reverse('menu_recipe', args=[item.id]))
        self.assertEqual(item.price, Decimal('90.00'))
        self.assertTrue(item.is_active)

    def test_unchecked_active_creates_inactive_item(self):
        self.login_admin()
        data = self.data()
        del data['is_active']
        self.client.post(reverse('menu_add'), data)
        self.assertFalse(MenuItem.objects.get(name='Cold Coffee').is_active)

    def test_staff_cannot_add_edit_or_toggle(self):
        self.login_staff()
        self.assertEqual(self.client.post(reverse('menu_add'), self.data()).status_code, 403)
        self.assertEqual(self.client.post(reverse('menu_edit', args=[self.rice.id]), self.data(name='Hacked')).status_code, 403)
        self.assertEqual(self.client.post(reverse('menu_toggle_active', args=[self.rice.id])).status_code, 403)
        self.assertFalse(MenuItem.objects.filter(name='Cold Coffee').exists())
        self.rice.refresh_from_db()
        self.assertEqual(self.rice.name, 'Paneer Rice')
        self.assertTrue(self.rice.is_active)

    def test_name_is_trimmed_and_spaces_collapsed(self):
        self.login_admin()
        self.client.post(reverse('menu_add'), self.data(name='  Masala    Dosa '))
        self.assertTrue(MenuItem.objects.filter(name='Masala Dosa').exists())

    def test_duplicate_name_ignoring_case_rejected(self):
        self.login_admin()
        response = self.client.post(reverse('menu_add'), self.data(name='paneer RICE'))
        self.assertIn('name', response.context['form'].errors)
        self.assertEqual(MenuItem.objects.filter(name__iexact='paneer rice').count(), 1)

    def test_bad_characters_in_name_rejected(self):
        self.login_admin()
        response = self.client.post(reverse('menu_add'), self.data(name='<b>hi</b>'))
        self.assertIn('name', response.context['form'].errors)

    def test_zero_negative_and_huge_prices_rejected(self):
        self.login_admin()
        for bad_price in ['0', '0.00', '-50', '200000']:
            response = self.client.post(reverse('menu_add'), self.data(price=bad_price))
            self.assertIn('price', response.context['form'].errors, msg=f'price {bad_price} was accepted')
        self.assertFalse(MenuItem.objects.filter(name='Cold Coffee').exists())

    def test_three_decimal_places_rejected(self):
        self.login_admin()
        response = self.client.post(reverse('menu_add'), self.data(price='99.999'))
        self.assertIn('price', response.context['form'].errors)

    def test_invalid_category_rejected(self):
        self.login_admin()
        response = self.client.post(reverse('menu_add'), self.data(category='pizza'))
        self.assertIn('category', response.context['form'].errors)

    # ---- edit ----
    def test_edit_updates_price(self):
        self.login_admin()
        self.client.post(reverse('menu_edit', args=[self.rice.id]),
                         self.data(name='Paneer Rice', category='main', price='200.00'))
        self.rice.refresh_from_db()
        self.assertEqual(self.rice.price, Decimal('200.00'))

    def test_edit_keeping_same_name_allowed(self):
        self.login_admin()
        response = self.client.post(reverse('menu_edit', args=[self.rice.id]),
                                    self.data(name='Paneer Rice', category='main'))
        self.assertRedirects(response, reverse('menu_list'))

    def test_edit_to_another_items_name_rejected(self):
        self.login_admin()
        response = self.client.post(reverse('menu_edit', args=[self.rice.id]),
                                    self.data(name='paneer sandwich', category='main'))
        self.assertIn('name', response.context['form'].errors)
        self.rice.refresh_from_db()
        self.assertEqual(self.rice.name, 'Paneer Rice')

    def test_edit_unknown_id_gives_404(self):
        self.login_admin()
        self.assertEqual(self.client.get(reverse('menu_edit', args=[9999])).status_code, 404)

    # ---- activate / deactivate ----
    def test_toggle_flips_active_status(self):
        self.login_admin()
        self.client.post(reverse('menu_toggle_active', args=[self.rice.id]))
        self.rice.refresh_from_db()
        self.assertFalse(self.rice.is_active)
        self.client.post(reverse('menu_toggle_active', args=[self.rice.id]))
        self.rice.refresh_from_db()
        self.assertTrue(self.rice.is_active)

    def test_toggle_needs_post(self):
        self.login_admin()
        response = self.client.get(reverse('menu_toggle_active', args=[self.rice.id]))
        self.assertEqual(response.status_code, 405)

    def test_toggle_unknown_id_gives_404(self):
        self.login_admin()
        self.assertEqual(self.client.post(reverse('menu_toggle_active', args=[9999])).status_code, 404)

class RecipeTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'a@example.com', 'pass12345')
        self.staff = User.objects.create_user('staff', password='pass12345')
        self.rice = Ingrident.objects.create(name='Rice', unit='g', quantity=2000, low_stock_threshold=10)
        self.paneer = Ingrident.objects.create(name='Paneer', unit='g', quantity=1000, low_stock_threshold=10)
        self.oil = Ingrident.objects.create(name='Oil', unit='ml', quantity=500, low_stock_threshold=10)
        self.pr = MenuItem.objects.create(name='Paneer Rice', category='main', price=Decimal('180.00'))
        self.ps = MenuItem.objects.create(name='Paneer Sandwich', category='snack', price=Decimal('120.00'))
        self.old = MenuItem.objects.create(name='Old Special', category='other',
                                           price=Decimal('90.00'), is_active=False)
        self.url = reverse('menu_recipe', args=[self.pr.id])

    def login_admin(self):
        self.client.login(username='admin', password='pass12345')

    def login_staff(self):
        self.client.login(username='staff', password='pass12345')

    def add_line(self, item, ingredient, quantity):
        return Recipe.objects.create(menu_item=item, ingredient=ingredient, quantity_required=quantity)

    # ---- viewing ----
    def test_recipe_page_requires_login(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_staff_can_view_recipe_of_active_item_read_only(self):
        line = self.add_line(self.pr, self.rice, 200)
        self.login_staff()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Rice')
        self.assertNotContains(response, reverse('recipe_line_delete', args=[line.id]))
        self.assertNotContains(response, reverse('recipe_line_update', args=[line.id]))

    def test_staff_cannot_open_recipe_of_inactive_item(self):
        self.login_staff()
        self.assertEqual(self.client.get(reverse('menu_recipe', args=[self.old.id])).status_code, 404)

    def test_admin_can_open_recipe_of_inactive_item(self):
        self.login_admin()
        self.assertEqual(self.client.get(reverse('menu_recipe', args=[self.old.id])).status_code, 200)

    def test_unknown_item_gives_404(self):
        self.login_admin()
        self.assertEqual(self.client.get(reverse('menu_recipe', args=[9999])).status_code, 404)

    # ---- adding ----
    def test_admin_adds_recipe_line(self):
        self.login_admin()
        response = self.client.post(self.url, {'ingredient': self.rice.id, 'quantity_required': 200})
        self.assertRedirects(response, self.url)
        line = Recipe.objects.get(menu_item=self.pr, ingredient=self.rice)
        self.assertEqual(line.quantity_required, 200)

    def test_staff_cannot_add_update_or_delete_lines(self):
        line = self.add_line(self.pr, self.rice, 200)
        self.login_staff()
        r1 = self.client.post(self.url, {'ingredient': self.paneer.id, 'quantity_required': 100})
        r2 = self.client.post(reverse('recipe_line_update', args=[line.id]), {'quantity_required': 999})
        r3 = self.client.post(reverse('recipe_line_delete', args=[line.id]))
        self.assertEqual((r1.status_code, r2.status_code, r3.status_code), (403, 403, 403))
        self.assertEqual(Recipe.objects.count(), 1)
        line.refresh_from_db()
        self.assertEqual(line.quantity_required, 200)

    def test_same_ingredient_cannot_be_added_twice(self):
        self.add_line(self.pr, self.rice, 200)
        self.login_admin()
        response = self.client.post(self.url, {'ingredient': self.rice.id, 'quantity_required': 50})
        self.assertEqual(response.status_code, 200)
        self.assertIn('ingredient', response.context['form'].errors)
        self.assertEqual(Recipe.objects.filter(menu_item=self.pr, ingredient=self.rice).count(), 1)

    def test_dropdown_excludes_ingredients_already_used(self):
        self.add_line(self.pr, self.rice, 200)
        self.login_admin()
        response = self.client.get(self.url)
        queryset = response.context['form'].fields['ingredient'].queryset
        self.assertNotIn(self.rice, queryset)
        self.assertIn(self.paneer, queryset)

    def test_same_ingredient_allowed_in_different_items(self):
        self.login_admin()
        self.client.post(self.url, {'ingredient': self.paneer.id, 'quantity_required': 100})
        self.client.post(reverse('menu_recipe', args=[self.ps.id]),
                         {'ingredient': self.paneer.id, 'quantity_required': 80})
        self.assertEqual(Recipe.objects.filter(ingredient=self.paneer).count(), 2)

    def test_bad_quantities_rejected(self):
        self.login_admin()
        for bad in ['0', '-3', '1000000', 'abc', '']:
            response = self.client.post(self.url, {'ingredient': self.rice.id, 'quantity_required': bad})
            self.assertEqual(response.status_code, 200, msg=f'quantity {bad!r}')
            self.assertIn('quantity_required', response.context['form'].errors, msg=f'quantity {bad!r}')
        self.assertEqual(Recipe.objects.count(), 0)

    def test_unknown_ingredient_rejected(self):
        self.login_admin()
        response = self.client.post(self.url, {'ingredient': 9999, 'quantity_required': 10})
        self.assertIn('ingredient', response.context['form'].errors)
        self.assertEqual(Recipe.objects.count(), 0)

    # ---- updating and removing ----
    def test_admin_updates_quantity(self):
        line = self.add_line(self.pr, self.rice, 200)
        self.login_admin()
        self.client.post(reverse('recipe_line_update', args=[line.id]), {'quantity_required': 250})
        line.refresh_from_db()
        self.assertEqual(line.quantity_required, 250)

    def test_invalid_update_keeps_old_quantity(self):
        line = self.add_line(self.pr, self.rice, 200)
        self.login_admin()
        for bad in ['0', '-1', 'abc', '1000000']:
            self.client.post(reverse('recipe_line_update', args=[line.id]), {'quantity_required': bad})
        line.refresh_from_db()
        self.assertEqual(line.quantity_required, 200)

    def test_update_and_delete_need_post(self):
        line = self.add_line(self.pr, self.rice, 200)
        self.login_admin()
        self.assertEqual(self.client.get(reverse('recipe_line_update', args=[line.id])).status_code, 405)
        self.assertEqual(self.client.get(reverse('recipe_line_delete', args=[line.id])).status_code, 405)
        self.assertEqual(Recipe.objects.count(), 1)

    def test_admin_removes_line(self):
        line = self.add_line(self.pr, self.rice, 200)
        self.login_admin()
        response = self.client.post(reverse('recipe_line_delete', args=[line.id]))
        self.assertRedirects(response, self.url)
        self.assertEqual(Recipe.objects.count(), 0)

    def test_unknown_line_gives_404(self):
        self.login_admin()
        self.assertEqual(self.client.post(reverse('recipe_line_update', args=[9999]),
                                          {'quantity_required': 5}).status_code, 404)
        self.assertEqual(self.client.post(reverse('recipe_line_delete', args=[9999])).status_code, 404)

    # ---- links to the rest of the system ----
    def test_adding_menu_item_redirects_to_its_recipe_page(self):
        self.login_admin()
        response = self.client.post(reverse('menu_add'), {
            'name': 'Cold Coffee', 'category': 'beverage', 'price': '90.00', 'is_active': 'on',
        })
        item = MenuItem.objects.get(name='Cold Coffee')
        self.assertRedirects(response, reverse('menu_recipe', args=[item.id]))

    def test_menu_list_shows_recipe_counts_and_warning(self):
        self.add_line(self.pr, self.rice, 200)
        self.login_admin()
        response = self.client.get(reverse('menu_list'))
        counts = {i.name: i.recipe_count for i in response.context['page_obj']}
        self.assertEqual(counts['Paneer Rice'], 1)
        self.assertEqual(counts['Paneer Sandwich'], 0)
        self.assertContains(response, 'No recipe')

    def test_ingredient_used_in_recipe_cannot_be_deleted(self):
        self.add_line(self.pr, self.rice, 200)
        self.login_admin()
        response = self.client.post(reverse('ingredient_delete', args=[self.rice.id]), follow=True)
        self.assertTrue(Ingrident.objects.filter(pk=self.rice.pk).exists())
        self.assertContains(response, 'cannot be deleted')

    def test_unit_of_ingredient_used_in_recipe_cannot_change(self):
        self.add_line(self.pr, self.rice, 200)
        self.login_admin()
        data = {'name': 'Rice', 'unit': 'pcs', 'quantity': 2000, 'low_stock_threshold': 10}
        response = self.client.post(reverse('ingredient_edit', args=[self.rice.id]), data)
        self.assertIn('unit', response.context['form'].errors)
        self.rice.refresh_from_db()
        self.assertEqual(self.rice.unit, 'g')

    def test_unit_of_unused_ingredient_can_change(self):
        self.login_admin()
        data = {'name': 'Oil', 'unit': 'g', 'quantity': 500, 'low_stock_threshold': 10}
        self.client.post(reverse('ingredient_edit', args=[self.oil.id]), data)
        self.oil.refresh_from_db()
        self.assertEqual(self.oil.unit, 'g')

    def test_used_ingredient_can_still_change_quantity_with_same_unit(self):
        self.add_line(self.pr, self.rice, 200)
        self.login_admin()
        data = {'name': 'Rice', 'unit': 'g', 'quantity': 1800, 'low_stock_threshold': 10}
        self.client.post(reverse('ingredient_edit', args=[self.rice.id]), data)
        self.rice.refresh_from_db()
        self.assertEqual(self.rice.quantity, 1800)

class AvailabilityTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'a@example.com', 'pass12345')
        self.staff = User.objects.create_user('staff', password='pass12345')
        self.rice = Ingrident.objects.create(name='Rice', unit='g', quantity=2000, low_stock_threshold=10)
        self.paneer = Ingrident.objects.create(name='Paneer', unit='g', quantity=1000, low_stock_threshold=10)
        self.oil = Ingrident.objects.create(name='Oil', unit='ml', quantity=500, low_stock_threshold=10)
        self.bread = Ingrident.objects.create(name='Bread', unit='pcs', quantity=20, low_stock_threshold=10)

        self.pr = MenuItem.objects.create(name='Paneer Rice', category='main', price=Decimal('180.00'))
        self.ps = MenuItem.objects.create(name='Paneer Sandwich', category='snack', price=Decimal('120.00'))
        self.bare = MenuItem.objects.create(name='Bare Item', category='other', price=Decimal('50.00'))

        for ingredient, qty in [(self.rice, 200), (self.paneer, 100), (self.oil, 20)]:
            Recipe.objects.create(menu_item=self.pr, ingredient=ingredient, quantity_required=qty)
        for ingredient, qty in [(self.bread, 2), (self.paneer, 80), (self.oil, 10)]:
            Recipe.objects.create(menu_item=self.ps, ingredient=ingredient, quantity_required=qty)

    def set_stock(self, **quantities):
        for name, quantity in quantities.items():
            Ingrident.objects.filter(name=name).update(quantity=quantity)

    def servings(self, item):
        return MenuItem.objects.get(pk=item.pk).availability()

    # ---- the calculation ----
    def test_sample_data_gives_ten_servings_each(self):
        self.assertEqual(self.servings(self.pr)[0], 10)
        self.assertEqual(self.servings(self.ps)[0], 10)

    def test_ties_list_every_limiting_ingredient(self):
        servings, limiting = self.servings(self.pr)
        self.assertEqual(servings, 10)
        self.assertEqual(limiting, ['Paneer', 'Rice'])      # sorted by name
        self.assertEqual(self.servings(self.ps), (10, ['Bread']))

    def test_bottleneck_is_the_smallest_ingredient(self):
        self.set_stock(Paneer=700)
        self.assertEqual(self.servings(self.pr), (7, ['Paneer']))

    def test_whole_number_division_rounds_down(self):
        self.set_stock(Rice=250, Paneer=5000, Oil=5000)
        self.assertEqual(self.servings(self.pr)[0], 1)

    def test_exactly_enough_and_one_short(self):
        self.set_stock(Rice=200, Paneer=100, Oil=20)
        self.assertEqual(self.servings(self.pr)[0], 1)
        self.set_stock(Rice=199)
        self.assertEqual(self.servings(self.pr), (0, ['Rice']))

    def test_zero_stock_gives_zero_servings(self):
        self.set_stock(Oil=0)
        self.assertEqual(self.servings(self.pr), (0, ['Oil']))
        self.assertEqual(self.servings(self.ps), (0, ['Oil']))

    def test_item_without_recipe_has_zero_servings(self):
        self.assertEqual(self.servings(self.bare), (0, []))

    def test_matches_the_demo_scenario_after_the_order(self):
        # stock left after 2 Paneer Rice + 3 Paneer Sandwich
        self.set_stock(Rice=1600, Paneer=560, Oil=430, Bread=14)
        self.assertEqual(self.servings(self.pr), (5, ['Paneer']))
        self.assertEqual(self.servings(self.ps), (7, ['Bread', 'Paneer']))

    # ---- menu list ----
    def test_menu_list_shows_servings(self):
        self.client.login(username='staff', password='pass12345')
        response = self.client.get(reverse('menu_list'))
        found = {i.name: i.servings for i in response.context['page_obj']}
        self.assertEqual(found['Paneer Rice'], 10)
        self.assertEqual(found['Paneer Sandwich'], 10)
        self.assertEqual(found['Bare Item'], 0)
        self.assertContains(response, '10 servings')

    def test_staff_sees_unavailable_but_no_internal_details(self):
        self.client.login(username='staff', password='pass12345')
        response = self.client.get(reverse('menu_list'))
        self.assertContains(response, 'Unavailable')
        self.assertNotContains(response, 'No recipe')
        self.assertNotContains(response, 'Limited by')

    def test_admin_sees_no_recipe_and_limiting_ingredient(self):
        self.client.login(username='admin', password='pass12345')
        response = self.client.get(reverse('menu_list'))
        self.assertContains(response, 'No recipe')
        self.assertContains(response, 'Limited by Paneer, Rice')

    def test_out_of_stock_label(self):
        self.set_stock(Oil=0)
        for username in ('staff', 'admin'):
            self.client.login(username=username, password='pass12345')
            response = self.client.get(reverse('menu_list'))
            self.assertContains(response, 'Out of stock')
            self.client.logout()

    def test_low_servings_use_singular_and_plural(self):
        self.set_stock(Paneer=100, Rice=5000, Oil=5000, Bread=5000)
        self.client.login(username='staff', password='pass12345')
        response = self.client.get(reverse('menu_list'))
        self.assertContains(response, '1 serving<')       # Paneer Rice: 100 // 100
        self.assertContains(response, '1 serving')

    def test_availability_follows_live_stock_changes(self):
        self.client.login(username='admin', password='pass12345')
        before = self.client.get(reverse('menu_list')).context['page_obj']
        self.assertEqual({i.name: i.servings for i in before}['Paneer Rice'], 10)
        self.set_stock(Paneer=300)
        after = self.client.get(reverse('menu_list')).context['page_obj']
        self.assertEqual({i.name: i.servings for i in after}['Paneer Rice'], 3)

    def test_menu_list_query_count_does_not_grow_with_items(self):
        self.client.login(username='admin', password='pass12345')
        self.client.get(reverse('menu_list'))                       # warm up
        with CaptureQueriesContext(connection) as small:
            self.client.get(reverse('menu_list'))

        for n in range(5):
            item = MenuItem.objects.create(name=f'Extra {n}', category='other', price=Decimal('10.00'))
            Recipe.objects.create(menu_item=item, ingredient=self.rice, quantity_required=10)

        with CaptureQueriesContext(connection) as large:
            self.client.get(reverse('menu_list'))
        self.assertEqual(len(small), len(large))

    # ---- recipe page ----
    def test_recipe_page_shows_summary_and_per_ingredient_servings(self):
        self.client.login(username='staff', password='pass12345')
        response = self.client.get(reverse('menu_recipe', args=[self.pr.id]))
        self.assertEqual(response.context['servings'], 10)
        self.assertEqual(response.context['limiting'], 'Paneer, Rice')
        per_line = {l.ingredient.name: l.servings_possible() for l in response.context['lines']}
        self.assertEqual(per_line, {'Rice': 10, 'Paneer': 10, 'Oil': 25})
        self.assertContains(response, 'Can make right now')

    def test_recipe_page_without_lines_has_no_summary(self):
        self.client.login(username='admin', password='pass12345')
        response = self.client.get(reverse('menu_recipe', args=[self.bare.id]))
        self.assertEqual(response.context['servings'], 0)
        self.assertNotContains(response, 'Can make right now')

class OrderModelTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'a@example.com', 'pass12345')
        self.staff = User.objects.create_user('staff', password='pass12345')
        self.rice = Ingrident.objects.create(name='Rice', unit='g', quantity=2000, low_stock_threshold=10)
        self.pr = MenuItem.objects.create(name='Paneer Rice', category='main', price=Decimal('180.00'))
        self.ps = MenuItem.objects.create(name='Paneer Sandwich', category='snack', price=Decimal('120.00'))

    def make_order(self, **kwargs):
        defaults = {'created_by': self.staff, 'order_type': Order.TAKEAWAY}
        defaults.update(kwargs)
        return Order.objects.create(**defaults)

    # ---- defaults and helpers ----
    def test_new_order_defaults(self):
        order = self.make_order()
        self.assertEqual(order.status, Order.PENDING)
        self.assertEqual(order.total_amount, Decimal('0.00'))
        self.assertIsNotNone(order.created_at)
        self.assertIsNone(order.confirmed_at)
        self.assertEqual(str(order), f'Order #{order.pk}')

    def test_status_helpers(self):
        order = self.make_order()
        self.assertTrue(order.is_pending)
        order.status = Order.CONFIRMED
        self.assertTrue(order.is_confirmed)
        order.status = Order.COMPLETED
        self.assertTrue(order.is_completed)
        order.status = Order.CANCELLED
        self.assertTrue(order.is_cancelled)

    # ---- table number rule, enforced by the database ----
    def test_dine_in_without_table_is_rejected(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_order(order_type=Order.DINE_IN)

    def test_takeaway_with_table_is_rejected(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_order(order_type=Order.TAKEAWAY, table_number=3)

    def test_valid_dine_in_and_takeaway_are_saved(self):
        self.make_order(order_type=Order.DINE_IN, table_number=5)
        self.make_order(order_type=Order.TAKEAWAY)
        self.assertEqual(Order.objects.count(), 2)

    # ---- items and totals ----
    def test_line_total(self):
        order = self.make_order()
        item = OrderItem.objects.create(order=order, menu_item=self.pr, quantity=2,
                                        unit_price=Decimal('180.00'))
        self.assertEqual(item.line_total, Decimal('360.00'))

    def test_total_for_the_demo_scenario_is_720(self):
        order = self.make_order()
        OrderItem.objects.create(order=order, menu_item=self.pr, quantity=2, unit_price=Decimal('180.00'))
        OrderItem.objects.create(order=order, menu_item=self.ps, quantity=3, unit_price=Decimal('120.00'))
        self.assertEqual(order.recalculate_total(), Decimal('720.00'))
        order.refresh_from_db()
        self.assertEqual(order.total_amount, Decimal('720.00'))

    def test_empty_order_total_is_zero(self):
        order = self.make_order()
        self.assertEqual(order.recalculate_total(), Decimal('0.00'))

    def test_same_menu_item_twice_in_one_order_is_rejected(self):
        order = self.make_order()
        OrderItem.objects.create(order=order, menu_item=self.pr, quantity=1, unit_price=Decimal('180.00'))
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                OrderItem.objects.create(order=order, menu_item=self.pr, quantity=1,
                                         unit_price=Decimal('180.00'))

    def test_price_is_a_snapshot_of_the_menu_price(self):
        order = self.make_order()
        item = OrderItem.objects.create(order=order, menu_item=self.pr, quantity=2,
                                        unit_price=self.pr.price)
        MenuItem.objects.filter(pk=self.pr.pk).update(price=Decimal('200.00'))
        item.refresh_from_db()
        self.assertEqual(item.unit_price, Decimal('180.00'))
        self.assertEqual(order.recalculate_total(), Decimal('360.00'))

    def test_one_consumption_row_per_ingredient_per_order(self):
        order = self.make_order()
        OrderConsumption.objects.create(order=order, ingredient=self.rice, quantity_consumed=400)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                OrderConsumption.objects.create(order=order, ingredient=self.rice, quantity_consumed=100)

    # ---- history is protected ----
    def test_menu_item_used_in_an_order_cannot_be_deleted(self):
        order = self.make_order()
        OrderItem.objects.create(order=order, menu_item=self.pr, quantity=1, unit_price=Decimal('180.00'))
        with self.assertRaises(ProtectedError):
            self.pr.delete()

    def test_user_with_orders_cannot_be_deleted(self):
        self.make_order()
        with self.assertRaises(ProtectedError):
            self.staff.delete()

    def test_ingredient_consumed_by_an_order_cannot_be_deleted(self):
        order = self.make_order()
        OrderConsumption.objects.create(order=order, ingredient=self.rice, quantity_consumed=400)
        with self.assertRaises(ProtectedError):
            self.rice.delete()

    def test_ingredient_delete_page_explains_why(self):
        order = self.make_order()
        OrderConsumption.objects.create(order=order, ingredient=self.rice, quantity_consumed=400)
        self.client.login(username='admin', password='pass12345')
        response = self.client.post(reverse('ingredient_delete', args=[self.rice.id]), follow=True)
        self.assertTrue(Ingrident.objects.filter(pk=self.rice.pk).exists())
        self.assertContains(response, 'cannot be deleted')

    def test_deleting_an_order_removes_its_lines(self):
        order = self.make_order()
        OrderItem.objects.create(order=order, menu_item=self.pr, quantity=1, unit_price=Decimal('180.00'))
        OrderConsumption.objects.create(order=order, ingredient=self.rice, quantity_consumed=200)
        order.delete()
        self.assertEqual(OrderItem.objects.count(), 0)
        self.assertEqual(OrderConsumption.objects.count(), 0)


class OrderListTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'a@example.com', 'pass12345')
        self.staff = User.objects.create_user('staff', password='pass12345')
        self.staff2 = User.objects.create_user('staff2', password='pass12345')

        self.o1 = Order.objects.create(created_by=self.staff, order_type=Order.TAKEAWAY, customer_name='Asha')
        self.o2 = Order.objects.create(created_by=self.staff, order_type=Order.DINE_IN,
                                       table_number=4, customer_name='Ravi')
        self.o3 = Order.objects.create(created_by=self.staff2, order_type=Order.TAKEAWAY, customer_name='Meera')
        self.o4 = Order.objects.create(created_by=self.admin, order_type=Order.DINE_IN,
                                       table_number=2, customer_name='Guest')
        Order.objects.filter(pk=self.o2.pk).update(status=Order.CONFIRMED)
        Order.objects.filter(pk=self.o3.pk).update(status=Order.COMPLETED)
        Order.objects.filter(pk=self.o4.pk).update(status=Order.CANCELLED)

    def login(self, username):
        self.client.login(username=username, password='pass12345')

    def ids(self, **params):
        response = self.client.get(reverse('order_list'), params)
        self.assertEqual(response.status_code, 200)
        return [o.id for o in response.context['page_obj']]

    def test_list_requires_login(self):
        self.assertEqual(self.client.get(reverse('order_list')).status_code, 302)

    def test_staff_sees_only_own_orders_newest_first(self):
        self.login('staff')
        self.assertEqual(self.ids(), [self.o2.id, self.o1.id])

    def test_admin_sees_all_orders_newest_first(self):
        self.login('admin')
        self.assertEqual(self.ids(), [self.o4.id, self.o3.id, self.o2.id, self.o1.id])

    def test_status_filter(self):
        self.login('admin')
        self.assertEqual(self.ids(status='confirmed'), [self.o2.id])
        self.assertEqual(self.ids(status='pending'), [self.o1.id])

    def test_type_filter(self):
        self.login('admin')
        self.assertEqual(self.ids(type='takeaway'), [self.o3.id, self.o1.id])
        self.assertEqual(self.ids(type='dine_in'), [self.o4.id, self.o2.id])

    def test_unknown_filter_values_are_ignored(self):
        self.login('admin')
        self.assertEqual(len(self.ids(status='nonsense', type='nonsense')), 4)

    def test_search_by_customer_name(self):
        self.login('admin')
        self.assertEqual(self.ids(q='ravi'), [self.o2.id])

    def test_search_by_order_number(self):
        self.login('admin')
        self.assertEqual(self.ids(q=str(self.o3.id)), [self.o3.id])

    def test_admin_can_search_by_staff_username(self):
        self.login('admin')
        self.assertEqual(self.ids(q='staff2'), [self.o3.id])

    def test_staff_cannot_find_other_peoples_orders(self):
        self.login('staff')
        self.assertEqual(self.ids(q='meera'), [])
        self.assertEqual(self.ids(q=str(self.o3.id)), [])

    def test_staff_search_does_not_match_usernames(self):
        self.login('staff')
        self.assertEqual(self.ids(q='staff'), [])

    def test_huge_number_in_search_does_not_crash(self):
        self.login('admin')
        self.assertEqual(self.ids(q='9' * 200), [])

    def test_pagination_ten_per_page(self):
        for n in range(12):
            Order.objects.create(created_by=self.staff, order_type=Order.TAKEAWAY)
        self.login('staff')
        self.assertEqual(len(self.ids()), 10)
        self.assertEqual(len(self.ids(page=2)), 4)

    def test_created_by_column_is_admin_only(self):
        self.login('staff')
        self.assertNotContains(self.client.get(reverse('order_list')), 'Created by')
        self.client.logout()
        self.login('admin')
        self.assertContains(self.client.get(reverse('order_list')), 'Created by')

    def test_empty_states(self):
        User.objects.create_user('newbie', password='pass12345')
        self.login('newbie')
        self.assertContains(self.client.get(reverse('order_list')), 'No orders yet')
        self.assertContains(self.client.get(reverse('order_list'), {'q': 'zzz'}), 'No orders match your filters')

    def test_total_and_status_are_shown(self):
        Order.objects.filter(pk=self.o1.pk).update(total_amount=Decimal('720.00'))
        self.login('staff')
        response = self.client.get(reverse('order_list'))
        self.assertContains(response, '₹720.00')
        self.assertContains(response, 'status-pending')
        self.assertContains(response, 'status-confirmed')

    def test_orders_link_is_in_the_sidebar(self):
        self.login('staff')
        self.assertContains(self.client.get(reverse('home')), reverse('order_list'))

    def test_query_count_does_not_grow_with_orders(self):
        self.login('admin')
        self.client.get(reverse('order_list'))                       # warm up
        with CaptureQueriesContext(connection) as small:
            self.client.get(reverse('order_list'))
        for n in range(4):
            Order.objects.create(created_by=self.staff2, order_type=Order.TAKEAWAY)
        with CaptureQueriesContext(connection) as large:
            self.client.get(reverse('order_list'))
        self.assertEqual(len(small), len(large))

class OrderFlowTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'a@example.com', 'pass12345')
        self.staff = User.objects.create_user('staff', password='pass12345')
        self.staff2 = User.objects.create_user('staff2', password='pass12345')

        self.rice = Ingrident.objects.create(name='Rice', unit='g', quantity=2000, low_stock_threshold=10)
        self.paneer = Ingrident.objects.create(name='Paneer', unit='g', quantity=1000, low_stock_threshold=10)
        self.oil = Ingrident.objects.create(name='Oil', unit='ml', quantity=500, low_stock_threshold=10)
        self.bread = Ingrident.objects.create(name='Bread', unit='pcs', quantity=20, low_stock_threshold=10)

        self.pr = MenuItem.objects.create(name='Paneer Rice', category='main', price=Decimal('180.00'))
        self.ps = MenuItem.objects.create(name='Paneer Sandwich', category='snack', price=Decimal('120.00'))
        self.bare = MenuItem.objects.create(name='Bare Item', category='other', price=Decimal('50.00'))
        self.old = MenuItem.objects.create(name='Old Special', category='other',
                                           price=Decimal('90.00'), is_active=False)
        for item, lines in [
            (self.pr, [(self.rice, 200), (self.paneer, 100), (self.oil, 20)]),
            (self.ps, [(self.bread, 2), (self.paneer, 80), (self.oil, 10)]),
            (self.old, [(self.rice, 10)]),
        ]:
            for ingredient, qty in lines:
                Recipe.objects.create(menu_item=item, ingredient=ingredient, quantity_required=qty)

    def login(self, username):
        self.client.login(username=username, password='pass12345')

    def new_order(self, user=None, **kwargs):
        kwargs.setdefault('order_type', Order.TAKEAWAY)
        return Order.objects.create(created_by=user or self.staff, **kwargs)

    def add_line(self, order, item, quantity):
        line = OrderItem.objects.create(order=order, menu_item=item, quantity=quantity, unit_price=item.price)
        order.recalculate_total()
        return line

    def add_url(self, order):
        return reverse('order_add_item', args=[order.id])

    def post_add(self, order, item, quantity, **extra):
        data = {'menu_item': item.id, 'quantity': quantity}
        data.update(extra)
        return self.client.post(self.add_url(order), data)

    def stock(self):
        return {i.name: i.quantity for i in Ingrident.objects.all()}

    # ---------- creating an order ----------
    def test_create_page_needs_login_and_opens(self):
        self.assertEqual(self.client.get(reverse('order_create')).status_code, 302)
        self.login('staff')
        self.assertEqual(self.client.get(reverse('order_create')).status_code, 200)

    def test_staff_creates_takeaway_order(self):
        self.login('staff')
        response = self.client.post(reverse('order_create'),
                                    {'order_type': 'takeaway', 'customer_name': 'Asha'})
        order = Order.objects.get()
        self.assertRedirects(response, reverse('order_detail', args=[order.id]))
        self.assertEqual(order.created_by, self.staff)
        self.assertEqual(order.status, Order.PENDING)
        self.assertEqual(order.total_amount, Decimal('0.00'))
        self.assertIsNone(order.table_number)
        self.assertEqual(order.customer_name, 'Asha')

    def test_dine_in_order_with_table(self):
        self.login('staff')
        self.client.post(reverse('order_create'), {'order_type': 'dine_in', 'table_number': 5})
        self.assertEqual(Order.objects.get().table_number, 5)

    def test_dine_in_needs_table_number(self):
        self.login('staff')
        response = self.client.post(reverse('order_create'), {'order_type': 'dine_in'})
        self.assertIn('table_number', response.context['form'].errors)
        self.assertEqual(Order.objects.count(), 0)

    def test_bad_table_numbers_rejected(self):
        self.login('staff')
        for bad in ['0', '-1', '501', 'abc']:
            response = self.client.post(reverse('order_create'), {'order_type': 'dine_in', 'table_number': bad})
            self.assertIn('table_number', response.context['form'].errors, msg=f'table {bad!r}')
        self.assertEqual(Order.objects.count(), 0)

    def test_takeaway_ignores_a_table_number(self):
        self.login('staff')
        self.client.post(reverse('order_create'), {'order_type': 'takeaway', 'table_number': 7})
        self.assertIsNone(Order.objects.get().table_number)

    def test_invalid_order_type_rejected(self):
        self.login('staff')
        response = self.client.post(reverse('order_create'), {'order_type': 'delivery'})
        self.assertIn('order_type', response.context['form'].errors)

    def test_customer_name_is_optional_trimmed_and_checked(self):
        self.login('staff')
        self.client.post(reverse('order_create'), {'order_type': 'takeaway'})
        self.client.post(reverse('order_create'), {'order_type': 'takeaway', 'customer_name': '  Asha    Rao '})
        names = sorted(Order.objects.values_list('customer_name', flat=True))
        self.assertEqual(names, ['', 'Asha Rao'])
        response = self.client.post(reverse('order_create'),
                                    {'order_type': 'takeaway', 'customer_name': '<b>x</b>'})
        self.assertIn('customer_name', response.context['form'].errors)
        self.assertEqual(Order.objects.count(), 2)

    def test_creator_status_and_total_cannot_be_spoofed(self):
        self.login('staff')
        self.client.post(reverse('order_create'), {
            'order_type': 'takeaway', 'created_by': self.admin.id,
            'status': 'confirmed', 'total_amount': '1.00',
        })
        order = Order.objects.get()
        self.assertEqual(order.created_by, self.staff)
        self.assertEqual(order.status, Order.PENDING)
        self.assertEqual(order.total_amount, Decimal('0.00'))

    def test_admin_can_create_orders_too(self):
        self.login('admin')
        self.client.post(reverse('order_create'), {'order_type': 'takeaway'})
        self.assertEqual(Order.objects.get().created_by, self.admin)

    # ---------- editing order details ----------
    def test_owner_edits_pending_order(self):
        order = self.new_order()
        self.login('staff')
        self.client.post(reverse('order_edit', args=[order.id]),
                         {'order_type': 'dine_in', 'table_number': 3, 'customer_name': 'Ravi'})
        order.refresh_from_db()
        self.assertEqual((order.order_type, order.table_number, order.customer_name), ('dine_in', 3, 'Ravi'))

    def test_switching_to_takeaway_clears_the_table(self):
        order = self.new_order(order_type=Order.DINE_IN, table_number=4)
        self.login('staff')
        self.client.post(reverse('order_edit', args=[order.id]), {'order_type': 'takeaway', 'table_number': 4})
        order.refresh_from_db()
        self.assertIsNone(order.table_number)

    def test_other_staff_cannot_edit(self):
        order = self.new_order()
        self.login('staff2')
        self.assertEqual(self.client.get(reverse('order_edit', args=[order.id])).status_code, 404)
        self.assertEqual(self.client.post(reverse('order_edit', args=[order.id]),
                                          {'order_type': 'takeaway', 'customer_name': 'Hacked'}).status_code, 404)

    def test_admin_can_edit_any_pending_order(self):
        order = self.new_order()
        self.login('admin')
        self.client.post(reverse('order_edit', args=[order.id]), {'order_type': 'takeaway', 'customer_name': 'Fixed'})
        order.refresh_from_db()
        self.assertEqual(order.customer_name, 'Fixed')

    def test_confirmed_order_cannot_be_edited(self):
        order = self.new_order(customer_name='Before')
        Order.objects.filter(pk=order.pk).update(status=Order.CONFIRMED)
        self.login('staff')
        response = self.client.post(reverse('order_edit', args=[order.id]),
                                    {'order_type': 'takeaway', 'customer_name': 'After'})
        self.assertRedirects(response, reverse('order_detail', args=[order.id]))
        order.refresh_from_db()
        self.assertEqual(order.customer_name, 'Before')

    # ---------- who can see an order ----------
    def test_detail_requires_login(self):
        order = self.new_order()
        self.assertEqual(self.client.get(reverse('order_detail', args=[order.id])).status_code, 302)

    def test_owner_and_admin_can_open_but_other_staff_cannot(self):
        order = self.new_order()
        url = reverse('order_detail', args=[order.id])
        self.login('staff')
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.logout()
        self.login('admin')
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.logout()
        self.login('staff2')
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_unknown_order_gives_404(self):
        self.login('admin')
        self.assertEqual(self.client.get(reverse('order_detail', args=[9999])).status_code, 404)

    def test_confirmed_order_page_has_no_edit_controls(self):
        order = self.new_order()
        line = self.add_line(order, self.pr, 2)
        Order.objects.filter(pk=order.pk).update(status=Order.CONFIRMED)
        self.login('staff')
        response = self.client.get(reverse('order_detail', args=[order.id]))
        self.assertNotContains(response, self.add_url(order))
        self.assertNotContains(response, reverse('order_item_update', args=[line.id]))
        self.assertNotContains(response, reverse('order_item_delete', args=[line.id]))
        self.assertContains(response, 'can no longer be changed')

    def test_list_links_to_detail_and_new_order(self):
        order = self.new_order()
        self.login('staff')
        response = self.client.get(reverse('order_list'))
        self.assertContains(response, reverse('order_detail', args=[order.id]))
        self.assertContains(response, reverse('order_create'))

    # ---------- adding items ----------
    def test_adding_an_item_copies_price_and_updates_total(self):
        order = self.new_order()
        self.login('staff')
        response = self.post_add(order, self.pr, 2)
        self.assertRedirects(response, reverse('order_detail', args=[order.id]))
        line = OrderItem.objects.get(order=order)
        self.assertEqual((line.quantity, line.unit_price), (2, Decimal('180.00')))
        order.refresh_from_db()
        self.assertEqual(order.total_amount, Decimal('360.00'))

    def test_demo_scenario_total_is_720_and_stock_is_untouched(self):
        order = self.new_order()
        before = self.stock()
        self.login('staff')
        self.post_add(order, self.pr, 2)
        self.post_add(order, self.ps, 3)
        order.refresh_from_db()
        self.assertEqual(order.total_amount, Decimal('720.00'))
        self.assertEqual(order.items.count(), 2)
        self.assertEqual(self.stock(), before)            # pending orders deduct nothing

    def test_adding_the_same_item_again_merges_into_one_row(self):
        order = self.new_order()
        self.login('staff')
        self.post_add(order, self.pr, 2)
        self.post_add(order, self.pr, 1)
        line = OrderItem.objects.get(order=order, menu_item=self.pr)
        self.assertEqual(line.quantity, 3)
        self.assertEqual(OrderItem.objects.filter(order=order).count(), 1)
        order.refresh_from_db()
        self.assertEqual(order.total_amount, Decimal('540.00'))

    def test_merged_quantity_cannot_pass_the_limit(self):
        order = self.new_order()
        self.add_line(order, self.pr, 50)
        self.login('staff')
        self.post_add(order, self.pr, 1)
        self.assertEqual(OrderItem.objects.get(order=order).quantity, 50)

    def test_bad_quantities_rejected(self):
        order = self.new_order()
        self.login('staff')
        for bad in ['0', '-1', '51', 'abc', '']:
            response = self.post_add(order, self.pr, bad)
            self.assertEqual(response.status_code, 200, msg=f'quantity {bad!r}')
            self.assertIn('quantity', response.context['item_form'].errors, msg=f'quantity {bad!r}')
        self.assertEqual(OrderItem.objects.count(), 0)

    def test_inactive_unknown_and_recipe_less_items_rejected(self):
        order = self.new_order()
        self.login('staff')
        for item_id in [self.old.id, self.bare.id, 9999]:
            response = self.client.post(self.add_url(order), {'menu_item': item_id, 'quantity': 1})
            self.assertIn('menu_item', response.context['item_form'].errors, msg=f'item {item_id}')
        self.assertEqual(OrderItem.objects.count(), 0)

    def test_dropdown_lists_only_orderable_items(self):
        order = self.new_order()
        self.login('staff')
        response = self.client.get(reverse('order_detail', args=[order.id]))
        queryset = response.context['item_form'].fields['menu_item'].queryset
        self.assertEqual(set(queryset), {self.pr, self.ps})

    def test_out_of_stock_item_can_still_be_added_to_a_pending_order(self):
        Ingrident.objects.filter(name='Oil').update(quantity=0)
        order = self.new_order()
        self.login('staff')
        self.post_add(order, self.pr, 1)
        self.assertEqual(OrderItem.objects.filter(order=order).count(), 1)

    def test_browser_cannot_choose_the_price_or_total(self):
        order = self.new_order()
        self.login('staff')
        self.post_add(order, self.pr, 1, unit_price='1.00', total_amount='1.00', price='1.00')
        line = OrderItem.objects.get(order=order)
        self.assertEqual(line.unit_price, Decimal('180.00'))
        order.refresh_from_db()
        self.assertEqual(order.total_amount, Decimal('180.00'))

    def test_existing_line_keeps_its_price_and_new_orders_use_the_new_price(self):
        order = self.new_order()
        self.login('staff')
        self.post_add(order, self.pr, 2)
        MenuItem.objects.filter(pk=self.pr.pk).update(price=Decimal('200.00'))
        self.post_add(order, self.pr, 1)
        line = OrderItem.objects.get(order=order)
        self.assertEqual((line.quantity, line.unit_price), (3, Decimal('180.00')))

        other = self.new_order()
        self.post_add(other, self.pr, 1)
        self.assertEqual(OrderItem.objects.get(order=other).unit_price, Decimal('200.00'))

    def test_cannot_add_to_someone_elses_order(self):
        order = self.new_order(user=self.staff2)
        self.login('staff')
        self.assertEqual(self.post_add(order, self.pr, 1).status_code, 404)
        self.assertEqual(OrderItem.objects.count(), 0)

    def test_admin_can_add_to_any_pending_order(self):
        order = self.new_order(user=self.staff2)
        self.login('admin')
        self.post_add(order, self.pr, 1)
        self.assertEqual(OrderItem.objects.filter(order=order).count(), 1)

    def test_cannot_add_to_a_non_pending_order(self):
        for status in [Order.CONFIRMED, Order.COMPLETED, Order.CANCELLED]:
            order = self.new_order()
            Order.objects.filter(pk=order.pk).update(status=status)
            self.login('staff')
            response = self.client.post(self.add_url(order), {'menu_item': self.pr.id, 'quantity': 1}, follow=True)
            self.assertContains(response, 'can no longer be changed')
            self.assertEqual(OrderItem.objects.filter(order=order).count(), 0, msg=status)

    def test_claim_helper_only_succeeds_for_pending_orders(self):
        order = self.new_order()
        with transaction.atomic():
            self.assertTrue(claim_pending_order(order.id))
        Order.objects.filter(pk=order.pk).update(status=Order.CONFIRMED)
        with transaction.atomic():
            self.assertFalse(claim_pending_order(order.id))

    # ---------- changing and removing items ----------
    def test_update_quantity_recalculates_total(self):
        order = self.new_order()
        line = self.add_line(order, self.pr, 2)
        self.login('staff')
        self.client.post(reverse('order_item_update', args=[line.id]), {'quantity': 5})
        line.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(line.quantity, 5)
        self.assertEqual(order.total_amount, Decimal('900.00'))

    def test_invalid_quantity_update_is_ignored(self):
        order = self.new_order()
        line = self.add_line(order, self.pr, 2)
        self.login('staff')
        for bad in ['0', '51', 'abc', '-3', '']:
            self.client.post(reverse('order_item_update', args=[line.id]), {'quantity': bad})
        line.refresh_from_db()
        self.assertEqual(line.quantity, 2)

    def test_remove_line_recalculates_total(self):
        order = self.new_order()
        first = self.add_line(order, self.pr, 2)
        self.add_line(order, self.ps, 3)
        self.login('staff')
        response = self.client.post(reverse('order_item_delete', args=[first.id]))
        self.assertRedirects(response, reverse('order_detail', args=[order.id]))
        order.refresh_from_db()
        self.assertEqual(order.total_amount, Decimal('360.00'))
        self.assertEqual(order.items.count(), 1)

    def test_removing_the_last_line_gives_zero_total(self):
        order = self.new_order()
        line = self.add_line(order, self.pr, 2)
        self.login('staff')
        self.client.post(reverse('order_item_delete', args=[line.id]))
        order.refresh_from_db()
        self.assertEqual(order.total_amount, Decimal('0.00'))

    def test_other_staff_cannot_change_or_remove_lines(self):
        order = self.new_order(user=self.staff2)
        line = self.add_line(order, self.pr, 2)
        self.login('staff')
        self.assertEqual(self.client.post(reverse('order_item_update', args=[line.id]), {'quantity': 9}).status_code, 404)
        self.assertEqual(self.client.post(reverse('order_item_delete', args=[line.id])).status_code, 404)
        line.refresh_from_db()
        self.assertEqual(line.quantity, 2)

    def test_lines_of_non_pending_orders_are_locked(self):
        order = self.new_order()
        line = self.add_line(order, self.pr, 2)
        Order.objects.filter(pk=order.pk).update(status=Order.CONFIRMED)
        self.login('staff')
        self.client.post(reverse('order_item_update', args=[line.id]), {'quantity': 9})
        self.client.post(reverse('order_item_delete', args=[line.id]))
        line.refresh_from_db()
        self.assertEqual(line.quantity, 2)
        self.assertEqual(OrderItem.objects.count(), 1)

    def test_unknown_line_gives_404(self):
        self.login('admin')
        self.assertEqual(self.client.post(reverse('order_item_update', args=[9999]), {'quantity': 1}).status_code, 404)
        self.assertEqual(self.client.post(reverse('order_item_delete', args=[9999])).status_code, 404)

    def test_state_changing_urls_reject_get(self):
        order = self.new_order()
        line = self.add_line(order, self.pr, 1)
        self.login('staff')
        self.assertEqual(self.client.get(self.add_url(order)).status_code, 405)
        self.assertEqual(self.client.get(reverse('order_item_update', args=[line.id])).status_code, 405)
        self.assertEqual(self.client.get(reverse('order_item_delete', args=[line.id])).status_code, 405)

class OrderLifecycleTests(TestCase):
    START = {'Rice': 2000, 'Paneer': 1000, 'Oil': 500, 'Bread': 20}
    USED = {'Rice': 400, 'Paneer': 440, 'Oil': 70, 'Bread': 6}
    AFTER = {'Rice': 1600, 'Paneer': 560, 'Oil': 430, 'Bread': 14}

    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'a@example.com', 'pass12345')
        self.staff = User.objects.create_user('staff', password='pass12345')
        self.staff2 = User.objects.create_user('staff2', password='pass12345')

        self.rice = Ingrident.objects.create(name='Rice', unit='g', quantity=2000, low_stock_threshold=10)
        self.paneer = Ingrident.objects.create(name='Paneer', unit='g', quantity=1000, low_stock_threshold=10)
        self.oil = Ingrident.objects.create(name='Oil', unit='ml', quantity=500, low_stock_threshold=10)
        self.bread = Ingrident.objects.create(name='Bread', unit='pcs', quantity=20, low_stock_threshold=10)

        self.pr = MenuItem.objects.create(name='Paneer Rice', category='main', price=Decimal('180.00'))
        self.ps = MenuItem.objects.create(name='Paneer Sandwich', category='snack', price=Decimal('120.00'))
        for item, lines in [
            (self.pr, [(self.rice, 200), (self.paneer, 100), (self.oil, 20)]),
            (self.ps, [(self.bread, 2), (self.paneer, 80), (self.oil, 10)]),
        ]:
            for ingredient, qty in lines:
                Recipe.objects.create(menu_item=item, ingredient=ingredient, quantity_required=qty)

    # ---------- helpers ----------
    def login(self, username):
        self.client.login(username=username, password='pass12345')

    def new_order(self, user=None):
        return Order.objects.create(created_by=user or self.staff, order_type=Order.TAKEAWAY)

    def add_line(self, order, item, quantity):
        OrderItem.objects.create(order=order, menu_item=item, quantity=quantity, unit_price=item.price)
        order.recalculate_total()

    def demo_order(self, user=None):
        """2 Paneer Rice + 3 Paneer Sandwich = 720"""
        order = self.new_order(user)
        self.add_line(order, self.pr, 2)
        self.add_line(order, self.ps, 3)
        return order

    def stock(self):
        return {i.name: i.quantity for i in Ingrident.objects.all()}

    def set_stock(self, **quantities):
        for name, quantity in quantities.items():
            Ingrident.objects.filter(name=name).update(quantity=quantity)

    def consumed(self, order):
        return {c.ingredient.name: c.quantity_consumed
                for c in order.consumptions.select_related('ingredient')}

    def post(self, name, order):
        return self.client.post(reverse(name, args=[order.id]), follow=True)

    # ---------- the calculation ----------
    def test_needs_are_added_up_across_dishes(self):
        needs, problems = calculate_ingredient_needs(self.demo_order())
        self.assertEqual(problems, [])
        named = {Ingrident.objects.get(pk=pk).name: qty for pk, qty in needs.items()}
        self.assertEqual(named, self.USED)

    # ---------- confirming ----------
    def test_confirming_the_demo_order_deducts_exactly(self):
        order = self.demo_order()
        self.login('staff')
        response = self.post('order_confirm', order)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.CONFIRMED)
        self.assertEqual(self.stock(), self.AFTER)
        self.assertEqual(self.consumed(order), self.USED)
        self.assertEqual(order.confirmed_by, self.staff)
        self.assertIsNotNone(order.confirmed_at)
        self.assertEqual(order.total_amount, Decimal('720.00'))
        self.assertContains(response, 'confirmed')

    def test_duplicate_confirmation_does_not_deduct_twice(self):
        order = self.demo_order()
        self.login('staff')
        self.post('order_confirm', order)
        response = self.post('order_confirm', order)
        self.assertEqual(self.stock(), self.AFTER)
        self.assertEqual(order.consumptions.count(), 4)
        self.assertContains(response, 'already been handled')

    def test_stale_copy_of_an_order_cannot_confirm_twice(self):
        order = self.demo_order()
        stale = Order.objects.get(pk=order.pk)            # still says "pending" in memory
        confirm_order(order.id, self.staff)
        with self.assertRaises(OrderError):
            confirm_order(stale.id, self.staff)
        self.assertEqual(self.stock(), self.AFTER)

    def test_insufficient_stock_rejects_the_whole_order(self):
        order = self.demo_order()
        self.set_stock(Paneer=300)
        self.login('staff')
        response = self.post('order_confirm', order)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.PENDING)
        self.assertEqual(self.stock(), {'Rice': 2000, 'Paneer': 300, 'Oil': 500, 'Bread': 20})
        self.assertEqual(order.consumptions.count(), 0)
        self.assertContains(response, 'Not enough Paneer: 440 g needed, 300 g in stock.')

    def test_no_partial_deduction_whichever_ingredient_is_short(self):
        for name, needed in self.USED.items():
            with self.subTest(short=name):
                order = self.demo_order()
                self.set_stock(**self.START)
                self.set_stock(**{name: needed - 1})
                expected = dict(self.START, **{name: needed - 1})
                with self.assertRaises(OrderError):
                    confirm_order(order.id, self.staff)
                self.assertEqual(self.stock(), expected)
                order.refresh_from_db()
                self.assertEqual(order.status, Order.PENDING)
                self.assertEqual(order.consumptions.count(), 0)

    def test_several_short_ingredients_are_all_reported(self):
        order = self.demo_order()
        self.set_stock(Paneer=1, Bread=1)
        with self.assertRaises(OrderError) as caught:
            confirm_order(order.id, self.staff)
        text = ' '.join(caught.exception.lines)
        self.assertIn('Not enough Paneer', text)
        self.assertIn('Not enough Bread', text)

    def test_exactly_enough_stock_works_and_never_goes_negative(self):
        order = self.demo_order()
        self.set_stock(**self.USED)
        confirm_order(order.id, self.staff)
        self.assertEqual(self.stock(), {'Rice': 0, 'Paneer': 0, 'Oil': 0, 'Bread': 0})

    def test_one_short_of_exactly_enough_is_rejected(self):
        order = self.demo_order()
        self.set_stock(Rice=399)
        with self.assertRaises(OrderError):
            confirm_order(order.id, self.staff)
        self.assertEqual(self.stock()['Rice'], 399)

    def test_two_orders_competing_for_the_same_stock(self):
        first, second = self.demo_order(), self.demo_order(self.staff2)
        self.set_stock(Paneer=600)                         # enough for one order, not two
        confirm_order(first.id, self.staff)
        with self.assertRaises(OrderError):
            confirm_order(second.id, self.staff2)
        self.assertEqual(self.stock()['Paneer'], 160)
        self.assertEqual(self.stock()['Rice'], 1600)       # only the first order took anything
        second.refresh_from_db()
        self.assertEqual(second.status, Order.PENDING)

    def test_empty_order_cannot_be_confirmed(self):
        order = self.new_order()
        with self.assertRaises(OrderError) as caught:
            confirm_order(order.id, self.staff)
        self.assertIn('Add at least one item', caught.exception.lines[0])
        order.refresh_from_db()
        self.assertEqual(order.status, Order.PENDING)

    def test_inactive_menu_item_blocks_confirmation(self):
        order = self.demo_order()
        MenuItem.objects.filter(pk=self.pr.pk).update(is_active=False)
        with self.assertRaises(OrderError) as caught:
            confirm_order(order.id, self.staff)
        self.assertIn('no longer active', ' '.join(caught.exception.lines))
        self.assertEqual(self.stock(), self.START)

    def test_item_without_recipe_blocks_confirmation(self):
        order = self.demo_order()
        Recipe.objects.filter(menu_item=self.pr).delete()
        with self.assertRaises(OrderError) as caught:
            confirm_order(order.id, self.staff)
        self.assertIn('has no recipe', ' '.join(caught.exception.lines))
        self.assertEqual(self.stock(), self.START)

    def test_invalid_quantity_blocks_confirmation(self):
        order = self.demo_order()
        OrderItem.objects.filter(order=order, menu_item=self.pr).update(quantity=0)
        with self.assertRaises(OrderError) as caught:
            confirm_order(order.id, self.staff)
        self.assertIn('quantity is not valid', ' '.join(caught.exception.lines))
        self.assertEqual(self.stock(), self.START)

    def test_price_and_recipe_changes_after_confirmation_do_not_alter_the_order(self):
        order = self.demo_order()
        confirm_order(order.id, self.staff)
        MenuItem.objects.filter(pk=self.pr.pk).update(price=Decimal('999.00'))
        order.refresh_from_db()
        self.assertEqual(order.total_amount, Decimal('720.00'))
        self.assertEqual(order.items.get(menu_item=self.pr).unit_price, Decimal('180.00'))

    # ---------- cancelling ----------
    def test_cancelling_a_confirmed_order_restores_every_quantity(self):
        order = self.demo_order()
        confirm_order(order.id, self.staff)
        self.assertEqual(self.stock(), self.AFTER)
        restored = cancel_order(order.id, self.staff)
        self.assertTrue(restored)
        self.assertEqual(self.stock(), self.START)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.CANCELLED)
        self.assertEqual(order.cancelled_by, self.staff)
        self.assertIsNotNone(order.cancelled_at)

    def test_cancelling_twice_restores_only_once(self):
        order = self.demo_order()
        self.login('staff')
        self.post('order_confirm', order)
        self.post('order_cancel', order)
        self.assertEqual(self.stock(), self.START)
        response = self.post('order_cancel', order)
        self.assertEqual(self.stock(), self.START)         # not START + USED
        self.assertContains(response, 'Only pending or confirmed orders can be cancelled')

    def test_a_second_cancel_cannot_restore_even_after_stock_was_changed(self):
        order = self.demo_order()
        confirm_order(order.id, self.staff)
        cancel_order(order.id, self.staff)
        self.set_stock(Rice=5)
        with self.assertRaises(OrderError):
            cancel_order(order.id, self.staff)
        self.assertEqual(self.stock()['Rice'], 5)

    def test_restore_adds_back_instead_of_overwriting(self):
        order = self.demo_order()
        confirm_order(order.id, self.staff)
        self.set_stock(Rice=1000)                          # admin edited stock in the meantime
        cancel_order(order.id, self.staff)
        self.assertEqual(self.stock()['Rice'], 1400)       # 1000 + the 400 this order took

    def test_restore_uses_what_the_order_consumed_not_the_current_recipe(self):
        order = self.demo_order()
        confirm_order(order.id, self.staff)
        Recipe.objects.filter(menu_item=self.pr, ingredient=self.rice).update(quantity_required=999)
        cancel_order(order.id, self.staff)
        self.assertEqual(self.stock(), self.START)

    def test_cancelling_a_pending_order_leaves_stock_alone(self):
        order = self.demo_order()
        restored = cancel_order(order.id, self.staff)
        self.assertFalse(restored)
        self.assertEqual(self.stock(), self.START)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.CANCELLED)
        self.assertEqual(order.consumptions.count(), 0)

    def test_completed_orders_cannot_be_cancelled(self):
        order = self.demo_order()
        confirm_order(order.id, self.staff)
        complete_order(order.id)
        with self.assertRaises(OrderError):
            cancel_order(order.id, self.staff)
        self.assertEqual(self.stock(), self.AFTER)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.COMPLETED)

    def test_cancelled_orders_cannot_be_confirmed_or_completed(self):
        order = self.demo_order()
        cancel_order(order.id, self.staff)
        with self.assertRaises(OrderError):
            confirm_order(order.id, self.staff)
        with self.assertRaises(OrderError):
            complete_order(order.id)
        self.assertEqual(self.stock(), self.START)

    # ---------- completing ----------
    def test_completing_a_confirmed_order(self):
        order = self.demo_order()
        confirm_order(order.id, self.staff)
        complete_order(order.id)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.COMPLETED)
        self.assertIsNotNone(order.completed_at)
        self.assertEqual(self.stock(), self.AFTER)

    def test_pending_or_already_completed_orders_cannot_be_completed(self):
        order = self.demo_order()
        with self.assertRaises(OrderError):
            complete_order(order.id)
        confirm_order(order.id, self.staff)
        complete_order(order.id)
        with self.assertRaises(OrderError):
            complete_order(order.id)

    # ---------- who is allowed ----------
    def test_other_staff_cannot_confirm_complete_or_cancel(self):
        order = self.demo_order()
        self.login('staff2')
        for name in ['order_confirm', 'order_complete', 'order_cancel']:
            response = self.client.post(reverse(name, args=[order.id]))
            self.assertEqual(response.status_code, 404, msg=name)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.PENDING)
        self.assertEqual(self.stock(), self.START)

    def test_admin_can_manage_any_order(self):
        order = self.demo_order(self.staff)
        self.login('admin')
        self.post('order_confirm', order)
        self.assertEqual(self.stock(), self.AFTER)
        self.post('order_complete', order)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.COMPLETED)
        self.assertEqual(order.confirmed_by, self.admin)

    def test_state_changes_need_post_and_login(self):
        order = self.demo_order()
        for name in ['order_confirm', 'order_complete', 'order_cancel']:
            url = reverse(name, args=[order.id])
            self.assertEqual(self.client.post(url).status_code, 302, msg=name)    # not logged in
        self.login('staff')
        for name in ['order_confirm', 'order_complete', 'order_cancel']:
            self.assertEqual(self.client.get(reverse(name, args=[order.id])).status_code, 405, msg=name)
        self.assertEqual(self.stock(), self.START)

    # ---------- what the page shows ----------
    def test_buttons_follow_the_status(self):
        confirm_url = lambda o: reverse('order_confirm', args=[o.id])
        complete_url = lambda o: reverse('order_complete', args=[o.id])
        cancel_url = lambda o: reverse('order_cancel', args=[o.id])
        self.login('staff')

        order = self.demo_order()
        page = self.client.get(reverse('order_detail', args=[order.id]))
        self.assertContains(page, confirm_url(order))
        self.assertContains(page, cancel_url(order))
        self.assertNotContains(page, complete_url(order))

        confirm_order(order.id, self.staff)
        page = self.client.get(reverse('order_detail', args=[order.id]))
        self.assertNotContains(page, confirm_url(order))
        self.assertContains(page, complete_url(order))
        self.assertContains(page, cancel_url(order))

        complete_order(order.id)
        page = self.client.get(reverse('order_detail', args=[order.id]))
        for url in (confirm_url(order), complete_url(order), cancel_url(order)):
            self.assertNotContains(page, url)

    def test_page_shows_ingredients_used_then_returned(self):
        order = self.demo_order()
        confirm_order(order.id, self.staff)
        self.login('staff')
        page = self.client.get(reverse('order_detail', args=[order.id]))
        self.assertContains(page, 'Ingredients used')
        self.assertContains(page, '440 g')

        cancel_order(order.id, self.staff)
        page = self.client.get(reverse('order_detail', args=[order.id]))
        self.assertContains(page, 'Ingredients returned to stock')

    # ---------- the required demonstration, step by step ----------
    def test_required_demonstration_scenario(self):
        self.login('staff')
        self.client.post(reverse('order_create'), {'order_type': 'takeaway', 'customer_name': 'Rohit'})
        order = Order.objects.get()
        self.client.post(reverse('order_add_item', args=[order.id]), {'menu_item': self.pr.id, 'quantity': 2})
        self.client.post(reverse('order_add_item', args=[order.id]), {'menu_item': self.ps.id, 'quantity': 3})
        order.refresh_from_db()
        self.assertEqual(order.total_amount, Decimal('720.00'))        # 2x180 + 3x120
        self.assertEqual(self.stock(), self.START)                      # pending: nothing deducted

        self.post('order_confirm', order)
        self.assertEqual(self.stock(), self.AFTER)                      # 1600 / 560 / 430 / 14

        self.post('order_confirm', order)                               # duplicate confirmation
        self.assertEqual(self.stock(), self.AFTER)

        self.post('order_cancel', order)
        self.assertEqual(self.stock(), self.START)                      # 2000 / 1000 / 500 / 20

        self.post('order_cancel', order)                                # cancel the same order again
        self.assertEqual(self.stock(), self.START)                      # not restored a second time
        order.refresh_from_db()
        self.assertEqual(order.status, Order.CANCELLED)

class OrderFiltersAndReceiptTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'a@example.com', 'pass12345')
        self.staff = User.objects.create_user('staff', password='pass12345')
        self.staff2 = User.objects.create_user('staff2', password='pass12345')
        self.pr = MenuItem.objects.create(name='Paneer Rice', category='main', price=Decimal('180.00'))
        self.ps = MenuItem.objects.create(name='Paneer Sandwich', category='snack', price=Decimal('120.00'))

        self.a = self.make_order(self.staff, datetime(2026, 12, 10, 12, 0), customer_name='Anya')
        self.b = self.make_order(self.staff, datetime(2026, 12, 15, 12, 0))
        self.c = self.make_order(self.staff2, datetime(2026, 12, 20, 12, 0))
        self.d = self.make_order(self.staff, datetime(2026, 12, 15, 23, 30))
        Order.objects.filter(pk=self.b.pk).update(status=Order.CONFIRMED)
        Order.objects.filter(pk=self.c.pk).update(status=Order.COMPLETED)
        Order.objects.filter(pk=self.d.pk).update(status=Order.CANCELLED)

    def make_order(self, user, when, **kwargs):
        order = Order.objects.create(created_by=user, order_type=Order.TAKEAWAY, **kwargs)
        Order.objects.filter(pk=order.pk).update(created_at=timezone.make_aware(when))
        return order

    def login(self, username):
        self.client.login(username=username, password='pass12345')

    def ids(self, **params):
        response = self.client.get(reverse('order_list'), params)
        self.assertEqual(response.status_code, 200)
        return [o.id for o in response.context['page_obj']]

    def fill(self, order):
        OrderItem.objects.create(order=order, menu_item=self.pr, quantity=2, unit_price=Decimal('180.00'))
        OrderItem.objects.create(order=order, menu_item=self.ps, quantity=3, unit_price=Decimal('120.00'))
        order.recalculate_total()

    # ---------- date filter ----------
    def test_date_from(self):
        self.login('admin')
        self.assertEqual(self.ids(date_from='2026-12-15'), [self.c.id, self.d.id, self.b.id])

    def test_date_to(self):
        self.login('admin')
        self.assertEqual(self.ids(date_to='2026-12-15'), [self.d.id, self.b.id, self.a.id])

    def test_a_single_day_includes_late_evening_orders(self):
        self.login('admin')
        self.assertEqual(self.ids(date_from='2026-12-15', date_to='2026-12-15'), [self.d.id, self.b.id])

    def test_next_day_excludes_the_late_evening_order(self):
        self.login('admin')
        self.assertEqual(self.ids(date_from='2026-12-16'), [self.c.id])

    def test_reversed_range_is_corrected(self):
        self.login('admin')
        self.assertEqual(len(self.ids(date_from='2026-12-20', date_to='2026-12-10')), 4)

    def test_invalid_dates_are_ignored(self):
        self.login('admin')
        self.assertEqual(len(self.ids(date_from='nonsense')), 4)
        self.assertEqual(len(self.ids(date_to='2026-13-45')), 4)

    def test_staff_dates_never_reveal_other_peoples_orders(self):
        self.login('staff')
        self.assertEqual(self.ids(), [self.d.id, self.b.id, self.a.id])
        self.assertEqual(self.ids(date_from='2026-12-20'), [])

    def test_date_and_status_filters_combine(self):
        self.login('admin')
        self.assertEqual(self.ids(date_from='2026-12-15', status='confirmed'), [self.b.id])

    # ---------- status tabs ----------
    def tab_counts(self, **params):
        response = self.client.get(reverse('order_list'), params)
        return {t['label']: t['count'] for t in response.context['status_tabs']}

    def test_admin_tab_counts(self):
        self.login('admin')
        self.assertEqual(self.tab_counts(), {'All': 4, 'Pending': 1, 'Confirmed': 1,
                                             'Completed': 1, 'Cancelled': 1})

    def test_staff_tab_counts_only_include_their_orders(self):
        self.login('staff')
        self.assertEqual(self.tab_counts(), {'All': 3, 'Pending': 1, 'Confirmed': 1,
                                             'Completed': 0, 'Cancelled': 1})

    def test_tab_counts_ignore_other_filters(self):
        self.login('admin')
        self.assertEqual(self.tab_counts(q='anya')['All'], 4)

    def test_active_tab_is_marked(self):
        self.login('admin')
        response = self.client.get(reverse('order_list'), {'status': 'confirmed'})
        active = [t['label'] for t in response.context['status_tabs'] if t['active']]
        self.assertEqual(active, ['Confirmed'])
        response = self.client.get(reverse('order_list'))
        active = [t['label'] for t in response.context['status_tabs'] if t['active']]
        self.assertEqual(active, ['All'])

    def test_tab_links_keep_the_other_filters(self):
        self.login('admin')
        response = self.client.get(reverse('order_list'), {'q': 'anya', 'date_from': '2026-12-01'})
        tabs = {t['label']: t['url'] for t in response.context['status_tabs']}
        self.assertIn('q=anya', tabs['Confirmed'])
        self.assertIn('date_from=2026-12-01', tabs['Confirmed'])
        self.assertIn('status=confirmed', tabs['Confirmed'])
        self.assertNotIn('status=', tabs['All'])

    # ---------- receipt ----------
    def test_receipt_for_a_confirmed_order(self):
        self.fill(self.b)
        self.login('staff')
        response = self.client.get(reverse('order_receipt', args=[self.b.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Paneer Rice')
        self.assertContains(response, 'Paneer Sandwich')
        self.assertContains(response, '₹720.00')

    def test_receipt_for_a_completed_order(self):
        self.fill(self.c)
        self.login('admin')
        self.assertEqual(self.client.get(reverse('order_receipt', args=[self.c.id])).status_code, 200)

    def test_no_receipt_for_pending_or_cancelled_orders(self):
        self.login('staff')
        for order in (self.a, self.d):
            response = self.client.get(reverse('order_receipt', args=[order.id]))
            self.assertRedirects(response, reverse('order_detail', args=[order.id]))

    def test_receipt_is_private_to_the_owner_and_admin(self):
        self.login('staff')
        self.assertEqual(self.client.get(reverse('order_receipt', args=[self.c.id])).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(reverse('order_receipt', args=[self.b.id])).status_code, 302)

    def test_unknown_receipt_gives_404(self):
        self.login('admin')
        self.assertEqual(self.client.get(reverse('order_receipt', args=[9999])).status_code, 404)

    def test_receipt_button_only_on_confirmed_or_completed_orders(self):
        self.login('staff')
        confirmed = self.client.get(reverse('order_detail', args=[self.b.id]))
        pending = self.client.get(reverse('order_detail', args=[self.a.id]))
        self.assertContains(confirmed, reverse('order_receipt', args=[self.b.id]))
        self.assertNotContains(pending, reverse('order_receipt', args=[self.a.id]))

class DashboardTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'a@example.com', 'pass12345')
        self.staff = User.objects.create_user('staff', password='pass12345')
        self.staff2 = User.objects.create_user('staff2', password='pass12345')
        Ingrident.objects.create(name='Rice', unit='g', quantity=2000, low_stock_threshold=10)
        Ingrident.objects.create(name='Salt', unit='g', quantity=11, low_stock_threshold=10)    # just above the limit
        Ingrident.objects.create(name='Oil', unit='ml', quantity=10, low_stock_threshold=10)    # exactly at the limit
        Ingrident.objects.create(name='Bread', unit='pcs', quantity=8, low_stock_threshold=10)
        Ingrident.objects.create(name='Sugar', unit='g', quantity=0, low_stock_threshold=10)

    def order(self, status=Order.PENDING, total='0.00', user=None):
        return Order.objects.create(created_by=user or self.staff, order_type=Order.TAKEAWAY,
                                    status=status, total_amount=Decimal(total))

    def home(self, username):
        self.client.login(username=username, password='pass12345')
        response = self.client.get(reverse('home'))
        self.assertEqual(response.status_code, 200)
        return response

    def test_dashboard_requires_login(self):
        self.assertEqual(self.client.get(reverse('home')).status_code, 302)

    # ---------- admin numbers ----------
    def test_admin_stats(self):
        self.order(Order.COMPLETED, '720.00')
        self.order(Order.COMPLETED, '360.00')
        self.order(Order.CONFIRMED, '500.00')
        self.order(Order.PENDING, '100.00')
        self.order(Order.PENDING, '50.00')
        self.order(Order.CANCELLED, '999.00')
        stats = self.home('admin').context['stats']
        self.assertEqual(stats['total'], 6)
        self.assertEqual(stats['pending'], 2)
        self.assertEqual(stats['confirmed'], 1)
        self.assertEqual(stats['completed'], 2)
        self.assertEqual(stats['cancelled'], 1)

    def test_revenue_counts_completed_orders_only(self):
        self.order(Order.COMPLETED, '720.00')
        self.order(Order.COMPLETED, '360.00')
        self.order(Order.CONFIRMED, '500.00')
        self.order(Order.PENDING, '100.00')
        self.order(Order.CANCELLED, '999.00')
        response = self.home('admin')
        self.assertEqual(response.context['stats']['revenue'], Decimal('1080.00'))
        self.assertContains(response, '1080.00')

    def test_empty_system_shows_zeroes_without_errors(self):
        response = self.home('admin')
        self.assertEqual(response.context['stats']['total'], 0)
        self.assertEqual(response.context['stats']['revenue'], Decimal('0.00'))
        self.assertEqual([b['pct'] for b in response.context['breakdown']], [0, 0, 0, 0])
        self.assertContains(response, 'No orders yet')

    def test_status_breakdown_percentages(self):
        for status in (Order.PENDING, Order.CONFIRMED, Order.COMPLETED, Order.CANCELLED):
            self.order(status)
        breakdown = self.home('admin').context['breakdown']
        self.assertEqual({b['label']: b['pct'] for b in breakdown},
                         {'Pending': 25.0, 'Confirmed': 25.0, 'Completed': 25.0, 'Cancelled': 25.0})

    def test_admin_page_shows_the_four_required_cards_and_links(self):
        response = self.home('admin')
        for label in ('Total orders', 'Completed order revenue', 'Pending orders', 'Low-stock ingredients'):
            self.assertContains(response, label)
        self.assertContains(response, '?status=pending')
        self.assertContains(response, '?status=low')

    # ---------- low stock ----------
    def test_low_stock_includes_the_boundary_and_is_sorted(self):
        context = self.home('admin').context
        names = [i.name for i in context['low_stock_items']]
        self.assertEqual(names, ['Sugar', 'Bread', 'Oil'])       # 0, 8, 10. Not Salt (11) or Rice
        self.assertEqual(context['low_stock_count'], 3)

    def test_out_of_stock_and_low_badges(self):
        response = self.home('admin')
        self.assertContains(response, 'Out of stock')
        self.assertContains(response, 'status-low')

    def test_low_stock_list_is_limited_to_five_but_count_is_total(self):
        for n in range(4):
            Ingrident.objects.create(name=f'Spice {n}', unit='g', quantity=1, low_stock_threshold=10)
        context = self.home('admin').context
        self.assertEqual(len(context['low_stock_items']), 5)
        self.assertEqual(context['low_stock_count'], 7)

    def test_dashboard_follows_live_stock_changes(self):
        self.assertEqual(self.home('admin').context['low_stock_count'], 3)
        Ingrident.objects.filter(name='Rice').update(quantity=5)
        self.assertEqual(self.client.get(reverse('home')).context['low_stock_count'], 4)

    def test_everything_well_stocked_message(self):
        Ingrident.objects.filter(quantity__lte=10).update(quantity=500)
        response = self.home('admin')
        self.assertEqual(response.context['low_stock_count'], 0)
        self.assertContains(response, 'well stocked')

    # ---------- recent orders ----------
    def test_recent_orders_are_the_newest_five(self):
        orders = [self.order() for _ in range(7)]
        ids = [o.id for o in self.home('admin').context['recent_orders']]
        self.assertEqual(ids, [o.id for o in reversed(orders)][:5])

    # ---------- staff view ----------
    def test_staff_sees_only_their_own_numbers(self):
        self.order(Order.PENDING, user=self.staff)
        self.order(Order.PENDING, user=self.staff)
        self.order(Order.CONFIRMED, user=self.staff)
        self.order(Order.PENDING, user=self.staff2)
        self.order(Order.COMPLETED, '5000.00', user=self.staff2)
        response = self.home('staff')
        self.assertEqual(response.context['my_stats']['pending'], 2)
        self.assertEqual(response.context['my_stats']['confirmed'], 1)
        self.assertEqual(response.context['my_stats']['today'], 3)
        self.assertNotIn('stats', response.context)

    def test_staff_do_not_see_revenue_or_other_peoples_recent_orders(self):
        self.order(Order.COMPLETED, '5000.00', user=self.staff2)
        mine = self.order(Order.PENDING, user=self.staff)
        response = self.home('staff')
        self.assertNotContains(response, 'Completed order revenue')
        self.assertNotContains(response, '5000.00')
        self.assertContains(response, 'My pending orders')
        self.assertEqual([o.id for o in response.context['recent_orders']], [mine.id])

    def test_orders_from_earlier_days_are_not_counted_as_today(self):
        self.order(user=self.staff)
        old = self.order(user=self.staff)
        Order.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=3))
        self.assertEqual(self.home('staff').context['my_stats']['today'], 1)

    def test_staff_can_see_the_low_stock_list(self):
        response = self.home('staff')
        self.assertEqual(response.context['low_stock_count'], 3)
        self.assertContains(response, 'Needs restocking')

    # ---------- efficiency ----------
    def test_query_count_does_not_grow_with_orders(self):
        self.order()
        self.home('admin')                                               # warm up
        with CaptureQueriesContext(connection) as small:
            self.client.get(reverse('home'))
        for _ in range(8):
            self.order(Order.COMPLETED, '100.00')
        with CaptureQueriesContext(connection) as large:
            self.client.get(reverse('home'))
        self.assertEqual(len(small), len(large))

class StockMovementTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('staff', password='pass12345')
        self.rice = Ingrident.objects.create(name='Rice', unit='g', quantity=1000)
        item = MenuItem.objects.create(name='Rice Bowl', category='main', price=Decimal('100'))
        Recipe.objects.create(menu_item=item, ingredient=self.rice, quantity_required=200)
        self.order = Order.objects.create(created_by=self.user, order_type=Order.TAKEAWAY)
        OrderItem.objects.create(order=self.order, menu_item=item, quantity=2, unit_price=item.price)
        self.order.recalculate_total()

    def test_confirm_and_cancel_are_logged(self):
        confirm_order(self.order.id, self.user)
        cancel_order(self.order.id, self.user)
        rows = list(StockMovement.objects.filter(ingredient=self.rice)
                    .order_by('id').values_list('change', 'balance_after', 'reason'))
        self.assertEqual(rows, [(-400, 600, 'confirm'), (400, 1000, 'cancel')])

    def test_failed_confirm_logs_nothing(self):
        Ingrident.objects.filter(pk=self.rice.pk).update(quantity=100)
        with self.assertRaises(OrderError):
            confirm_order(self.order.id, self.user)
        self.assertEqual(StockMovement.objects.count(), 0)

class ReportTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('boss', password='pass12345')
        self.staff = User.objects.create_user('waiter', password='pass12345')
        item = MenuItem.objects.create(name='=Evil Item', category='main', price=Decimal('100'))
        for status, qty in ((Order.COMPLETED, 2), (Order.PENDING, 5)):
            order = Order.objects.create(created_by=self.staff, order_type=Order.TAKEAWAY,
                                         status=status, customer_name='=cmd')
            OrderItem.objects.create(order=order, menu_item=item, quantity=qty, unit_price=item.price)
            order.recalculate_total()
            if status == Order.COMPLETED:
                Order.objects.filter(pk=order.pk).update(completed_at=timezone.now())

    def test_report_counts_only_completed_orders(self):
        self.client.login(username='boss', password='pass12345')
        response = self.client.get(reverse('sales_report'))
        self.assertEqual(response.context['revenue'], Decimal('200.00'))
        self.assertEqual(response.context['completed'], 1)

    def test_staff_cannot_open_reports_or_exports(self):
        self.client.login(username='waiter', password='pass12345')
        for name in ('sales_report', 'sales_report_csv', 'order_export_csv'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)

    def test_csv_neutralises_formulas(self):
        self.client.login(username='boss', password='pass12345')
        body = self.client.get(reverse('order_export_csv')).content.decode('utf-8-sig')
        self.assertIn("'=cmd", body)
        self.assertNotIn(',=cmd', body)