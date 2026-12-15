"""Synthetic source records; no supplier or contract data."""
from copy import deepcopy
import pytest
from contract_app.schemas import validate_envelope, commercial_json_schema

CIT={'citation_id':'11111111-1111-4111-8111-111111111111'}
SCOPE={k:{'kind':'all'} for k in ('items','stores','channels')}
MONEY={'amount':'12.50','currency':'DKK'}
PERIOD={'start':'2026-01-01','end_exclusive':'2027-01-01'}
ITEM={'identifier':'0001','identifier_type':'supplier_sku','other_label':None}
FIXED={'kind':'fixed','money':MONEY}
DIRECTION='payable_to_supplier'

def fixture(category='other'):
    values={
      'payment':dict(net_days=30,due_rule='Receipt of invoice',currency='DKK',early_discount_rate=None,early_discount_days=None,instalments=[dict(instalment_id='i1',due={'kind':'date','date':'2026-03-01'},value=FIXED,direction=DIRECTION,evidence=[CIT])],prepayment_conditions=None),
      'prices':dict(schedule_id='s1',lines=[dict(line_id='l1',item=ITEM,unit='each',quantity_basis='1',price=MONEY,discount_rate=None,period=PERIOD,scope=SCOPE,evidence=[CIT])]),
      'rebates':dict(base_definition='Synthetic eligible purchases',period=PERIOD,tiers=[dict(tier_id='t1',threshold={'kind':'money','value':'0','currency':'DKK'},rate='2',evidence=[CIT]),dict(tier_id='t2',threshold={'kind':'money','value':'100','currency':'DKK'},rate='3',evidence=[CIT])],calculation_mode='incremental',scope=SCOPE,settlement_form={'kind':'credit_note'},claim_deadline='2027-01-01',direction=DIRECTION),
      'promotions':dict(campaign_reference='p1',period=PERIOD,scope=SCOPE,prices=[],funding_split={'completeness':'complete','base':'Synthetic costs','shares':[{'party':{'kind':'supplier'},'percentage':'100','evidence':[CIT]}]},cap=None,proof_requirements=[]),
      'funding':dict(subtype='marketing',other_label=None,value=FIXED,direction=DIRECTION,trigger='Synthetic campaign',caps=[],evidence_requirement=[],deadline='2026-09-01'),
      'consignment':dict(model='concession',commission={'kind':'flat','rate':'20'},commission_base='Synthetic sales',commission_direction=DIRECTION,minimum_guarantee=None,remittance_cadence={'kind':'regular','duration':{'value':1,'unit':'month'}},stock_ownership='Supplier retains title',returns_responsibility='Supplier',loss_responsibility='Supplier'),
      'returns':dict(eligibility='Unsold goods',return_window={'kind':'relative','duration':{'value':30,'unit':'day'},'anchor':'Delivery'},authorisation='Written approval',fees=[],transport_responsibility='Supplier'),
      'obligations':dict(obligation_type='Synthetic fixture contribution',value=FIXED,direction=DIRECTION,trigger='Delivery',due={'kind':'date','date':'2026-03-01'},responsible_party={'kind':'supplier'},evidence=[]),
      'renewal':dict(period=PERIOD,notice_period={'value':1,'unit':'month'},notice_anchor='Period end',auto_renewal=False,renewal_period=None,termination_conditions='Written notice'),
      'other':dict(label='Synthetic clause',exact_text='Synthetic retained wording',attributes=[],rationale='Unmapped synthetic term'),
    }
    v=deepcopy(values[category]); v.update(category=category,source_wording='Synthetic source wording',conditions=[],exclusions=[],unresolved_fields=[])
    obj={'schema_version':'0.2','typed_value':v,'effective_from':'2026-01-01','effective_to':None,'scope':deepcopy(SCOPE),'citations':[deepcopy(CIT)]}
    add_reasons(obj)
    return obj

def add_reasons(obj):
    out=[]
    def walk(v,p=''):
        if v is None: out.append({'path':p,'reason':'not_applicable','source_note':'Explicit synthetic absence'})
        elif isinstance(v,dict):
            for k,x in v.items():
                if k!='unresolved_fields': walk(x,p+'/'+k)
        elif isinstance(v,list):
            for i,x in enumerate(v): walk(x,p+'/'+str(i))
    walk(obj); obj['typed_value']['unresolved_fields']=out
    return obj

CATEGORIES=['payment','prices','rebates','promotions','funding','consignment','returns','obligations','renewal','other']
@pytest.mark.parametrize('category',CATEGORIES)
def test_all_categories_publish(category):
    p=fixture(category)
    assert validate_envelope(p,publish=True,confirm_absence=True)==p

@pytest.mark.parametrize('category,mutate',[
 ('payment',lambda v:v['instalments'][0]['value'].update(rate='1')),
 ('prices',lambda v:v['lines'][0].update(quantity_basis='0')),
 ('rebates',lambda v:v['tiers'][1]['threshold'].update(currency='EUR')),
 ('promotions',lambda v:v['funding_split']['shares'][0].update(percentage='99')),
 ('funding',lambda v:v.update(subtype='other')),
 ('consignment',lambda v:v['commission'].update(rate='100.01')),
 ('returns',lambda v:v['return_window']['duration'].update(value=0)),
 ('obligations',lambda v:v['value']['money'].update(amount='-5')),
 ('renewal',lambda v:v['period'].update(end_exclusive='2025-01-01')),
 ('other',lambda v:v.update(rationale='  ')),
])
def test_category_rejections(category,mutate):
    p=fixture(category); mutate(p['typed_value'])
    with pytest.raises(ValueError): validate_envelope(p)

