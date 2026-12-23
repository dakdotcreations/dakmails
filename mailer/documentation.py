"""Public integration resources. Keep these independent of dashboard data."""
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_safe

from .api import api
from .models import Email
from .views import router


def origin(request):
    return request.build_absolute_uri('/').rstrip('/')


@router.route('docs')
@require_safe
def docs(request):
    return render(request, 'mailer/docs.html', {'title': 'API guide', 'origin': origin(request)})


@require_safe
def agent_guide(request):
    return render(request, 'mailer/llms.txt', {'origin': origin(request)},
                  content_type='text/plain; charset=utf-8')


@require_safe
def openapi(request):
    schema = api.get_openapi_schema(path_prefix='/api/v1/')
    schema['servers'] = [{'url': origin(request)}]
    schemas = schema['components']['schemas']
    schemas['Submission'].update(
        description='Use an assigned sender. Maximum 50 recipients across to, cc and bcc. '
                    'Send at least one nonblank body. Maximum JSON size 1 MiB.',
        anyOf=[{'required': [field], 'properties': {field: {'pattern': r'\S'}}}
               for field in ('text', 'html')],
    )
    for model in ('Receipt', 'Detail'):
        schemas[model]['properties']['status']['enum'] = Email.Status.values

    send = schema['paths']['/api/v1/emails']['post']
    lookup = schema['paths']['/api/v1/emails/{id}']['get']
    send['parameters'].append({
        'in': 'header', 'name': 'Idempotency-Key', 'required': False,
        'schema': {'type': 'string', 'pattern': '^[!-~]{1,128}$'},
        'description': 'Reuse for the same application, logical email and unchanged payload.',
    })
    send['responses'][202]['description'] = 'Accepted for processing or current receipt on replay.'
    lookup['description'] = 'Application-scoped status. Sent means SES accepted the message.'
    for operation in (send, lookup):
        operation['responses'].update({
            '401': {'description': 'Invalid key or inactive application'},
            '422': {'description': 'Validation error'},
        })
    send['responses'].update({
        '400': {'description': 'Malformed request or invalid idempotency key'},
        '403': {'description': 'Unauthorized sender domain'},
        '409': {'description': 'Idempotency key reused with different content'},
        '413': {'description': 'Request exceeds 1 MiB'},
    })
    lookup['responses']['404'] = {'description': 'Email unavailable to this application'}
    return JsonResponse(schema)
