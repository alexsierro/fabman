import datetime
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from members import statistics
from members.models import Member
from members.signals import member_post_save
from invoicing.models import Invoice, Credit, Usage, Resource


class MemberOverviewTest(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user('staff', is_staff=True)
        self.client.force_login(self.staff)
        self.member = Member.objects.create(name='Overview', surname='Member', is_staff=True, is_committee=True)
        self.url = reverse('show_members', args=[self.member.pk])

    def test_admin_layout_and_empty_state(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'admin/base_site.html')
        self.assertContains(response, 'No open invoices for this member.')
        self.assertContains(response, 'aria-label="Animator"')
        self.assertContains(response, 'aria-label="Committee"')
        self.assertContains(response, 'aria-label="Can open the cash drawer"')
        self.assertContains(response, reverse('admin:members_member_change', args=[self.member.pk]))
        self.assertEqual(response.context['total_due'], Decimal(0))
        self.assertIn('available_apps', response.context)

    def test_only_open_member_invoices_and_net_total(self):
        open_invoice = Invoice.objects.create(member=self.member, invoice_number=42, amount=100,
                                             amount_deduction_cash=20, amount_deduction_machine=10,
                                             status='rappel1')
        for number, status in ((43, 'paid'), (44, 'cancelled')):
            Invoice.objects.create(member=self.member, invoice_number=number, amount=500, status=status)
        other = Member.objects.create(name='Other', surname='Member')
        Invoice.objects.create(member=other, invoice_number=45, amount=300)

        response = self.client.get(self.url)

        self.assertEqual(response.context['invoices'], [open_invoice])
        self.assertEqual(response.context['total_due'], Decimal('70'))
        self.assertContains(response, '1er rappel')
        self.assertContains(response, reverse('show_pdf_invoice', args=[42]))
        self.assertContains(response, f'data-preview="{reverse("show_invoice", args=[42])}"')
        self.assertContains(response, reverse('show_detailed_pdf_invoice', args=[42]))
        self.assertTemplateUsed(response, 'admin/invoice_preview_script.html')

    def test_resigned_member_and_missing_contact_details(self):
        self.member.date_resigned = datetime.date(2026, 1, 1)
        self.member.save()

        response = self.client.get(self.url)

        self.assertContains(response, 'Resigned on 01.01.2026')
        self.assertNotContains(response, 'None')

    def test_missing_member_is_404(self):
        response = self.client.get(reverse('show_members', args=[999999]))
        self.assertEqual(response.status_code, 404)

    def test_credit_recap(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'No credit for this member.')

        now = timezone.now()
        machine = Resource.objects.create(name='Laser', slug='laser', price_member=10, price_not_member=10,
                                          price_consumable_only=10, payable_by_animation_hours=True)
        Credit.objects.create(member=self.member, amount=100, credit_type='machine', comment='Forfait')
        Credit.objects.create(member=self.member, amount=30, credit_type='cash', valid_to=now + datetime.timedelta(days=10))
        Credit.objects.create(member=self.member, amount=40, credit_type='cash', valid_from=now + datetime.timedelta(days=5))
        Credit.objects.create(member=self.member, amount=15, credit_type='cash', valid_to=now - datetime.timedelta(days=1))
        Usage.objects.create(member=self.member, resource=machine, qty=2)

        response = self.client.get(self.url)

        credits = response.context['credits']
        totals = {total['label']: (total['available'], total['pending']) for total in credits['totals']}
        self.assertEqual(totals, {'Machine': (80, 20), 'Cash': (30, 0)})
        self.assertContains(response, 'CHF 20.00 reserved for usages not invoiced yet')
        self.assertEqual(credits['expired_unused'], 15)
        self.assertContains(response, 'expired unused')
        self.assertContains(response, '1 used up or expired credit<')

        # the credit valid now expiring within the window has a badge, not the one starting later nor the unlimited
        self.assertEqual({credit.amount: getattr(credit, 'expires', None) for credit in credits['usable']},
                         {30: 'in 10 days', 40: None, 100: None})
        self.assertContains(response, 'class="credit-expiry"')
        self.assertContains(response, 'Expires in 10 days')
        self.assertNotContains(response, 'credit-expiry soon')

    def test_credit_expiring_soon_badge(self):
        Credit.objects.create(member=self.member, amount=50, credit_type='cash',
                              valid_to=timezone.now() + datetime.timedelta(days=1))

        response = self.client.get(self.url)

        self.assertContains(response, 'class="credit-expiry soon"')
        self.assertContains(response, 'Expires tomorrow')

    def test_non_staff_and_anonymous_are_denied(self):
        self.client.force_login(User.objects.create_user('regular'))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 403)


