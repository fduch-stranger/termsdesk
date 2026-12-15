from copy import deepcopy
from datetime import date
import pytest
from django.conf import settings
from django.contrib.auth.models import User,Group
from contract_app import services as s
from contract_app.models import Document,Supplier,StableTerm,TermRevision,AuditEvent
from contract_app.access import visible_agreements,visible_documents,require_role
from contract_app.domain_errors import Conflict,Forbidden,DomainError

pytestmark = pytest.mark.django_db

@pytest.fixture
def actors():
    result = {}
    for role in ('reviewer','reader','administrator'):
        user = User.objects.create_user(role)
        for group in ('termsdesk-pilot','termsdesk-'+role):
            user.groups.add(Group.objects.get_or_create(name=group)[0])
        result[role] = user
    return result


def setup_agreement(actor, number=1, supplier=None, document=None):
    a = s.create_agreement(actor,'Synthetic agreement '+str(number),'master')
    supplier = supplier or Supplier.objects.create(legal_entity=settings.FINANCE_WORKSPACE,vendor_account=str(number),display_name='Synthetic')
    a = s.assign_supplier(actor,a.pk,supplier.pk,a.revision)
    a = s.update_agreement(actor,a.pk,a.revision,effective_from='2026-01-01',open_ended_confirmed=True)
    doc = document or Document.objects.create(sha256=str(number).zfill(64),media_type='application/pdf',byte_size=100,local_blob_key='fixture',original_filename='synthetic.pdf',page_count=1,segments=['page:1'],parse_complete=True)
    s.attach_document(actor,a.pk,doc.pk,'source',a.revision)
    a.refresh_from_db()
    cit = s.create_citation(actor,doc.pk,{'kind':'pdf_page','page':1},'Synthetic evidence')
    env = {'schema_version':'0.2','typed_value':{'category':'other','source_wording':'Synthetic wording','conditions':[],'exclusions':[],'unresolved_fields':[{'path':'/effective_to','reason':'not_applicable','source_note':'Explicitly open ended'}],'label':'Synthetic','exact_text':'Synthetic wording','attributes':[],'rationale':'Unmapped synthetic clause'},'effective_from':'2026-01-01','effective_to':None,'scope':{key:{'kind':'all'} for key in ('items','stores','channels')},'citations':[{'citation_id':str(cit.pk)}]}
    return a,doc,env


def publish(actor,a,env):
    a.refresh_from_db()
    rev=s.create_term(actor,a.pk,env,a.revision)
    return s.validate_term(actor,rev.pk,rev.revision,None,confirm_absence=True)


def complete(actor,a):
    a.refresh_from_db()
    return s.confirm_completeness(actor,a.pk,a.revision)


def test_admin_has_no_content_or_validation(actors):
    a,doc,env=setup_agreement(actors['reviewer'])
    assert not visible_agreements(actors['administrator']).exists()
    assert not visible_documents(actors['administrator']).exists()
    with pytest.raises(Forbidden): s.create_agreement(actors['administrator'],'x','master')
    actors['reviewer'].groups.remove(Group.objects.get(name='termsdesk-pilot'))
    with pytest.raises(Forbidden): s.create_term(actors['reviewer'],a.pk,env,a.revision)


def test_attach_then_assign_cannot_cross_supplier(actors):
    actor=actors['reviewer']
    a,doc,_=setup_agreement(actor)
    b=s.create_agreement(actor,'Unassigned','master')
    s.attach_document(actor,b.pk,doc.pk,'source',b.revision)
    b.refresh_from_db()
    supplier=Supplier.objects.create(legal_entity='SYN',vendor_account='other',display_name='Synthetic Other')
    with pytest.raises(Conflict):s.assign_supplier(actor,b.pk,supplier.pk,b.revision)
    b.refresh_from_db()
    assert b.supplier_id is None


