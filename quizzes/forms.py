from django import forms
from .models import Choice, Question, Quiz


def _apply_bootstrap_classes(form):
    """Apply consistent Bootstrap 5 widget styling across quiz forms."""
    for field in form.fields.values():
        widget = field.widget
        if isinstance(widget, forms.CheckboxInput):
            css_class = 'form-check-input'
        elif isinstance(widget, forms.Select):
            css_class = 'form-select'
        else:
            css_class = 'form-control'
        existing = widget.attrs.get('class', '')
        if css_class not in existing.split():
            widget.attrs['class'] = f'{existing} {css_class}'.strip()


class QuizForm(forms.ModelForm):
    """Form for instructors to create/edit quizzes scoped to a course."""

    class Meta:
        model = Quiz
        fields = [
            'module',
            'title',
            'description',
            'time_limit_minutes',
            'pass_mark_percent',
            'max_attempts',
            'shuffle_questions',
            'shuffle_choices',
            'enforce_anticheat',
        ]
        labels = {
            'module': 'Course Module (optional)',
            'time_limit_minutes': 'Time Limit (minutes)',
            'pass_mark_percent': 'Pass Mark (%)',
            'max_attempts': 'Max Attempts',
            'shuffle_questions': 'Shuffle Questions',
            'shuffle_choices': 'Shuffle Answer Choices',
            'enforce_anticheat': 'Enforce Tab-Switch Anti-Cheat',
        }
        widgets = {
            'description': forms.Textarea(
                attrs={'rows': 3, 'placeholder': 'Instructions or coverage of this quiz...'}
            ),
            'time_limit_minutes': forms.NumberInput(
                attrs={'min': 0, 'placeholder': '0 = no time limit'}
            ),
            'pass_mark_percent': forms.NumberInput(attrs={'min': 1, 'max': 100}),
            'max_attempts': forms.NumberInput(attrs={'min': 1, 'max': 20}),
        }

    def __init__(self, *args, course=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['module'].required = False
        self.fields['module'].empty_label = 'Standalone Assessment (Course-level)'
        if course is not None:
            self.fields['module'].queryset = course.modules.order_by('order', 'id')
        elif self.instance and self.instance.pk and self.instance.course_id:
            self.fields['module'].queryset = self.instance.course.modules.order_by('order', 'id')
        else:
            self.fields['module'].queryset = self.fields['module'].queryset.none()
        _apply_bootstrap_classes(self)

    def save(self, commit=True):
        """Synchronize legacy mirror fields alongside canonical assessment fields."""
        quiz = super().save(commit=False)
        quiz.time_limit_mins = quiz.time_limit_minutes
        quiz.passing_score = quiz.pass_mark_percent
        if commit:
            quiz.save()
        return quiz


class QuestionForm(forms.ModelForm):
    """Form to add/edit a question with its explanation."""

    class Meta:
        model = Question
        fields = ['text', 'order', 'explanation']
        widgets = {
            'text': forms.Textarea(attrs={'rows': 3, 'placeholder': 'Enter question statement...'}),
            'explanation': forms.Textarea(
                attrs={'rows': 2, 'placeholder': 'Explanation shown to students after submitting...'}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _apply_bootstrap_classes(self)