class MemberAdminBadgesTest(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin'))

    def test_role_and_cash_drawer_indicators(self):
        for animator in (False, True):
            for committee in (False, True):
                for cash_permission in (False, True):
                    with self.subTest(animator=animator, committee=committee, cash_permission=cash_permission):
                        member = Member.objects.create(
                            name='Name', surname='Surname', is_staff=animator,
                            is_committee=committee, is_allowed_to_open_cash_register=cash_permission)

                        response = self.client.get(reverse('admin:members_member_changelist'))

                        self.assertEqual(response.status_code, 200)
                        self.assertContains(response, 'members/admin/member_badges.css')
                        self.assertContains(response, 'column-member_type')
                        self.assertContains(response, '<td class="field-member_type">Membre</td>', html=True)
                        self.assertNotContains(response, 'column-member_badges')
                        self.assertContains(response, 'class="member-actions"')
                        self.assertIn('member-badges', response.context['cl'].model_admin.members_actions(
                            response.context['cl'].result_list[0]))
                        self.assertContains(response, 'aria-label="Animator"', count=int(animator))
                        self.assertContains(response, 'aria-label="Committee"', count=int(committee))
                        self.assertContains(response, 'aria-label="Can open the cash drawer"',
                                            count=int(animator or cash_permission))
                        self.assertContains(response, reverse('admin:members_member_change', args=[member.pk]))
                        member.delete()


class MemberAdminResignationFilterTest(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser('admin'))
        self.url = reverse('admin:members_member_changelist')
        self.active = Member.objects.create(name='Active', surname='Member')
        self.resigned = Member.objects.create(name='Resigned', surname='Member',
                                              date_resigned=datetime.date(2026, 1, 1))

    def test_default_hides_resigned_members(self):
        response = self.client.get(self.url)
        self.assertQuerySetEqual(response.context['cl'].result_list, [self.active])
        self.assertContains(response, 'Not resigned')

    def test_can_show_all_or_only_resigned(self):
        for value, expected in (('all', [self.active, self.resigned]), ('resigned', [self.resigned])):
            with self.subTest(value=value):
                response = self.client.get(self.url, {'resignation': value})
                self.assertQuerySetEqual(response.context['cl'].result_list, expected)

    def test_search_and_other_filters_preserve_default(self):
        response = self.client.get(self.url, {'q': 'Member', 'subscription_status__exact': 'subscribing'})
        self.assertQuerySetEqual(response.context['cl'].result_list, [self.active])

    def test_resigned_member_change_page_remains_accessible(self):
        response = self.client.get(reverse('admin:members_member_change', args=[self.resigned.pk]))
        self.assertEqual(response.status_code, 200)


class MemberStatisticsTest(TestCase):
    def setUp(self):
        self.url = reverse('admin:members_member_statistics')
        d = datetime.date
        # without a date added: counted from the first usage, or from the start of the history without usage
        before = Member.objects.create(name='Before', surname='History', date_added=None)
        resource = Resource.objects.create(name='Laser', slug='laser', price_member=10, price_not_member=10,
                                           price_consumable_only=10)
        for usage_date in (datetime.datetime(2025, 6, 1, 12), datetime.datetime(2025, 2, 20, 12)):
            Usage.objects.create(member=before, resource=resource, qty=1, date=timezone.make_aware(usage_date))
        Member.objects.create(name='Unknown', surname='Start', date_added=None)
        Member.objects.create(name='Joined', surname='January', date_added=d(2025, 1, 15))
        Member.objects.create(name='Left', surname='March', date_added=d(2025, 2, 10), date_resigned=d(2025, 3, 5))
        Member.objects.create(name='Student', surname='Member', member_type='etudiant', date_added=d(2026, 1, 1))
        for member_type in statistics.NON_MEMBER_TYPES:
            Member.objects.create(name='Non', surname=member_type, member_type=member_type, date_added=d(2025, 1, 1))

    def test_monthly_counts_and_years(self):
        result = statistics.statistics(today=datetime.date(2026, 1, 20))

        self.assertEqual([(point.date, point.count) for point in result['points']][:4], [
            (datetime.date(2025, 1, 31), 2),
            (datetime.date(2025, 2, 28), 4),
            (datetime.date(2025, 3, 31), 3),
            (datetime.date(2025, 4, 30), 3),
        ])
        self.assertEqual(len(result['points']), 13)
        # the current month is counted up to today
        self.assertEqual((result['points'][-1].date, result['points'][-1].count), (datetime.date(2026, 1, 20), 4))
        self.assertEqual(result['current_count'], 4)
        self.assertEqual(result['from_first_usage'], 1)
        self.assertEqual(result['unknown_start'], 1)
        self.assertEqual([(row.year, row.joined, row.resigned, row.count) for row in result['years']],
                         [(2026, 1, 0, 4), (2025, 3, 1, 3)])
        self.assertEqual([tick['label'] for tick in result['chart']['x_ticks']], [2025, 2026])

    def test_member_type_filter(self):
        today = datetime.date(2026, 1, 20)
        self.assertEqual(statistics.statistics(statistics.ALL_MEMBER_TYPES, today)['current_count'], 9)
        self.assertEqual(statistics.statistics('etudiant', today)['current_count'], 1)
        self.assertEqual(statistics.statistics('no_member', today)['current_count'], 1)

    def test_no_known_date(self):
        Usage.objects.all().delete()
        Member.objects.all().delete()
        Member.objects.create(name='Without', surname='Date', date_added=None)
        result = statistics.statistics()
        self.assertEqual(result['points'], [])
        self.assertIsNone(result['chart'])
        self.assertEqual(result['current_count'], 1)

    def test_admin_page(self):
        self.client.force_login(User.objects.create_superuser('admin'))

        response = self.client.get(self.url, {'member_type': 'unknown'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['member_type'], '')
        self.assertContains(response, 'Members: Membre, Etudiant, AVS, AI, Passif, Angel</option>')
        self.assertContains(response, '<polyline class="line"')
        self.assertContains(response, 'id="members-chart-points"')

        response = self.client.get(self.url, {'member_type': 'etudiant'})
        self.assertEqual(response.context['member_type'], 'etudiant')

        response = self.client.get(reverse('admin:members_member_changelist'))
        self.assertContains(response, self.url)

    def test_non_staff_is_denied(self):
        self.client.force_login(User.objects.create_user('member'))
        response = self.client.get(self.url, follow=True)
        self.assertRedirects(response, f"{reverse('two_factor:login')}?next={self.url}")

    def test_staff_without_view_permission_is_denied(self):
        self.client.force_login(User.objects.create_user('staff', is_staff=True))
        self.assertEqual(self.client.get(self.url).status_code, 403)


class VisaLowercaseTest(TestCase):

    def test_visa_is_saved_lowercase(self):
        member = Member.objects.create(name='A', surname='A', visa=' AbC ')
        member.refresh_from_db()
        self.assertEqual(member.visa, 'abc')

    def test_blank_visa_is_saved_as_none(self):
        member = Member.objects.create(name='A', surname='A', visa='  ')
        member.refresh_from_db()
        self.assertIsNone(member.visa)

    def test_full_clean_lowercases_visa(self):
        member = Member(name='A', surname='A', visa='XYZ', subscription_status='active')
        member.full_clean()
        self.assertEqual(member.visa, 'xyz')

    def test_uppercase_visa_rejected_by_database(self):
        member = Member.objects.create(name='A', surname='A', visa='abc')
        with self.assertRaises(IntegrityError):
            Member.objects.filter(pk=member.pk).update(visa='ABC')


@patch('members.signals.settings.KEYCLOAK_ENABLED', True)
@patch.dict('os.environ', {'GITHUB_ACTIONS': ''})
@patch('members.signals.keycloak_admin.create_or_update_user')
class KeycloakSignalTest(TestCase):

    def test_member_without_visa_is_not_synced(self, create_or_update_user):
        member = Member(name='A', surname='A', visa=None)
        member_post_save(None, member, created=False)
        create_or_update_user.assert_not_called()

    def test_member_with_visa_is_synced(self, create_or_update_user):
        member = Member(name='A', surname='B', visa='abc', mail='a@b.ch', member_type='membre')
        member_post_save(None, member, created=False)
        create_or_update_user.assert_called_once_with('abc', 'B', 'A', 'a@b.ch', ['membres'], enabled=True)


class RegistrationDisabledTest(TestCase):

    def test_registration_endpoints_return_404(self):
        self.assertEqual(self.client.get('/members/inscriptions/new/').status_code, 404)
        self.assertEqual(
            self.client.post('/members/inscriptions/new/', {'name': 'Bot', 'surname': 'User'}).status_code,
            404,
        )
        self.assertEqual(self.client.get('/members/inscriptions/new/infos/').status_code, 404)
        self.assertEqual(Member.objects.count(), 0)