def test_snapshot_hides_drafts_and_metadata_and_retraction_is_immediate(actors):
    actor=actors['reviewer']; reader=actors['reader']
    a,doc,env=setup_agreement(actor)
    rev=publish(actor,a,env); complete(actor,a)
    new=deepcopy(env);new['typed_value']['exact_text']='SECRET DRAFT'
    draft=s.edit_term(actor,rev.pk,new,rev.revision)
    a.refresh_from_db();s.update_agreement(actor,a.pk,a.revision,title='SECRET TITLE');a.refresh_from_db()
    assert s.agreement_record(reader,a)['title'].startswith('Synthetic')
    result=s.dated_terms(reader,a.pk,'2026-02-01')
    assert result['review_pending'] and 'SECRET' not in str(result) and len(result['unconditional'])==1
    s.retract_term(actor,rev.stable_term_id,rev.pk,'Incorrect source interpretation')
    assert not s.dated_terms(reader,a.pk,'2026-02-01')['unconditional']
    assert TermRevision.objects.get(pk=rev.pk).status=='validated'


def test_stale_edit_and_competing_publication(actors):
    actor=actors['reviewer'];a,_,env=setup_agreement(actor)
    rev=publish(actor,a,env)
    draft=s.edit_term(actor,rev.pk,env,1)
    with pytest.raises(Conflict):s.edit_term(actor,rev.pk,env,1)
    with pytest.raises(Conflict):s.validate_term(actor,draft.pk,2,None,confirm_absence=True)
    s.validate_term(actor,draft.pk,2,rev.pk,confirm_absence=True)
    assert StableTerm.objects.get(pk=rev.stable_term_id).published_revision_id==draft.pk


def test_pending_successor_suppresses_old_and_date_boundaries(actors):
    actor=actors['reviewer'];reader=actors['reader']
    a,_,env=setup_agreement(actor);old=publish(actor,a,env);complete(actor,a)
    b,_,env2=setup_agreement(actor,2,a.supplier)
    env2['effective_from']='2026-03-01';env2['effective_to']='2026-04-01';env2['typed_value']['unresolved_fields']=[]
    new=publish(actor,b,env2)
    s.confirm_replacement(actor,old.stable_term_id,new.stable_term_id,'2026-03-01','2026-04-01',env['scope'],1,1)
    assert len(s.dated_terms(reader,a.pk,'2026-02-28')['unconditional'])==1
    result=s.dated_terms(reader,a.pk,'2026-03-01')
    assert not result['unconditional'] and result['pending_supersession']
    assert len(s.dated_terms(reader,a.pk,'2026-04-01')['unconditional'])==1
    with pytest.raises((Conflict,DomainError)):
        s.confirm_replacement(actor,new.stable_term_id,old.stable_term_id,'2026-03-01','2026-04-01',env['scope'],1,1)


def test_conditions_never_become_unqualified_match(actors):
    actor=actors['reviewer'];a,_,env=setup_agreement(actor)
    env['typed_value']['conditions']=['Only after written confirmation']
    publish(actor,a,env);complete(actor,a)
    result=s.dated_terms(actors['reader'],a.pk,'2026-02-01')
    assert not result['unconditional'] and len(result['conditional_unevaluated'])==1


def test_store_replacement_is_bounded_and_no_context_is_not_unqualified(actors):
    actor=actors['reviewer'];reader=actors['reader']
    a,_,env=setup_agreement(actor);old=publish(actor,a,env);complete(actor,a)
    b,_,env2=setup_agreement(actor,2,a.supplier)
    env2['scope']['stores']={'kind':'listed','values':['A']}
    new=publish(actor,b,env2)
    s.confirm_replacement(actor,old.stable_term_id,new.stable_term_id,'2026-01-01',None,env2['scope'],1,1)
    assert not s.dated_terms(reader,a.pk,'2026-02-01',store='A')['unconditional']
    assert len(s.dated_terms(reader,a.pk,'2026-02-01',store='B')['unconditional'])==1
    without_context=s.dated_terms(reader,a.pk,'2026-02-01')
    assert not without_context['unconditional'] and without_context['conflicts']


def test_edges_require_explicit_revocation_before_applicability_correction(actors):
    actor=actors['reviewer'];a,_,env=setup_agreement(actor)
    old=publish(actor,a,env)
    b,_,env2=setup_agreement(actor,2,a.supplier);new=publish(actor,b,env2)
    edge=s.confirm_replacement(actor,old.stable_term_id,new.stable_term_id,'2026-01-01',None,env['scope'],1,1)
    changed=deepcopy(env2);changed['effective_from']='2025-01-01'
    draft=s.edit_term(actor,new.pk,changed,1)
    with pytest.raises(Conflict):s.validate_term(actor,draft.pk,2,new.pk,confirm_absence=True)
    s.revoke_replacement(actor,edge.pk,1,'Correct source date')
    s.validate_term(actor,draft.pk,2,new.pk,confirm_absence=True)


