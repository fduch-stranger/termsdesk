from django.urls import path
from django.contrib.auth.views import LogoutView
from contract_app import views as v
from contract_app.selection_views import selection_page
from contract_app.uploads import upload_document
from contract_app import finance_desk_views, finance_views, knowledge_views
urlpatterns=[
 path("api/v1/documents/<uuid:document_id>/knowledge/", knowledge_views.details),
 path("api/v1/documents/<uuid:document_id>/knowledge/<str:filename>", knowledge_views.artifact),
 path("ask/demo/", finance_desk_views.desk),
 path("ask/demo/inbox.pdf", finance_desk_views.inbox),
 path("ask/", finance_views.assistant_page),
 path("ask/memory/", finance_views.memory),
 path("api/v1/finance/questions", finance_views.ask_question),
 path("api/v1/documents/upload", upload_document),
 path('agreements/<uuid:agreement_id>/completeness/',v.completeness_page),
 path('api/v1/documents/<uuid:document_id>/preview-pages/<str:page>',v.preview_page),
 path('documents/<uuid:document_id>/preview/',v.pdf_preview),
 path('agreements/<uuid:agreement_id>/selection/',selection_page),
 path('api/v1/parses',v.enqueue_api,{'kind':'parse'}),
 path('login/',v.ThrottledLoginView.as_view()),path('logout/',LogoutView.as_view()),path('',v.index),
 path('agreements/<uuid:agreement_id>/',v.detail),path('agreements/<uuid:agreement_id>/terms/new/',v.editor),path('agreements/<uuid:agreement_id>/terms/<uuid:revision_id>/',v.editor),
 path('agreements/<uuid:agreement_id>/history/',v.history_page),path('agreements/<uuid:agreement_id>/replacements/',v.replacements_page),
 path('imports/failures/',v.import_failures),path('imports/<uuid:job_id>/failures/',v.import_failures),
 path('terms/',v.supplier_terms_page),path('api/v1/suppliers/<uuid:supplier_id>/terms',v.supplier_terms_api),path('agreements/<uuid:agreement_id>/propose-terms/',v.propose_terms),path('agreements/<uuid:agreement_id>/suggest-details/',v.suggest_details),path('agreements/<uuid:agreement_id>/check-missing/',v.check_missing),path('agreements/<uuid:agreement_id>/missing/<int:index>/add/',v.add_missing),path('documents/',v.document_list),path('documents/<uuid:document_id>/start-agreement/',v.start_agreement),path('jobs/',v.jobs_page),
 path('health/live/',v.live),path('health/ready/',v.ready),
 path('api/v1/agreements',v.agreements),path('api/v1/agreements/<uuid:agreement_id>',v.agreement_api),
 path('api/v1/agreements/<uuid:agreement_id>/terms',v.agreement_action,{'action':'terms'}),
 path('api/v1/agreements/<uuid:agreement_id>/dated-terms',v.dated),
 path('api/v1/agreements/<uuid:agreement_id>/extract',v.enqueue_api,{'kind':'extract'}),
 path('api/v1/agreements/<uuid:agreement_id>/history',v.agreement_history_api),
 path('api/v1/stable-terms/<uuid:stable_term_id>/history',v.term_history_api),
 path('api/v1/stable-terms/<uuid:stable_term_id>/retract',v.stable_term_retract),
 path('api/v1/agreements/<uuid:agreement_id>/<path:action>',v.agreement_action),
 path('api/v1/terms/<uuid:revision_id>/editor-state',v.term_editor_state),path('api/v1/terms/<uuid:revision_id>',v.term_action),path('api/v1/terms/<uuid:revision_id>/<str:action>',v.term_action),
 path('api/v1/citations',v.citations),path('api/v1/replacements',v.replacement),path('api/v1/replacements/<uuid:edge_id>/revoke',v.replacement),
 path('api/v1/documents/<uuid:document_id>/content',v.source),path('api/v1/schema',v.schema_api),
 path('api/v1/imports',v.enqueue_api,{'kind':'import'}),
 path('api/v1/jobs/<uuid:job_id>',v.job_api),
]