@pytest.mark.parametrize('field',['effective_from','scope'])
def test_incomplete_draft_saves_but_cannot_publish(field):
    p=fixture(); p[field]=None; add_reasons(p)
    assert validate_envelope(p)[field] is None
    with pytest.raises(ValueError): validate_envelope(p,publish=True,confirm_absence=True)

@pytest.mark.parametrize('mutation',[
 lambda p:p.update(extra=1), lambda p:p.update(schema_version='0.1'),
 lambda p:p['typed_value']['unresolved_fields'].append({'path':'/missing','reason':'absent','source_note':'Synthetic'}),
 lambda p:p['typed_value']['unresolved_fields'].clear(),
 lambda p:p['citations'].append(CIT),
 lambda p:p['typed_value']['instalments'][0]['evidence'][0].update(citation_id='22222222-2222-4222-8222-222222222222'),
 lambda p:p['typed_value']['instalments'][0]['value']['money'].update(currency=None),
 lambda p:p['typed_value'].update(net_days=True),
 lambda p:p['typed_value']['instalments'][0]['value']['money'].update(amount=12.5),
 lambda p:p['typed_value']['instalments'][0]['value']['money'].update(currency='FAK'),
])
def test_shared_invalid(mutation):
    p=fixture('payment'); mutation(p)
    with pytest.raises(ValueError): validate_envelope(p)

def test_absence_confirmation_and_ambiguity():
    p=fixture()
    with pytest.raises(ValueError): validate_envelope(p,publish=True)
    p['typed_value']['unresolved_fields'][0]['reason']='ambiguous'
    validate_envelope(p)
    with pytest.raises(ValueError): validate_envelope(p,publish=True,confirm_absence=True)

def tier_fixture():
    p=fixture('consignment'); p['typed_value']['commission']={'kind':'tiered','tiers':[{'tier_id':'t1','lower':{'amount':'0','currency':'DKK'},'upper':{'amount':'100','currency':'DKK'},'rate':'20','boundary_wording':'Up to the stated boundary','evidence':[deepcopy(CIT)]},{'tier_id':'t2','lower':{'amount':'100','currency':'DKK'},'upper':None,'rate':'15','boundary_wording':'Above the stated boundary','evidence':[deepcopy(CIT)]}],'measurement_period_text':None,'calculation_rule_text':None,'computation':'not_evaluated'}
    return add_reasons(p)

def test_source_tiers_preserved_without_calculation():
    p=tier_fixture(); assert validate_envelope(p,publish=True,confirm_absence=True)==p

@pytest.mark.parametrize('mutation',[
 lambda t:t[1]['lower'].update(currency='EUR'),
 lambda t:t[1]['lower'].update(amount='0'),
 lambda t:t[0]['upper'].update(amount='0'),
 lambda t:t[1].update(tier_id='t1'),
])
def test_tier_constraints(mutation):
    p=tier_fixture(); p['typed_value']['commission']['tiers'][0]['lower']['amount']='1'
    mutation(p['typed_value']['commission']['tiers'])
    with pytest.raises(ValueError): validate_envelope(p)

def test_nested_scope_and_period():
    p=fixture('prices'); p['scope']['stores']={'kind':'listed','values':['A']}
    with pytest.raises(ValueError): validate_envelope(p)
    p=fixture('prices'); p['typed_value']['lines'][0]['period']['start']='2025-01-01'
    with pytest.raises(ValueError): validate_envelope(p)
    p=fixture('rebates'); p['typed_value']['period']['start']='2025-01-01'
    validate_envelope(p)

def test_json_schema_has_ten_closed_categories():
    s=commercial_json_schema(); assert s['additionalProperties'] is False
    assert len(s['properties']['typed_value']['oneOf'])==10


@pytest.mark.parametrize('path,value',[('effective_from','2026-02-30'),('effective_from','2026-1-01')])
def test_canonical_date(path,value):
    p=fixture(); p[path]=value
    with pytest.raises(ValueError): validate_envelope(p)

def test_open_ended_requires_explicit_interpretation():
    p=fixture(); p['typed_value']['unresolved_fields'][0]['reason']='absent'
    validate_envelope(p)
    with pytest.raises(ValueError): validate_envelope(p,publish=True,confirm_absence=True)

def test_partial_split_requires_flag_and_blocks_publication():
    p=fixture('promotions'); p['typed_value']['funding_split']['completeness']='partial'
    with pytest.raises(ValueError): validate_envelope(p)
    p['typed_value']['unresolved_fields'].append({'path':'/typed_value/funding_split','reason':'ambiguous','source_note':'Partial allocation'})
    validate_envelope(p)
    with pytest.raises(ValueError): validate_envelope(p,publish=True,confirm_absence=True)

def test_flat_unknown_rate_and_incomplete_guarantee():
    p=fixture('consignment'); p['typed_value']['commission']['rate']=None; add_reasons(p)
    validate_envelope(p)
    with pytest.raises(ValueError): validate_envelope(p,publish=True,confirm_absence=True)
    p=fixture('consignment'); p['typed_value']['minimum_guarantee']={'money':None,'period':None,'direction':None}; add_reasons(p)
    validate_envelope(p)
    with pytest.raises(ValueError): validate_envelope(p,publish=True,confirm_absence=True)