@pytest.mark.django_db(transaction=True)
def test_postgresql_concurrent_publication_has_one_winner(actors):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from django.db import connections, connection
    assert connection.vendor == 'postgresql', 'This race must be verified on PostgreSQL.'
    actor=actors['reviewer'];a,_,env=setup_agreement(actor)
    rev=s.create_term(actor,a.pk,env,a.revision)
    barrier=Barrier(2)
    def attempt():
        try:
            thread_actor=User.objects.get(pk=actor.pk)
            barrier.wait(timeout=5)
            try:
                s.validate_term(thread_actor,rev.pk,rev.revision,None,confirm_absence=True)
                return 'published'
            except Conflict:
                return 'conflict'
        finally:
            connections.close_all()
    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes=list(workers.map(lambda _:attempt(),range(2)))
    assert sorted(outcomes)==['conflict','published']
    assert AuditEvent.objects.filter(action='term.validated',object_id=str(rev.pk)).count()==1


def test_account_disable_checked_at_commit_even_with_stale_user_object(actors):
    actor=actors['reviewer']
    User.objects.filter(pk=actor.pk).update(is_active=False)
    with pytest.raises(Forbidden):s.create_agreement(actor,'Synthetic','master')


def test_confirmed_family_aggregates_amendments_and_preserves_snapshot_visibility(actors):
    actor=actors['reviewer']; reader=actors['reader']
    master,_,env=setup_agreement(actor);old=publish(actor,master,env);complete(actor,master)
    amendment,_,env2=setup_agreement(actor,2,master.supplier)
    amendment=s.update_agreement(actor,amendment.pk,amendment.revision,kind='amendment')
    with pytest.raises(DomainError):publish(actor,amendment,env2)
    # No publication or positive reader membership from an unconfirmed addition.
    assert len(s.dated_terms(reader,master.pk,'2026-02-01')['unconditional'])==1
    amendment.refresh_from_db()
    amendment=s.confirm_parent(actor,amendment.pk,master.pk,amendment.revision,'2026-01-01')
    new=publish(actor,amendment,env2)
    s.confirm_replacement(actor,old.stable_term_id,new.stable_term_id,'2026-01-01',None,env['scope'],1,1)
    pending=s.dated_terms(reader,master.pk,'2026-02-01')
    assert not pending['unconditional'] and pending['pending_supersession']
    # Rejected earlier draft must be explicitly handled before completeness.
    for draft in TermRevision.objects.filter(agreement=amendment,status='draft'):
        if draft.stable_term_id != new.stable_term_id:
            s.reject_term(actor,draft.pk,draft.revision,'Superseded fixture proposal')
    amendment.refresh_from_db()
    rejected = list(TermRevision.objects.filter(agreement=amendment,status='rejected'))
    s.confirm_completeness(actor,amendment.pk,amendment.revision,dispositions=[{
        'stable_term_id':str(row.stable_term_id),'latest_revision_id':str(row.pk),
        'published_revision_id':None,'outcome':'discarded','note':'Duplicate synthetic proposal',
    } for row in rejected])
    result=s.dated_terms(reader,master.pk,'2026-02-01')
    assert [r['id'] for r in result['unconditional']]==[str(new.pk)]
    assert set(result['agreement_ids'])=={str(master.pk),str(amendment.pk)}
    assert s.dated_terms(reader,amendment.pk,'2026-02-01')['unconditional']==result['unconditional']


