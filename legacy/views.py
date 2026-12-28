from functools import wraps
import math
import re
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse, Http404
from django.shortcuts import get_object_or_404, render
from django.utils.cache import patch_vary_headers
from django.views.decorators.clickjacking import xframe_options_exempt
from unidecode import unidecode

from invoicing.models import Resource, Usage, ResourceCategory
from invoicing.tariff import PRICE_MEMBER, PRICE_NON_MEMBER, PRICE_CONSUMABLE_ONLY
from legacy.models import CheckKey
from members.models import Member, Project, ProjectCard
from fabman.settings import MEDIA_URL


def allow_fablog_origin(func):
    @wraps(func)
    def inner(*args, **kwargs):
        response = func(*args, **kwargs)
        response['Access-Control-Allow-Origin'] = settings.LEGACY_CORS_ALLOWED_ORIGIN
        patch_vary_headers(response, ('Origin',))
        return response

    return inner


@allow_fablog_origin
def user(request, uid):
    member = Member.objects.filter(rfid=uid).first()
    if member:
        return HttpResponse(member.visa)

    project_card = ProjectCard.objects.filter(rfid=uid).first()
    if project_card:
        return HttpResponse(f'{project_card.project.name}@{project_card.project.member.visa}')

    raise Http404()


@allow_fablog_origin
def user2(request, uid):
    member = Member.objects.filter(rfid=uid).first()
    if member:
        response = {'visa': member.visa, 'animateur': member.is_staff or member.is_allowed_to_open_cash_register, 'tariff': member.get_tariff}
        return JsonResponse(response)

    project_card = ProjectCard.objects.filter(rfid=uid).first()
    if project_card:
        member = project_card.project.member
        visa = f'{project_card.project.name}@{member.visa}'
        response = {'visa': visa, 'animateur': False, 'tariff': member.get_tariff}
        return JsonResponse(response)

    raise Http404()

MAX_USAGE_QTY = Decimal('10000')
MAX_USAGE_TOTAL_PRICE = Decimal('10000')  # Usage.total_price is DecimalField(max_digits=6, decimal_places=2)


def _resource_unit_price(resource, member):
    tariff = member.get_tariff
    if tariff == PRICE_MEMBER:
        return resource.price_member
    if tariff == PRICE_CONSUMABLE_ONLY:
        return resource.price_consumable_only
    return resource.price_not_member


@allow_fablog_origin
def usage(request, resource, visa, time, project=None):
    try:
        parsed_time = Decimal(time)
    except InvalidOperation:
        return HttpResponseBadRequest('Invalid time')

    if not parsed_time.is_finite() or parsed_time <= 0:
        return HttpResponseBadRequest('Time must be a finite positive number')

    resource = get_object_or_404(Resource, slug=resource)
    member = Member.objects.filter(visa=visa).first()

    if member is None:
        # try to find a project@visa structure, useful for ProjectCard
        splitted = visa.rsplit('@', 1)
        if len(splitted) == 2:
            visa = splitted[1]
            project = splitted[0]
            member = get_object_or_404(Member, visa=visa)
        else:
            raise Http404()

    if project:
        project = get_object_or_404(Project, member=member, name=project)

    qty = parsed_time / Decimal(resource.logger_multiplier)
    qty_float = float(qty)
    if (
        not qty.is_finite()
        or not math.isfinite(qty_float)
        or qty_float <= 0
        or qty > MAX_USAGE_QTY
        or abs(Decimal(_resource_unit_price(resource, member)) * qty) >= MAX_USAGE_TOTAL_PRICE
    ):
        return HttpResponseBadRequest('Time out of allowed range')

    Usage.objects.create(resource=resource, member=member, project=project, qty=qty, total_price=0)

    return HttpResponse("ok")


@allow_fablog_origin
def items(request):
    categories = ResourceCategory.objects.all()

    ret = []

    for category in categories:

        resources = Resource.objects.filter(category=category).exclude(widget=None)

        category_items = []

        for resource in resources:
            item = {
                'slug': resource.slug,
                'name': resource.name,
                'type': resource.widget.name,
                'unit': resource.unit.name,
                'price_member': resource.price_member,
                'price_non_member': resource.price_not_member,
            }

            if resource.on_submit:
                item['on_submit'] = resource.on_submit

            category_items.append(item)

        if len(category_items) > 0:
            entry = {'category': category.name, 'items': category_items}
            ret.append(entry)

    return JsonResponse(ret, safe=False)


