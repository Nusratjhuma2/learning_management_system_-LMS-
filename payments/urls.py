from django.urls import path
from . import views

app_name = 'payments'

urlpatterns = [
    path('checkout/<slug:course_slug>/', views.checkout, name='checkout'),
    path('session/<str:order_id>/', views.payment_session, name='payment_session'),
    path('process/<str:order_id>/', views.process_mock_payment, name='process_payment'),
    path('portal/<str:order_id>/<str:gateway>/', views.gateway_portal, name='gateway_portal'),
    path('sslcommerz/success/', views.sslcommerz_success, name='sslcommerz_success'),
    path('sslcommerz/fail/', views.sslcommerz_fail, name='sslcommerz_fail'),
    path('sslcommerz/cancel/', views.sslcommerz_cancel, name='sslcommerz_cancel'),
    path('sslcommerz/ipn/', views.sslcommerz_ipn, name='sslcommerz_ipn'),
    path('shurjopay/return/', views.shurjopay_return, name='shurjopay_return'),
    path('shurjopay/cancel/', views.shurjopay_cancel, name='shurjopay_cancel'),
    path('shurjopay/ipn/', views.shurjopay_ipn, name='shurjopay_ipn'),
    path('invoice/<str:order_id>/', views.order_invoice, name='order_invoice'),
    path('refunds/', views.refund_list, name='refund_list'),
    path('refund/<str:order_id>/', views.refund_order, name='refund_order'),
    path('refund/<str:order_id>/status/', views.check_refund_status, name='check_refund_status'),
    path('history/', views.student_order_history, name='order_history'),
    path('coupons/', views.coupon_list, name='coupon_list'),
    path('coupons/create/', views.coupon_create, name='coupon_create'),
    path('coupons/<int:coupon_id>/edit/', views.coupon_edit, name='coupon_edit'),
    path('coupons/<int:coupon_id>/toggle/', views.coupon_toggle_status, name='coupon_toggle_status'),
    path('coupons/<int:coupon_id>/delete/', views.coupon_delete, name='coupon_delete'),
]