def test_confirmed_family_conflicts_excludes_unrelated_and_other_supplier(actors):
    actor=actors['reviewer']; reader=actors['reader']
    master,_,env=setup_agreement(actor);publish(actor,master,env);complete(actor,master)
    child,_,child_env=setup_agreement(actor,2,master.supplier)
    child=s.confirm_parent(actor,child.pk,master.pk,child.revision,'2026-01-01')
    publish(actor,child,child_env);complete(actor,child)
    unrelated,_,other_env=setup_agreement(actor,3,master.supplier);publish(actor,unrelated,other_env);complete(actor,unrelated)
    other_supplier,_,other_env=setup_agreement(actor,4);publish(actor,other_supplier,other_env);complete(actor,other_supplier)
    result=s.dated_terms(reader,master.pk,'2026-02-01')
    assert len(result['unconditional'])==2 and len(result['conflicts'])==1
    assert set(result['agreement_ids'])=={str(master.pk),str(child.pk)}
    master.refresh_from_db()
    record=s.agreement_record(actor,master)
    assert record['open_ended_confirmed'] and record['content_revision'] and record['review_pending']
    assert 'content_revision' not in s.agreement_record(reader,master)


def test_warning_snapshot_contains_only_explicitly_approved_locator_and_reason(actors):
    actor=actors['reviewer'];reader=actors['reader'];a,doc,env=setup_agreement(actor)
    env['typed_value']['source_wording']='PRIVATE UNRESOLVED DRAFT WORDING'
    draft=s.create_term(actor,a.pk,env,a.revision)
    a.refresh_from_db()
    with pytest.raises(DomainError):s.confirm_completeness(actor,a.pk,a.revision)
    warning={'stable_term_id':str(draft.stable_term_id),'citation_id':env['citations'][0]['citation_id'],'category':'other','reason':'ambiguous'}
    with pytest.raises(DomainError):s.confirm_completeness(actor,a.pk,a.revision,[warning,warning])
    with pytest.raises(DomainError):s.confirm_completeness(actor,a.pk,a.revision,[dict(warning,source_wording='SECRET')])
    s.confirm_completeness(actor,a.pk,a.revision,[warning])
    data=s.dated_terms(reader,a.pk,'2026-02-01')
    assert len(data['unresolved_warnings'])==1 and 'PRIVATE' not in str(data) and 'drafts' not in data
    assert data['unresolved_warnings'][0]['locator']=={'kind':'pdf_page','page':1}
    with pytest.raises(DomainError):s.create_citation(actor,doc.pk,{'kind':'pdf_page','page':1,'secret':'DRAFT'},'Evidence')


def test_reader_documents_do_not_expose_new_cross_agreement_attachment(actors):
    from contract_app.access import agreement_documents
    actor=actors['reviewer'];reader=actors['reader'];a,doc,env=setup_agreement(actor)
    publish(actor,a,env);complete(actor,a)
    b,other,env2=setup_agreement(actor,2,a.supplier);publish(actor,b,env2);complete(actor,b)
    a.refresh_from_db();s.attach_document(actor,a.pk,other.pk,'supporting',a.revision);a.refresh_from_db()
    assert set(agreement_documents(reader,a).values_list('id',flat=True))=={doc.pk}
    assert set(agreement_documents(actor,a).values_list('id',flat=True))=={doc.pk,other.pk}


def test_metadata_confirmation_is_strict_boolean(actors):
    actor=actors['reviewer'];a=s.create_agreement(actor,'Synthetic','master')
    with pytest.raises(DomainError):s.update_agreement(actor,a.pk,a.revision,open_ended_confirmed='false')


def test_parent_reassignment_invalidates_both_families(actors):
    actor=actors['reviewer'];first,_,env=setup_agreement(actor)
    second,_,_=setup_agreement(actor,2,first.supplier)
    child,_,_=setup_agreement(actor,3,first.supplier)
    child=s.confirm_parent(actor,child.pk,first.pk,child.revision,'2026-01-01')
    first.refresh_from_db();before=first.content_revision
    s.confirm_parent(actor,child.pk,second.pk,child.revision,'2026-01-01')
    first.refresh_from_db()
    assert first.content_revision==before+1


def test_storage_unavailable_blocks_publication_and_completeness(actors,monkeypatch):
    actor=actors['reviewer'];a,_,env=setup_agreement(actor)
    draft=s.create_term(actor,a.pk,env,a.revision)
    monkeypatch.setattr('contract_app.health.evidence_ready',lambda **kwargs:False)
    with pytest.raises(DomainError,match='storage is unavailable'):
        s.validate_term(actor,draft.pk,draft.revision,None,confirm_absence=True)
    a.refresh_from_db()
    with pytest.raises(DomainError,match='storage is unavailable'):
        s.confirm_completeness(actor,a.pk,a.revision,unresolved_warnings=[{'stable_term_id':str(draft.stable_term_id),'citation_id':env['citations'][0]['citation_id'],'category':'other','reason':'ambiguous'}])
    draft.refresh_from_db();assert draft.status=='draft'


