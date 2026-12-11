from django import forms

from .models import Lesson


class LessonForm(forms.ModelForm):
    """Form for creating and editing lessons with support for video links, files, and modules."""

    transcript_file = forms.FileField(
        required=False,
        label='Upload Transcript / Subtitle File (.vtt, .srt, .txt)',
        help_text='Optional WebVTT, SRT, or plain text file for dynamic playback captions and clickable cues.',
        widget=forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': '.vtt,.srt,.txt'}),
    )
    transcript_sync_seconds = forms.IntegerField(
        required=False,
        min_value=1,
        label='Sync Video Length (seconds)',
        help_text='Optional target duration in seconds to sync video playback and transcript cues (leave blank to match uploaded video).',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'placeholder': 'Auto-detect from video'}),
    )

    class Meta:
        model = Lesson
        fields = [
            'module',
            'title',
            'order',
            'lesson_type',
            'is_free_preview',
            'video_url',
            'raw_video',
            'text_content',
            'transcript_file',
            'file_upload',
            'drip_days',
            'min_watch_percent',
        ]
        help_texts = {
            'raw_video': 'Direct video upload: auto-transcoded into multiple adaptive qualities (up to source resolution) with AES-128 HLS protection.',
            'text_content': 'Supports plain sentences, [mm:ss] timestamps, or SRT/WebVTT to generate dynamic synced captions and clickable transcript cues.',
        }
        widgets = {
            'module': forms.Select(attrs={'class': 'form-select'}),
            'title': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g., Introduction to Regression Analysis'}),
            'order': forms.NumberInput(attrs={'class': 'form-control'}),
            'lesson_type': forms.Select(attrs={'class': 'form-select'}),
            'is_free_preview': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'video_url': forms.URLInput(attrs={'class': 'form-control', 'placeholder': 'https://youtube.com/watch?v=... or direct video URL'}),
            'raw_video': forms.FileInput(attrs={'class': 'form-control'}),
            'text_content': forms.Textarea(attrs={'class': 'form-control', 'rows': 6, 'placeholder': 'Lesson text or transcript...'}),
            'file_upload': forms.FileInput(attrs={'class': 'form-control'}),
            'drip_days': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'min_watch_percent': forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'max': 100}),
        }
