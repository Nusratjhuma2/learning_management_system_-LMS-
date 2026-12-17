from django import forms
from django.contrib.auth.forms import SetPasswordForm, UserCreationForm

from .models import User


class SignUpForm(UserCreationForm):
    """Registration form with student/instructor role selection and case-insensitive uniqueness validation."""

    PUBLIC_ROLE_CHOICES = (
        (User.Role.STUDENT, 'Student'),
        (User.Role.INSTRUCTOR, 'Instructor'),
    )

    role = forms.ChoiceField(
        choices=PUBLIC_ROLE_CHOICES,
        widget=forms.Select(attrs={'class': 'form-select'}),
    )

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ['username', 'email', 'first_name', 'last_name', 'role']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        field_attrs = {
            'username': {
                'autocomplete': 'username',
                'placeholder': 'Choose a username',
            },
            'email': {
                'autocomplete': 'email',
                'placeholder': 'you@example.com',
            },
            'first_name': {
                'autocomplete': 'given-name',
                'placeholder': 'First name',
            },
            'last_name': {
                'autocomplete': 'family-name',
                'placeholder': 'Last name',
            },
            'password1': {
                'autocomplete': 'new-password',
                'minlength': '8',
                'passwordrules': 'minlength: 12; required: lower; required: upper; required: digit; required: special;',
                'placeholder': 'Create a strong password',
            },
            'password2': {
                'autocomplete': 'new-password',
                'minlength': '8',
                'placeholder': 'Confirm your password',
            },
        }
        for field_name, field in self.fields.items():
            if field_name != 'role':
                field.widget.attrs.update({'class': 'form-control'})
            if field_name in field_attrs:
                field.widget.attrs.update(field_attrs[field_name])
        self.fields['email'].required = True

    def clean_username(self):
        username = self.cleaned_data.get('username', '').strip()
        if not username:
            raise forms.ValidationError("Username cannot be blank.")
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError("A user with that username already exists. Please choose a different username.")
        return username

    def clean_email(self):
        email = self.cleaned_data.get('email', '').strip()
        if email and User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account with this email address already exists. Please sign in instead.")
        return email


class ProfileUpdateForm(forms.ModelForm):
    """Form for updating user profile including personal details, contact, address, and academic information."""

    class Meta:
        model = User
        fields = [
            'first_name',
            'last_name',
            'email',
            'phone_number',
            'address',
            'city',
            'state',
            'postal_code',
            'country',
            'institution_name',
            'student_id',
            'department',
            'degree_program',
            'academic_year',
            'gpa',
            'bio',
            'profile_picture',
        ]
        widgets = {
            'first_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'First Name'}),
            'last_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Last Name'}),
            'email': forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'Email Address'}),
            'phone_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Phone Number'}),
            'address': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Street Address'}),
            'city': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'City'}),
            'state': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'State / Province'}),
            'postal_code': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Postal Code'}),
            'country': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Country'}),
            'institution_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'University / College'}),
            'student_id': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Student ID'}),
            'department': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Department'}),
            'degree_program': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Degree / Program'}),
            'academic_year': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Year / Level'}),
            'gpa': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'GPA / CGPA'}),
            'bio': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Brief bio...'}),
            'profile_picture': forms.ClearableFileInput(attrs={'class': 'form-control'}),
        }

    def clean_email(self):
        email = self.cleaned_data.get('email', '').strip()
        if email:
            qs = User.objects.filter(email__iexact=email)
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise forms.ValidationError("An account with this email address already exists.")
        return email


class OTPVerifyForm(forms.Form):
    """6-digit numeric email OTP confirmation form."""

    code = forms.CharField(
        max_length=6,
        min_length=6,
        label='6-Digit Verification Code',
        widget=forms.TextInput(
            attrs={
                'class': 'form-control form-control-lg text-center font-monospace fw-bold',
                'inputmode': 'numeric',
                'autocomplete': 'one-time-code',
                'maxlength': '6',
                'pattern': '[0-9]{6}',
                'placeholder': '000000',
                'style': 'letter-spacing: 0.45rem;',
            }
        ),
    )

    def clean_code(self):
        raw = ''.join(self.cleaned_data.get('code', '').split())
        if len(raw) != 6 or not raw.isdigit():
            raise forms.ValidationError("Enter a valid 6-digit numeric OTP code.")
        return raw


class EmailOnlyForm(forms.Form):
    """Simple email input form for passwordless OTP login and OTP password reset."""

    email = forms.EmailField(
        label='Email Address',
        widget=forms.EmailInput(
            attrs={
                'class': 'form-control',
                'autocomplete': 'email',
                'placeholder': 'you@example.com',
            }
        ),
    )


class OTPSetPasswordForm(SetPasswordForm):
    """SetPasswordForm with Bootstrap styling and password manager hints."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ('new_password1', 'new_password2'):
            if name in self.fields:
                self.fields[name].widget.attrs.update({
                    'class': 'form-control',
                    'autocomplete': 'new-password',
                    'minlength': '8',
                    'passwordrules': 'minlength: 12; required: lower; required: upper; required: digit; required: special;',
                })


class AccountDeleteForm(forms.Form):
    """Confirms permanent account deletion via current password and typing DELETE."""

    password = forms.CharField(
        label='Current Password',
        required=True,
        widget=forms.PasswordInput(
            attrs={
                'class': 'form-control',
                'autocomplete': 'current-password',
                'placeholder': 'Enter your current password',
            }
        ),
    )
    confirm_text = forms.CharField(
        max_length=20,
        label='Type DELETE to confirm',
        widget=forms.TextInput(
            attrs={
                'class': 'form-control',
                'autocomplete': 'off',
                'placeholder': 'DELETE',
            }
        ),
    )

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        if not user.has_usable_password():
            self.fields['password'].required = False

    def clean_password(self):
        pwd = self.cleaned_data.get('password', '')
        if self.user.has_usable_password() and not self.user.check_password(pwd):
            raise forms.ValidationError("Incorrect password. Please enter your current password.")
        return pwd

    def clean_confirm_text(self):
        val = (self.cleaned_data.get('confirm_text') or '').strip()
        if val.upper() != 'DELETE':
            raise forms.ValidationError("Please type DELETE to confirm permanent account deletion.")
        return val
