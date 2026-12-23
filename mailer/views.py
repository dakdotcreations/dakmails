from datetime import UTC, datetime, time, timedelta

from django import forms
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.paginator import Paginator
from django.core.validators import DomainNameValidator
from django.db import transaction
from django.db.models import Count, Q
from django.db.models.functions import TruncDate
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache

from scaffold.registrar import Registrar
from . import ses
from .models import ApiKey, Application, Domain, Email
from .processing import notify_worker

router = Registrar(namespace='mail')


def page(path):
    def register(view):
        protected = staff_member_required(never_cache(view), login_url='account_login')
        return router.route(path)(protected)
    return register


def show(request, template, title, **context):
    return render(request, f'mailer/{template}.html', {'title': title, **context})


def recent():
    return Email.objects.select_related('application').defer('text', 'html')


@page('')
def overview(request):
    totals = Email.objects.aggregate(
        Total=Count('pk'), Queued=Count('pk', filter=Q(status='queued')),
        Sent=Count('pk', filter=Q(status='sent')), Failed=Count('pk', filter=Q(status='failed')),
        Unknown=Count('pk', filter=Q(status='unknown')),
    )
    days = {'7': 7, '14': 14, '30': 30}.get(request.GET.get('days'), 14)
    start = timezone.localdate() - timedelta(days=days - 1)
    counts = dict(
        Email.objects.filter(created_at__gte=datetime.combine(start, time.min, tzinfo=UTC))
        .annotate(day=TruncDate('created_at'))
        .values('day')
        .annotate(volume=Count('id'))
        .order_by('day')
        .values_list('day', 'volume')
    )
    dates = [start + timedelta(days=i) for i in range(days)]
    peak = max(2, max(counts.values(), default=0))
    scale = peak + peak % 2
    series = [{
        'date': date, 'count': counts.get(date, 0),
        'x': round(i * 1000 / (days - 1), 2),
        'y': round(160 - counts.get(date, 0) * 160 / scale, 2),
    } for i, date in enumerate(dates)]
    return show(request, 'overview', 'Overview', totals=totals, items=recent()[:8],
                days=days, ranges=(7, 14, 30), series=series, scale=scale,
                midpoint=scale // 2, volume=sum(counts.values()),
                has_domains=Domain.objects.filter(verified=True, enabled=True).exists(),
                has_apps=Application.objects.exists())


class DomainForm(forms.ModelForm):
    class Meta:
        model = Domain
        fields = ['name']

    def clean_name(self):
        value = self.cleaned_data['name'].lower()
        DomainNameValidator(accept_idna=False)(value)
        if value.endswith('.'):
            raise forms.ValidationError('Omit the trailing dot.')
        return value


@page('domains')
def domains(request):
    form = DomainForm()
    if request.method == 'POST':
        action = request.POST.get('action')
        try:
            with transaction.atomic():
                if action == 'add':
                    form = DomainForm(request.POST)
                    if form.is_valid():
                        ses.refresh(form.save(), create=True)
                        return redirect('mail:domains')
                else:
                    domain = get_object_or_404(Domain.objects.select_for_update(), pk=request.POST['id'])
                    if action == 'refresh':
                        ses.refresh(domain)
                    elif action == 'toggle':
                        domain.enabled = not domain.enabled
                        domain.save(update_fields=['enabled'])
                    elif action == 'remove':
                        ses.remove(domain)
                        domain.delete()
                    return redirect('mail:domains')
        except ses.ERRORS:
            messages.error(request, 'SES request failed. Check credentials, region and permissions.')
    return show(request, 'domains', 'Domains', form=form, domains=Domain.objects.order_by('name'))


class AppForm(forms.ModelForm):
    class Meta:
        model = Application
        fields = ['name', 'description', 'domains', 'active']
        widgets = {'domains': forms.CheckboxSelectMultiple, 'description': forms.Textarea(attrs={'rows': 2})}


@page('applications')
def applications(request):
    return show(request, 'applications', 'Applications',
                apps=Application.objects.prefetch_related('domains').order_by('name'))


@page('applications/new')
@page('applications/<uuid:pk>')
def application(request, pk=None):
    app = get_object_or_404(Application, pk=pk) if pk else None
    form = AppForm(instance=app)
    token = None
    if request.method == 'POST':
        action = request.POST.get('action')
        if app and action == 'issue':
            token = ApiKey.issue(app)
        elif app and action == 'revoke':
            app.keys.filter(pk=request.POST['key'], revoked_at=None).update(revoked_at=timezone.now())
            return redirect('mail:application', pk)
        else:
            form = AppForm(request.POST, instance=app)
            if form.is_valid():
                return redirect('mail:application', form.save().pk)
    return show(request, 'application', app.name if app else 'New application',
                app=app, form=form, token=token)


class Filters(forms.Form):
    q = forms.CharField(required=False, max_length=200, label='Search', widget=forms.TextInput(
        attrs={'placeholder': 'Subject, sender or recipient', 'type': 'search'},
    ))
    application = forms.ModelChoiceField(Application.objects.all(), required=False, empty_label='All apps')
    status = forms.ChoiceField(choices=[('', 'All statuses'), *Email.Status.choices], required=False)
    date = forms.DateField(required=False, widget=forms.DateInput(attrs={'type': 'date'}))


@page('emails')
def emails(request):
    filters = Filters(request.GET)
    query = recent()
    if filters.is_valid():
        for field, value in filters.cleaned_data.items():
            if field == 'q' and value:
                query = query.filter(Q(subject__icontains=value) | Q(sender__icontains=value)
                                     | Q(to__icontains=value) | Q(cc__icontains=value)
                                     | Q(bcc__icontains=value))
            elif value:
                query = query.filter(**{'created_at__date' if field == 'date' else field: value})
    items = Paginator(query, 25).get_page(request.GET.get('page'))
    return show(request, 'emails', 'Emails', items=items, form=filters)


@page('emails/<uuid:pk>')
def detail(request, pk):
    item = get_object_or_404(Email, pk=pk)
    if request.method == 'POST':
        with transaction.atomic():
            if Email.objects.filter(pk=pk, status='failed', provider_id='').update(
                status='queued', retries=0, due=None, last_error='', updated_at=timezone.now(),
            ):
                notify_worker()
        return redirect('mail:detail', pk)
    return show(request, 'detail', 'Email details', item=item)


@page('docs')
def docs(request):
    return show(request, 'docs', 'API guide', origin=request.build_absolute_uri('/').rstrip('/'))
