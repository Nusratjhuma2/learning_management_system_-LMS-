from django.contrib.auth import views as auth_views
from django.contrib.auth.views import LogoutView
from django.urls import path, reverse_lazy

from . import views

app_name = 'accounts'

urlpatterns = [
    path('signup/', views.signup_view, name='signup'),
    path('login/', views.OTPLoginView.as_view(), name='login'),
    path('login/otp/', views.passwordless_otp_login, name='passwordless_otp_login'),
    path('logout/', LogoutView.as_view(), name='logout'),
    path('otp/verify/', views.verify_otp_view, name='verify_otp'),
    path('otp/resend/', views.resend_otp_view, name='resend_otp'),
    path('profile/', views.profile_view, name='profile'),
    path('delete/', views.delete_account_view, name='delete_account'),
    path('security/2fa/toggle/', views.toggle_two_factor, name='toggle_two_factor'),
    path('security/verify-email/', views.verify_email_now, name='verify_email_now'),
    path('instructors/', views.instructor_list, name='instructor_list'),
    path('instructors/<str:username>/', views.instructor_detail, name='instructor_detail'),
    path(
        'password-reset/',
        auth_views.PasswordResetView.as_view(
            template_name='accounts/password_reset_form.html',
            email_template_name='emails/password_reset_email.txt',
            html_email_template_name='emails/password_reset_email.html',
            subject_template_name='emails/password_reset_subject.txt',
            success_url=reverse_lazy('accounts:password_reset_done'),
            extra_email_context={'site_name': 'LMS Portal'},
        ),
        name='password_reset',
    ),
    path(
        'password-reset/otp/',
        views.password_reset_otp_request,
        name='password_reset_otp_request',
    ),
    path(
        'password-reset/otp/confirm/',
        views.password_reset_otp_confirm,
        name='password_reset_otp_confirm',
    ),
    path(
        'password-reset/done/',
        auth_views.PasswordResetDoneView.as_view(
            template_name='accounts/password_reset_done.html',
        ),
        name='password_reset_done',
    ),
    path(
        'reset/<uidb64>/<token>/',
        auth_views.PasswordResetConfirmView.as_view(
            template_name='accounts/password_reset_confirm.html',
            success_url=reverse_lazy('accounts:password_reset_complete'),
        ),
        name='password_reset_confirm',
    ),
    path(
        'reset/done/',
        auth_views.PasswordResetCompleteView.as_view(
            template_name='accounts/password_reset_complete.html',
        ),
        name='password_reset_complete',
    ),
]