@pytest.mark.parametrize('expected',[None,True,1.0,'1',0,-1])
def test_external_revision_counter_cannot_bypass_optimistic_lock(actors,expected):
    actor=actors['reviewer'];a,_,env=setup_agreement(actor)
    revision=a.revision
    with pytest.raises(DomainError,match='explicit positive integer'):
        s.update_agreement(actor,a.pk,expected,title='Must not save')
    with pytest.raises(DomainError,match='explicit positive integer'):
        s.create_term(actor,a.pk,env,expected)
    a.refresh_from_db();assert a.revision==revision and a.title!='Must not save'
    # Internal calls omit the private sentinel and continue to work normally.
    s.update_agreement(actor,a.pk,revision,title='Valid counter')


def test_retracted_snapshot_revision_never_resurrects_after_new_publication(actors):
    actor=actors['reviewer'];reader=actors['reader'];a,_,env=setup_agreement(actor)
    old=publish(actor,a,env);complete(actor,a)
    s.retract_term(actor,old.stable_term_id,old.pk,'Incorrect interpretation')
    new_env=deepcopy(env);new_env['typed_value']['exact_text']='New reviewed source correction'
    draft=s.edit_term(actor,old.pk,new_env,old.revision)
    s.validate_term(actor,draft.pk,draft.revision,None,confirm_absence=True)
    before_snapshot=s.dated_terms(reader,a.pk,'2026-02-01')
    assert not before_snapshot['unconditional'] and before_snapshot['review_pending']
    old.refresh_from_db();assert old.withdrawn_at is not None
    complete(actor,a)
    assert [x['id'] for x in s.dated_terms(reader,a.pk,'2026-02-01')['unconditional']]==[str(draft.pk)]


def test_retract_latest_correction_also_withdraws_older_reader_snapshot(actors):
    actor=actors['reviewer'];reader=actors['reader'];a,_,env=setup_agreement(actor)
    old=publish(actor,a,env);complete(actor,a)
    correction=s.edit_term(actor,old.pk,env,1)
    s.validate_term(actor,correction.pk,2,old.pk,confirm_absence=True)
    s.retract_term(actor,old.stable_term_id,correction.pk,'Withdraw all known versions')
    newest=s.edit_term(actor,correction.pk,env,2)
    s.validate_term(actor,newest.pk,3,None,confirm_absence=True)
    assert not s.dated_terms(reader,a.pk,'2026-02-01')['unconditional']
    old.refresh_from_db();correction.refresh_from_db()
    assert old.withdrawn_at and correction.withdrawn_at


@pytest.mark.parametrize('mutation',[
    lambda v:v.update(stores={'kind':'invented'}),
    lambda v:v.update(stores={'kind':'all','values':['A']}),
    lambda v:v.update(stores={'kind':'listed','values':[]}),
    lambda v:v.update(stores={'kind':'listed','values':['A','A']}),
    lambda v:v.update(channels={'kind':'listed','values':[1]}),
    lambda v:v.update(extra='unexpected'),
])
def test_replacement_scope_is_strict_before_persistence(actors,mutation):
    from contract_app.models import ReplacementEdge
    actor=actors['reviewer'];a,_,env=setup_agreement(actor);old=publish(actor,a,env)
    b,_,env2=setup_agreement(actor,2,a.supplier);new=publish(actor,b,env2)
    scope=deepcopy(env['scope']);mutation(scope)
    with pytest.raises(DomainError):
        s.confirm_replacement(actor,old.stable_term_id,new.stable_term_id,'2026-01-01',None,scope,1,1)
    assert not ReplacementEdge.objects.exists()


