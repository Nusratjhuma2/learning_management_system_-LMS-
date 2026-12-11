from django.urls import path
from . import views

app_name = 'enrollments'

urlpatterns = [
    path('enroll/<slug:course_slug>/', views.enroll, name='enroll'),
    path('unenroll/<slug:course_slug>/', views.unenroll, name='unenroll'),
    path('withdrawals/', views.withdrawal_requests, name='withdrawal_requests'),
    path('withdrawals/<int:request_id>/approve/', views.approve_withdrawal, name='approve_withdrawal'),
    path('withdrawals/<int:request_id>/admin-refund/', views.admin_refund_withdrawal, name='admin_refund_withdrawal'),
    path('withdrawals/<int:request_id>/reject/', views.reject_withdrawal, name='reject_withdrawal'),
    path('my-courses/', views.my_courses, name='my_courses'),
    path('my-certificates/', views.my_certificates, name='my_certificates'),
    path('verify/<uuid:certificate_uid>/', views.verify_certificate, name='verify_certificate'),
    path('download/<uuid:certificate_uid>/', views.download_certificate, name='download_certificate'),
]
