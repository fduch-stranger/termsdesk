"""IT-only account provisioning with atomic attribution; no web equivalent."""
import os, secrets
from pathlib import Path
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from contract_app.models import AuditEvent
from contract_app.access import PILOT_GROUP, ROLE_GROUPS
from contract_app.services import lock_domain

class Command(BaseCommand):
    help='Provision a named account through an attributed IT administration job.'
    def add_arguments(self,p):
        p.add_argument('--target',required=True)
        p.add_argument('--action',choices=['create','grant','revoke','reset'],required=True)
        p.add_argument('--role',choices=list(ROLE_GROUPS),required=True)
        p.add_argument('--reason',required=True)
        p.add_argument('--approval-ref',required=True)
    @transaction.atomic
    def handle(self,*args,**o):
        operator=os.environ.get('IT_OPERATOR_SUBJECT');job=os.environ.get('IT_JOB_UID')
        if not operator or not operator.strip() or not job or not job.strip():raise CommandError('Trusted IT launcher attribution is required.')
        if not o['target'].strip() or not o['reason'].strip() or not o['approval_ref'].strip():raise CommandError('Target, reason and approval reference are required.')
        lock_domain()
        password=None;User=get_user_model()
        if o['action']=='create':
            if User.objects.filter(username=o['target']).exists():raise CommandError('Account already exists.')
            password=secrets.token_urlsafe(24);user=User.objects.create_user(username=o['target'],password=password)
        else:
            try:user=User.objects.select_for_update().get(username=o['target'])
            except User.DoesNotExist:raise CommandError('Account does not exist.')
        pilot,_=Group.objects.get_or_create(name=PILOT_GROUP);role,_=Group.objects.get_or_create(name=ROLE_GROUPS[o['role']])
        if o['action'] in {'create','grant'}:user.groups.add(pilot,role)
        if o['action']=='revoke':user.groups.remove(role)
        if o['action']=='reset':password=secrets.token_urlsafe(24);user.set_password(password);user.save(update_fields=['password'])
        AuditEvent.objects.create(actor_identifier=operator,action='account.'+o['action'],object_id=str(user.pk),references={'approver_reference':o['approval_ref'],'target':str(user.pk),'role':o['role'],'reason':o['reason'],'job_uid':job})
        if password:
            destination=os.environ.get('IT_CREDENTIAL_DELIVERY_DIR')
            if not destination:raise CommandError('IT one-time credential delivery directory is required.')
            root=Path(destination).resolve()
            if not root.is_dir():raise CommandError('IT credential delivery directory is unavailable.')
            # Never put account input in a filesystem path; credential file is exclusive and private.
            path=root/(secrets.token_hex(16)+'.txt')
            with open(path,'x',opener=lambda p,f:os.open(p,f,0o600)) as f:f.write('Username: '+user.username+'\nPassword: '+password+'\n')
            self.stdout.write('Credential delivered to the IT-controlled local directory; remove after secure delivery.')
        self.stdout.write('Account change recorded.')