@pytest.mark.parametrize('existing_edge', [False, True])
def test_published_agreement_cannot_become_unconfirmed_amendment(actors, existing_edge):
    actor=actors['reviewer']
    a,_,env=setup_agreement(actor);old=publish(actor,a,env);complete(actor,a)
    b,_,env2=setup_agreement(actor,2,a.supplier);new=publish(actor,b,env2)
    if existing_edge:
        s.confirm_replacement(actor,old.stable_term_id,new.stable_term_id,'2026-01-01',None,env['scope'],1,1)
    b.refresh_from_db();revision=b.revision
    audits=AuditEvent.objects.count()
    with pytest.raises(Conflict,match='Confirm the parent'):
        s.update_agreement(actor,b.pk,revision,kind='amendment')
    b.refresh_from_db()
    assert b.kind=='master' and b.revision==revision
    assert AuditEvent.objects.count()==audits
    s.confirm_parent(actor,b.pk,a.pk,b.revision,'2026-01-01')
    b.refresh_from_db()
    s.update_agreement(actor,b.pk,b.revision,kind='amendment')
    b.refresh_from_db()
    assert b.kind=='amendment' and b.relationship_status=='confirmed'


@pytest.mark.parametrize('role', ['reviewer', 'reader'])
@pytest.mark.parametrize('contributes', [True, False])
def test_linked_replacement_source_warnings_follow_visible_terms(actors, role, contributes):
    actor = actors['reviewer']
    a, _, env = setup_agreement(actor)
    old = publish(actor, a, env)
    complete(actor, a)
    b, _, env2 = setup_agreement(actor, 2, a.supplier)
    new = publish(actor, b, env2)
    complete(actor, b)
    if contributes:
        s.confirm_replacement(actor, old.stable_term_id, new.stable_term_id,
            '2026-01-01', None, env['scope'], 1, 1)
    b.refresh_from_db()
    b.source_warnings = ['source_changed']
    b.content_revision += 1
    b.completeness_snapshot['unresolved_warnings'] = [{'reason': 'Synthetic unresolved clause'}]
    b.save(update_fields=['source_warnings', 'content_revision', 'completeness_snapshot'])
    result = s.dated_terms(actors[role], a.pk, '2026-02-01')
    assert ('source_changed' in result['source_warnings']) is contributes
    assert any(w.get('agreement_id') == str(b.pk) for w in result['unresolved_warnings']) is contributes
    assert result['review_pending'] is contributes
    assert any(row.get('relationship') == 'confirmed_replacement_link' for row in result['unconditional']) is contributes


@pytest.mark.parametrize('endpoint', ['predecessor', 'successor'])
@pytest.mark.parametrize('field', ['conditions', 'exclusions'])
@pytest.mark.parametrize('replacement', [[], ['Different source qualification']])
def test_endpoint_qualification_change_requires_edge_revocation(actors, endpoint, field, replacement):
    actor = actors['reviewer']
    a, _, env = setup_agreement(actor)
    b, _, env2 = setup_agreement(actor, 2, a.supplier)
    target_env = env if endpoint == 'predecessor' else env2
    target_env['typed_value'][field] = ['Original source qualification']
    old, new = publish(actor, a, env), publish(actor, b, env2)
    edge = s.confirm_replacement(actor, old.stable_term_id, new.stable_term_id,
        '2026-01-01', None, env['scope'], 1, 1)
    target = old if endpoint == 'predecessor' else new
    changed = deepcopy(target_env)
    changed['typed_value'][field] = replacement
    draft = s.edit_term(actor, target.pk, changed, 1)
    before = s.dated_terms(actor, a.pk, '2026-02-01')
    audit_count = AuditEvent.objects.count()
    with pytest.raises(Conflict, match='Revoke affected replacement edges'):
        s.validate_term(actor, draft.pk, 2, target.pk, confirm_absence=True)
    edge.refresh_from_db(); draft.refresh_from_db(); target.stable_term.refresh_from_db()
    assert draft.status == 'draft'
    assert target.stable_term.published_revision_id == target.pk
    assert edge.checked_predecessor_revision_id == old.pk
    assert edge.checked_successor_revision_id == new.pk
    assert AuditEvent.objects.count() == audit_count
    assert s.dated_terms(actor, a.pk, '2026-02-01') == before
    s.revoke_replacement(actor, edge.pk, edge.revision, 'Review changed source qualification')
    assert s.validate_term(actor, draft.pk, 2, target.pk, confirm_absence=True).status == 'validated'
