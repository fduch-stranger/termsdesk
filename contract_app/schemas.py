"""Closed, strict provisional 0.2 commercial source-record schemas (TZ Appendix A)."""
from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal as D
from typing import Annotated, Literal, Union
from uuid import UUID as UUIDValue

import pycountry
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, create_model


def substantive(v):
    if not v.strip(): raise ValueError('text must be substantive')
    return v

def valid_date(v):
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', v) or date.fromisoformat(v).isoformat() != v: raise ValueError('canonical ISO date required')
    return v

def valid_uuid(v):
    if str(UUIDValue(v)) != v: raise ValueError('canonical UUID required')
    return v

def currency(v):
    if pycountry.currencies.get(alpha_3=v) is None: raise ValueError('ISO 4217 currency required')
    return v

def positive(v):
    if D(v) <= 0: raise ValueError('positive decimal required')
    return v

def percent(v):
    if D(v) > 100: raise ValueError('percentage exceeds 100')
    return v

Text = Annotated[str, Field(min_length=1,max_length=20000), AfterValidator(substantive)]
Code = Annotated[str, Field(min_length=1,max_length=128), AfterValidator(substantive)]
Date = Annotated[str, Field(pattern=r'^\d{4}-\d{2}-\d{2}$'), AfterValidator(valid_date)]
UUID = Annotated[str, Field(pattern=r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'), AfterValidator(valid_uuid)]
Decimal = Annotated[str, Field(pattern=r'^(0|[1-9][0-9]{0,17})(\.[0-9]{1,6})?$')]
PositiveDecimal = Annotated[Decimal, AfterValidator(positive)]
Percent = Annotated[Decimal, AfterValidator(percent)]
Currency = Annotated[str, Field(pattern=r'^[A-Z]{3}$'), AfterValidator(currency)]
UInt = Annotated[int, Field(ge=0,le=2147483647)]
PositiveInt = Annotated[int, Field(ge=1,le=2147483647)]
Direction = Literal['payable_to_supplier','receivable_from_supplier']
PeriodUnit = Literal['day','week','month','year']
Reason = Literal['absent','ambiguous','unreadable','not_applicable']

class Closed(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

def model(model_name, **fields):
    return create_model(model_name, __base__=Closed, **{k:(v,...) for k,v in fields.items()})
def many(t, minimum=0, maximum=10000): return Annotated[list[t], Field(min_length=minimum,max_length=maximum)]
def tagged(*types): return Annotated[Union[types], Field(discriminator='kind')]

Unresolved = model('Unresolved',path=Text,reason=Reason,source_note=Text)
Period = model('Period',start=Date,end_exclusive=Date|None)
Duration = model('Duration',value=PositiveInt,unit=PeriodUnit)
Cadence = tagged(model('RegularCadence',kind=Literal['regular'],duration=Duration),model('CustomCadence',kind=Literal['custom'],source_text=Text,computation=Literal['not_evaluated']))
Money = model('Money',amount=Decimal,currency=Currency)
Formula = model('Formula',kind=Literal['formula'],formula_text=Text,computation=Literal['not_evaluated'])
Value = tagged(model('FixedValue',kind=Literal['fixed'],money=Money),model('PercentageValue',kind=Literal['percentage'],rate=Percent,base=Text),Formula)
Item = model('Item',identifier=Code,identifier_type=Literal['EAN','GTIN','supplier_sku','internal_sku','other'],other_label=Text|None)
All = model('AllSelector',kind=Literal['all'])
ItemSelector = tagged(All,model('ListedItems',kind=Literal['listed'],values=many(Item,1)))
CodeSelector = tagged(All,model('ListedCodes',kind=Literal['listed'],values=many(Code,1)))
Scope = model('Scope',items=ItemSelector,stores=CodeSelector,channels=CodeSelector)
Party = tagged(model('SupplierParty',kind=Literal['supplier']),model('BuyerParty',kind=Literal['buyer']),model('OtherParty',kind=Literal['other'],label=Text))
EvidenceRef = model('EvidenceRef',citation_id=UUID)
OnDate = model('OnDate',kind=Literal['date'],date=Date)
Trigger = model('Trigger',kind=Literal['trigger'],trigger=Text)
ScheduleDate = tagged(OnDate,Trigger)
Due = tagged(OnDate,Trigger,model('RecurringDue',kind=Literal['recurring'],cadence=Cadence))
Settlement = tagged(*(model(n+'Settlement',kind=Literal[n]) for n in ['credit_note','invoice','netting']),model('OtherSettlement',kind=Literal['other'],explanation=Text))
E = many(EvidenceRef,1)
Instalment = model('Instalment',instalment_id=Code,due=ScheduleDate|None,value=Value|None,direction=Direction|None,evidence=E)
PriceLine = model('PriceLine',line_id=Code,item=Item|None,unit=Code|None,quantity_basis=PositiveDecimal|None,price=Money|None,discount_rate=Percent|None,period=Period|None,scope=Scope|None,evidence=E)
Threshold = tagged(model('MoneyThreshold',kind=Literal['money'],value=Decimal,currency=Currency),model('QuantityThreshold',kind=Literal['quantity'],value=Decimal,unit=Code),model('UnconditionalThreshold',kind=Literal['unconditional']))
RebateTier = model('RebateTier',tier_id=Code,threshold=Threshold|None,rate=Percent|None,evidence=E)
PromotionPrice = model('PromotionPrice',line_id=Code,item=Item|None,unit=Code|None,quantity_basis=PositiveDecimal|None,regular_price=Money|None,promotional_price=Money|None,evidence=E)
Share = model('Share',party=Party,percentage=Percent|None,evidence=E)
FundingSplit = model('FundingSplit',completeness=Literal['complete','partial'],base=Text|None,shares=many(Share,1,100))
CommissionTier = model('CommissionTier',tier_id=Code,lower=Money|None,upper=Money|None,rate=Percent|None,boundary_wording=Text,evidence=E)
Commission = tagged(model('FlatCommission',kind=Literal['flat'],rate=Percent|None),model('TieredCommission',kind=Literal['tiered'],tiers=many(CommissionTier,1,1000),measurement_period_text=Text|None,calculation_rule_text=Text|None,computation=Literal['not_evaluated']),Formula)
Guarantee = model('Guarantee',money=Money|None,period=Period|None,direction=Direction|None)
ReturnWindow = tagged(model('RelativeWindow',kind=Literal['relative'],duration=Duration,anchor=Text),model('AbsoluteWindow',kind=Literal['absolute'],period=Period),model('CustomWindow',kind=Literal['custom'],source_text=Text,computation=Literal['not_evaluated']))
ReturnFee = model('ReturnFee',fee_id=Code,value=Value|None,direction=Direction|None,trigger=Text|None,evidence=E)
AttributeValue = tagged(*(model(n.title()+'AttributeValue',kind=Literal[n],value=t) for n,t in [('text',Text),('decimal',Decimal),('date',Date),('boolean',bool)]))
Attribute = model('Attribute',name=Code,value=AttributeValue,unit=Code|None)
common = dict(source_wording=Text,conditions=many(Text)|None,exclusions=many(Text)|None,unresolved_fields=many(Unresolved))
def category(name, **fields): return model(name.title(),category=Literal[name],**common,**fields)
Payment = category('payment',net_days=UInt|None,due_rule=Text|None,currency=Currency|None,early_discount_rate=Percent|None,early_discount_days=UInt|None,instalments=many(Instalment,0,100)|None,prepayment_conditions=Text|None)
Prices = category('prices',schedule_id=Code,lines=many(PriceLine,1))
Rebates = category('rebates',base_definition=Text|None,period=Period|None,tiers=many(RebateTier,1,1000)|None,calculation_mode=Literal['incremental','retroactive','unknown'],scope=Scope|None,settlement_form=Settlement|None,claim_deadline=Date|None,direction=Direction|None)
Promotions = category('promotions',campaign_reference=Code|None,period=Period|None,scope=Scope|None,prices=many(PromotionPrice)|None,funding_split=FundingSplit|None,cap=Money|None,proof_requirements=many(Text)|None)
Funding = category('funding',subtype=Literal['marketing','markdown','price_protection','slotting','other'],other_label=Text|None,value=Value|None,direction=Direction|None,trigger=Text|None,caps=many(Money)|None,evidence_requirement=many(Text)|None,deadline=Date|None)
Consignment = category('consignment',model=Literal['consignment','concession'],commission=Commission|None,commission_base=Text|None,commission_direction=Direction|None,minimum_guarantee=Guarantee|None,remittance_cadence=Cadence|None,stock_ownership=Text|None,returns_responsibility=Text|None,loss_responsibility=Text|None)
Returns = category('returns',eligibility=Text|None,return_window=ReturnWindow|None,authorisation=Text|None,fees=many(ReturnFee,0,100)|None,transport_responsibility=Text|None)
Obligations = category('obligations',obligation_type=Text|None,value=Value|None,direction=Direction|None,trigger=Text|None,due=Due|None,responsible_party=Party|None,evidence=many(Text)|None)
Renewal = category('renewal',period=Period|None,notice_period=Duration|None,notice_anchor=Text|None,auto_renewal=bool|None,renewal_period=Duration|None,termination_conditions=Text|None)
Other = category('other',label=Text,exact_text=Text,attributes=many(Attribute,0,100)|None,rationale=Text)
TypedValue = Annotated[Union[Payment,Prices,Rebates,Promotions,Funding,Consignment,Returns,Obligations,Renewal,Other],Field(discriminator='category')]
TermEnvelope = model('TermEnvelope',schema_version=Literal['0.2'],typed_value=TypedValue,effective_from=Date|None,effective_to=Date|None,scope=Scope|None,citations=E)

def commercial_json_schema(): return TermEnvelope.model_json_schema()

def _key(v): return json.dumps(v,sort_keys=True,separators=(',',':'))
def _walk(v,path=''):
    yield path,v
    if isinstance(v,dict):
        for k,x in v.items():
            if k != 'unresolved_fields': yield from _walk(x,path+'/'+k.replace('~','~0').replace('/','~1'))
    elif isinstance(v,list):
        for i,x in enumerate(v): yield from _walk(x,path+'/'+str(i))

def _contained(child,parent):
    for axis in ('items','stores','channels'):
        if parent[axis]['kind']=='all': continue
        if child[axis]['kind']=='all': return False
        if not {_key(v) for v in child[axis]['values']} <= {_key(v) for v in parent[axis]['values']}: return False
    return True

def validate_envelope(payload, publish=False, confirm_absence=False):
    obj=TermEnvelope.model_validate(payload).model_dump(mode='json')
    tv=obj['typed_value']; nodes=dict(_walk(obj)); reasons={}
    def fail(message): raise ValueError(message)
    for entry in tv['unresolved_fields']:
        p=entry['path']
        if p not in nodes or not p.startswith('/') or p in reasons: fail('duplicate or dangling unresolved pointer: '+p)
        reasons[p]=entry['reason']
    for p,v in nodes.items():
        if v is None and p not in reasons: fail('null requires unresolved reason: '+p)
    if publish:
        if type(confirm_absence) is not bool: fail('confirm_absence must be a boolean')
        if obj['effective_from'] is None or obj['scope'] is None: fail('publication requires effective start and scope')
        if any(r in ('ambiguous','unreadable') for r in reasons.values()): fail('unresolved ambiguous or unreadable content blocks publication')
        if reasons and not confirm_absence: fail('Finance must confirm absent/not_applicable fields')
        if obj['effective_to'] is None and reasons.get('/effective_to') != 'not_applicable': fail('open-ended applicability requires not_applicable confirmation')
    if obj['effective_from'] and obj['effective_to'] and obj['effective_to']<=obj['effective_from']: fail('invalid effective interval')
    def require(v,keys,p):
        if publish and any(v[k] is None for k in keys): fail('publication requires concrete fields: '+p)
    for p,v in nodes.items():
        if isinstance(v,list):
            for idkey in ('line_id','tier_id','fee_id','instalment_id','citation_id','name'):
                ids=[x[idkey] for x in v if isinstance(x,dict) and idkey in x]
                if len(ids)!=len(set(ids)): fail('duplicate '+idkey)
        if not isinstance(v,dict): continue
        if 'citation_id' in v and v not in obj['citations']: fail('nested citation absent from envelope')
        if v.get('kind')=='listed' and len(v['values'])!=len({_key(x) for x in v['values']}): fail('duplicate selectors')
        if set(v)=={'start','end_exclusive'}:
            end=v['end_exclusive']; start=v['start']
            if publish and end is None and reasons.get(p+'/end_exclusive') != 'not_applicable': fail('open-ended period requires not_applicable confirmation')
            if end and end<=start: fail('invalid period')
            measurement=tv['category']=='rebates' and p=='/typed_value/period' or p=='/typed_value/minimum_guarantee/period'
            if not measurement:
                if obj['effective_from'] and start<obj['effective_from']: fail('period outside envelope')
                if obj['effective_to'] and (end is None or end>obj['effective_to']): fail('period outside envelope')
        if set(v)=={'items','stores','channels'} and p!='/scope' and obj['scope'] and not _contained(v,obj['scope']): fail('nested scope outside envelope')
        if 'other_label' in v:
            is_other=v.get('identifier_type',v.get('subtype'))=='other'
            if is_other != (v['other_label'] is not None): fail('other_label must be present exactly for other')
            if not is_other and reasons.get(p+'/other_label')!='not_applicable': fail('other_label requires not_applicable')
        if 'quantity_basis' in v: require(v,['item','unit','quantity_basis']+(['price','period','scope'] if 'price' in v else ['regular_price','promotional_price']),p)
        if 'instalment_id' in v: require(v,['due','value','direction'],p)
        if 'regular_price' in v and v['regular_price'] and v['promotional_price'] and v['regular_price']['currency']!=v['promotional_price']['currency']: fail('promotion price currencies differ')
        if set(v)=={'money','period','direction'}: require(v,['money','period','direction'],p)
        if v.get('kind')=='flat': require(v,['rate'],p)
    if tv['category']=='payment' and (tv['early_discount_rate'] is None)!=(tv['early_discount_days'] is None): fail('early discount fields must be paired')
    if tv['category']=='rebates':
        if tv['calculation_mode']=='unknown' and reasons.get('/typed_value/calculation_mode')!='ambiguous': fail('unknown calculation mode requires ambiguous reason')
        previous=None; basis=None
        for i,t in enumerate(tv['tiers'] or []):
            h=t['threshold']; require(t,['threshold','rate'],'rebate tier')
            if h is None: continue
            if h['kind']=='unconditional':
                if i!=0: fail('unconditional tier must be initial')
                continue
            b=(h['kind'],h.get('currency'),h.get('unit')); n=D(h['value'])
            if basis and b!=basis or previous is not None and n<=previous: fail('incomparable or unordered rebate thresholds')
            basis=b; previous=n
    if tv['category']=='consignment' and tv['commission'] and tv['commission']['kind']=='tiered':
        currencies=set(); previous=None
        for t in tv['commission']['tiers']:
            lo=t['lower']; hi=t['upper']; require(t,['rate'],'commission tier')
            for bound in (lo,hi):
                if bound: currencies.add(bound['currency'])
            if lo and hi and D(lo['amount'])>D(hi['amount']): fail('commission lower exceeds upper')
            if lo:
                n=D(lo['amount'])
                if previous is not None and n<=previous: fail('commission lower bounds must increase')
                previous=n
        if len(currencies)>1: fail('incomparable commission currencies')
    if tv['category']=='promotions' and tv['funding_split']:
        s=tv['funding_split']; parties=[_key(x['party']) for x in s['shares']]
        if len(parties)!=len(set(parties)): fail('duplicate funding parties')
        total=sum((D(x['percentage']) for x in s['shares'] if x['percentage'] is not None),D(0))
        if s['completeness']=='complete' and (any(x['percentage'] is None for x in s['shares']) or total!=100): fail('complete shares must sum to 100')
        if s['completeness']=='partial' and (total>100 or reasons.get('/typed_value/funding_split')!='ambiguous'): fail('partial split requires ambiguous reason and sum <=100')
    if tv['category']=='funding':
        currencies=[x['currency'] for x in tv['caps'] or []]
        if len(currencies)!=len(set(currencies)): fail('duplicate cap currency')
        require(tv,['value','direction'],'funding')
    if tv['category']=='renewal':
        if tv['auto_renewal'] is False and (tv['renewal_period'] is not None or reasons.get('/typed_value/renewal_period')!='not_applicable'): fail('nonrenewing period must be not_applicable')
        if publish and tv['auto_renewal'] is True and tv['renewal_period'] is None: fail('automatic renewal requires period')
        if publish and tv['notice_period'] and tv['notice_anchor'] is None: fail('notice requires source anchor')
    return obj
