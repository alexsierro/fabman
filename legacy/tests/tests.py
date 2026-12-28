from django.test import TestCase
from django.urls import reverse
from unicodedata import name

from invoicing.models import Resource, ResourceCategory, ResourceWidget, ResourceUnit, Usage
from legacy.models import CheckKey
from members.models import Member, Project, ProjectCard

from django.utils.encoding import force_str


class LegacyTests(TestCase):

    def setUp(self):
        member = Member.objects.create(name='Name', surname='Surname', visa='vis', rfid='1234', mail='member@fablab')
        member_staff = Member.objects.create(visa='sta', rfid='5678', is_staff=True)

        CheckKey.objects.create(key='keykey')

        p1 = Project.objects.create(name='p1', member=member)
        p2 = Project.objects.create(name='p2', member=member)
        p3 = Project.objects.create(name='p3', member=member_staff)

        cat10 = ResourceCategory.objects.create(name='cat10', parent=None)
        cat20 = ResourceCategory.objects.create(name='cat20', parent=None)
        cat21 = ResourceCategory.objects.create(name='cat21', parent=cat20)

        widget = ResourceWidget.objects.create(name='widget')
        unit = ResourceUnit.objects.create(name='unit')

        Resource.objects.create(name='resource', slug='resource', price_member=3, price_not_member=4, price_consumable_only=2, category=cat21, widget=widget, unit=unit)

        ProjectCard.objects.create(project=p3, rfid='project-card-rfid')



    def test_user_existing(self):
        url = reverse('legacy:user', args=('1234',))
        response = self.client.get(url)
        self.assertEqual(force_str(response.content), 'vis')

    def test_user_no_existing(self):
        url = reverse('legacy:user', args=('9999',))
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)

    def test_user2_animator(self):
        url = reverse('legacy:user2', args=('5678',))
        response = self.client.get(url)
        self.assertJSONEqual(force_str(response.content), {"visa": "sta", "animateur": True, "tariff": "price_member"})

    def test_user2_not_animator(self):
        url = reverse('legacy:user2', args=('1234',))
        response = self.client.get(url)
        self.assertJSONEqual(force_str(response.content), {"visa": "vis", "animateur": False, "tariff": "price_member"})

    def test_user2_not_existing(self):
        url = reverse('legacy:user2', args=('9999',))
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)

    def test_check_member(self):
        url = reverse('legacy:check', args=('keykey', 'member@fablab'))
        response = self.client.get(url)
        self.assertEqual(force_str(response.content), 'ok')

    def test_check_member_special_chars(self):
        url = reverse('legacy:check', args=('keykey', 'member @fablab'))
        response = self.client.get(url)
        self.assertEqual(force_str(response.content), 'not a member')

    def test_check_member_no_ascii(self):
        url = reverse('legacy:check', args=('keykey', 'mémber@fàblab'))
        response = self.client.get(url)
        self.assertEqual(force_str(response.content), 'not a member')

    def test_check_not_a_member(self):
        url = reverse('legacy:check', args=('keykey', 'no-member@fablab'))
        response = self.client.get(url)
        self.assertEqual(force_str(response.content), 'not a member')

    def test_check_invalid_key(self):
        url = reverse('legacy:check', args=('oops', 'member@fablab'))
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)

    def test_projects(self):
        url = reverse('legacy:projects', args=('vis',))
        response = self.client.get(url)
        self.assertJSONEqual(response.content, ['p1', 'p2'])

    def test_decimal_usage(self):
        url = reverse('legacy:usage', args=('resource', 'vis', '0.1'))
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_usage_rejects_invalid_and_out_of_range_time(self):
        for bad_time in ('0', '-0.1', '-10', 'abc', 'NaN', 'Infinity', '-Infinity', '1e20', '1e-400', '10001', '5000'):
            with self.subTest(time=bad_time):
                url = reverse('legacy:usage', args=('resource', 'vis', bad_time))
                response = self.client.get(url)
                self.assertEqual(response.status_code, 400)
        self.assertEqual(Usage.objects.count(), 0)

    def test_usage_allows_large_raw_time_with_logger_multiplier(self):
        resource = Resource.objects.get(slug='resource')
        resource.logger_multiplier = 3600
        resource.save()
        # 48 hours in seconds = 172800 -> qty = 48, total_price = 144
        url = reverse('legacy:usage', args=('resource', 'vis', '172800'))
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Usage.objects.count(), 1)

    def test_project_card_user(self):
        url = reverse('legacy:user', args=('project-card-rfid',))
        response = self.client.get(url)
        self.assertEqual(force_str(response.content), 'p3@sta')

    def test_project_card_user2(self):
        url = reverse('legacy:user2', args=('project-card-rfid',))
        response = self.client.get(url)
        # subprojects never have "animateur" flag set
        self.assertJSONEqual(force_str(response.content), {"visa": "p3@sta", "animateur": False, "tariff": "price_member"})

    def test_project_card_usage(self):
        url = reverse('legacy:usage', args=('resource', 'p3@sta', '0.1'))
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_prices(self):
        url = reverse('legacy:prices')
        self.assertEqual(url, '/prices')
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'legacy/prices.html')
        # nested like items2, empty categories (cat10) are left out
        categories = response.context['categories']
        self.assertEqual([c['name'] for c in categories], ['cat20'])
        self.assertEqual(categories[0]['heading'], 2)
        self.assertEqual(categories[0]['resources'], [])
        subcategories = categories[0]['categories']
        self.assertEqual([c['name'] for c in subcategories], ['cat21'])
        self.assertEqual(subcategories[0]['heading'], 3)
        self.assertEqual([r['slug'] for r in subcategories[0]['resources']], ['resource'])
        self.assertContains(response, '<h2>cat20</h2>', html=True)
        self.assertContains(response, '<h3>cat21</h3>', html=True)
        self.assertNotContains(response, 'cat10')
        self.assertContains(response, '<td>resource</td>', html=True)
        self.assertContains(response, '<td class="unit">unit</td>', html=True)
        self.assertContains(response, '3.00')
        self.assertContains(response, '4.00')
        self.assertNotContains(response, '2.00')  # consumable only price is not shown
        self.assertNotContains(response, 'Consommable')

    def test_prices_can_be_iframed(self):
        response = self.client.get(reverse('legacy:prices'))
        self.assertNotIn('X-Frame-Options', response.headers)
        # other pages are still protected against framing
        response = self.client.get(reverse('legacy:items2'))
        self.assertEqual(response.headers.get('X-Frame-Options'), 'DENY')

    def test_legacy_cors_restricted_to_fablog(self):
        for url in (
            reverse('legacy:user', args=('1234',)),
            reverse('legacy:user2', args=('1234',)),
            reverse('legacy:usage', args=('resource', 'vis', '0.1')),
            reverse('legacy:items'),
            reverse('legacy:items2'),
            reverse('legacy:projects', args=('vis',)),
            reverse('legacy:check', args=('keykey', 'member@fablab')),
        ):
            response = self.client.get(url)
            self.assertEqual(
                response.headers.get('Access-Control-Allow-Origin'),
                'https://fablog.fablabsion.ch',
            )
            self.assertIn('Origin', response.headers.get('Vary', ''))

        response = self.client.get(reverse('legacy:prices'))
        self.assertNotIn('Access-Control-Allow-Origin', response.headers)

    def test_prices_excludes_canteen(self):
        cat = ResourceCategory.objects.create(name='Boissons, snacks', parent=None)
        sub = ResourceCategory.objects.create(name='Bières', parent=cat)
        widget = ResourceWidget.objects.first()
        unit = ResourceUnit.objects.first()
        Resource.objects.create(name='Café', slug='cafe', price_member=1, price_not_member=1,
                                price_consumable_only=1, category=cat, widget=widget, unit=unit)
        Resource.objects.create(name='Bière', slug='biere', price_member=3, price_not_member=3,
                                price_consumable_only=3, category=sub, widget=widget, unit=unit)

        response = self.client.get(reverse('legacy:prices'))
        self.assertEqual([c['name'] for c in response.context['categories']], ['cat20'])
        self.assertNotContains(response, 'Boissons')
        self.assertNotContains(response, 'Bière')

    def test_prices_wood_price_range(self):
        cat = ResourceCategory.objects.create(name='Bois', parent=None)
        widget = ResourceWidget.objects.first()
        unit = ResourceUnit.objects.first()
        for price in (2, 5.5, 1.5):
            Resource.objects.create(name=f'Bois {price}', slug=f'bois-{price}', price_member=price,
                                    price_not_member=price + 1, price_consumable_only=0, category=cat,
                                    widget=widget, unit=unit)

        response = self.client.get(reverse('legacy:prices'))
        section = [c for c in response.context['categories'] if c['name'] == 'Bois'][0]
        self.assertEqual(section['resources'], [{'name': 'Bois', 'note': 'selon taille et type', 'unit': 'unit',
                                                 'price_member': '1.50 – 5.50',
                                                 'price_non_member': '2.50 – 6.50'}])
        self.assertContains(response, '1.50 – 5.50')
        self.assertContains(response, '(selon taille et type)')
        self.assertNotContains(response, 'Bois 2')

    def test_prices_wood_grouped_outside_wood_category(self):
        # wood tiers are grouped by name wherever they are, other resources stay in place
        cat = ResourceCategory.objects.create(name='Matériaux', parent=None)
        widget = ResourceWidget.objects.first()
        unit = ResourceUnit.objects.first()
        for name, price in (('Plexi', 7), ('Bois 3.-', 3), ('Boisson', 2), ('bois 1.50', 1.5), ('Carton', 1)):
            Resource.objects.create(name=name, slug=name, price_member=price, price_not_member=price,
                                    price_consumable_only=0, category=cat, widget=widget, unit=unit)

        response = self.client.get(reverse('legacy:prices'))
        section = [c for c in response.context['categories'] if c['name'] == 'Matériaux'][0]
        self.assertEqual([r['name'] for r in section['resources']], ['Plexi', 'Bois', 'Boisson', 'Carton'])
        self.assertEqual(section['resources'][1]['price_member'], '1.50 – 3.00')
        self.assertEqual(section['resources'][1]['note'], 'selon taille et type')

    def test_prices_excludes_animateurs(self):
        cat = ResourceCategory.objects.create(name='Animateurs - Caisse', parent=None)
        sub = ResourceCategory.objects.create(name='sub', parent=cat)
        widget = ResourceWidget.objects.first()
        unit = ResourceUnit.objects.first()
        Resource.objects.create(name='hidden', slug='hidden', price_member=1, price_not_member=1,
                                price_consumable_only=1, category=cat, widget=widget, unit=unit)
        Resource.objects.create(name='hidden-sub', slug='hidden-sub', price_member=1, price_not_member=1,
                                price_consumable_only=1, category=sub, widget=widget, unit=unit)

        response = self.client.get(reverse('legacy:prices'))
        self.assertEqual([c['name'] for c in response.context['categories']], ['cat20'])
        self.assertNotContains(response, 'Animateurs')
        self.assertNotContains(response, 'hidden')

    def test_items2(self):
        url = reverse('legacy:items2')
        response = self.client.get(url)
        print(response.content)
        self.assertJSONEqual(force_str(response.content),
                             [{"type": "category",
                               "name": "root",
                               "items": [
                                   {"type": "category",
                                    "name": "cat20",
                                    "items": [
                                        {"type": "category",
                                         "name": "cat21",
                                         "items": [
                                             {"type": "resource", "slug": "resource", "name": "resource",
                                              "widget": "widget", "unit": "unit", "price_member": "3.00",
                                              "price_non_member": "4.00", "price_consumable_only": "2.00"}
                                         ]}
                                    ]}
                               ]}
                              ])