def fill_category(request, category, list):
    # recursively fill the category with subcategories and items
    name = category.name if category else 'root'
    entry = {'type': 'category', 'name': name}

    if category and category.image:
        if category.image.image:
            domain = request.get_host()
            entry['image'] = domain + MEDIA_URL + str(category.image.image)
            if category.image.layout:
                entry['layout'] = category.image.layout

    category_items = []

    sub_categories = ResourceCategory.objects.filter(parent=category)
    for subcategory in sub_categories:
        # do not include empty subcategories
        if (Resource.objects.filter(category=subcategory).exclude(widget=None).exists()
                or ResourceCategory.objects.filter(parent=subcategory).exists()):
            fill_category(request, subcategory, category_items)

    if category:  # avoid resources without category to be mapped with root category
        resources = Resource.objects.filter(category=category).exclude(widget=None)
        for resource in resources:
            item = {
                'type': 'resource',
                'slug': resource.slug,
                'name': resource.name,
                'widget': resource.widget.name,
                'unit': resource.unit.name if resource.unit else '',
                PRICE_MEMBER: resource.price_member,
                PRICE_NON_MEMBER: resource.price_not_member,
                PRICE_CONSUMABLE_ONLY: resource.price_consumable_only
            }

            if resource.image:
                if resource.image.image:
                    domain = request.get_host()
                    item['image'] = domain + MEDIA_URL + str(resource.image.image)
                    if resource.image.layout:
                        item['layout'] = resource.image.layout

            if resource.on_submit:
                item['on_submit'] = resource.on_submit

            category_items.append(item)

    entry['items'] = category_items
    list.append(entry)


@allow_fablog_origin
def items2(request):
    list = []
    fill_category(request, None, list)
    return JsonResponse(list, safe=False)

# categories (with their subcategories) left out of the price list, matched on the start of the name:
# animators' cash register is internal, the canteen (drinks, snacks) is not part of the lab's prices
PRICES_EXCLUDED_CATEGORIES = ('animateurs', 'boissons')

# resources that are price tiers of a single article ("Bois 2.-", "Bois 3,5.-", ...), whatever their category:
# shown as one row with a price range. Matched on the first word of the name, so "Boissons" is not wood.
PRICE_RANGE_GROUPS = [
    (re.compile(r'bois\b', re.IGNORECASE), 'Bois', 'selon taille et type'),
]


def price_range(values):
    low, high = min(values), max(values)
    return f'{low} – {high}' if low != high else f'{low}'


def group_resources(name, note, resources):
    units = {resource['unit'] for resource in resources}
    return {
        'name': name,
        'note': note,
        'unit': units.pop() if len(units) == 1 else '',
        PRICE_MEMBER: price_range([resource[PRICE_MEMBER] for resource in resources]),
        PRICE_NON_MEMBER: price_range([resource[PRICE_NON_MEMBER] for resource in resources]),
    }


def group_price_ranges(resources):
    # replace each group of price tiers by a single row, placed where the group's first resource was
    rows = list(resources)
    for pattern, name, note in PRICE_RANGE_GROUPS:
        members = [resource for resource in rows if pattern.match(resource['name'].strip())]
        if members:
            position = rows.index(members[0])
            rows = [resource for resource in rows if resource not in members]
            rows.insert(position, group_resources(name, note, members))
    return rows


def price_category(entry, depth):
    # keep the items2 tree structure, minus excluded categories; returns None when nothing is left to show
    resources = group_price_ranges(item for item in entry['items'] if item['type'] == 'resource')

    subcategories = [price_category(item, depth + 1) for item in entry['items']
                     if item['type'] == 'category'
                     and not item['name'].strip().lower().startswith(PRICES_EXCLUDED_CATEGORIES)]
    subcategories = [subcategory for subcategory in subcategories if subcategory]

    if not resources and not subcategories:
        return None

    return {
        'name': entry['name'],
        'heading': min(depth + 1, 6),  # top level categories are h2
        'resources': resources,
        'categories': subcategories,
    }


@xframe_options_exempt  # public, read-only page meant to be embedded (e.g. on fablabsion.ch)
def prices(request):
    tree = []
    fill_category(request, None, tree)

    root = price_category(tree[0], 0)
    categories = root['categories'] if root else []

    return render(request, 'legacy/prices.html', {'categories': categories})


@allow_fablog_origin
def check(request, api_key, email):
    if CheckKey.objects.filter(key=api_key).first() is None:
        raise PermissionDenied()

    def clean(text):
        return unidecode(re.sub('\W+', '', text).lower())
        pass

    response = 'not a member'

    if Member.objects.filter(mail=email).exists():
        response = "ok"

    return HttpResponse(response)


@allow_fablog_origin
def projects(request, visa):
    user = Member.objects.filter(visa=visa).first()
    if user:
        projects = [project.name for project in Project.objects.filter(member=user)]
    else:
        projects = []

    return JsonResponse(projects, safe=None)
