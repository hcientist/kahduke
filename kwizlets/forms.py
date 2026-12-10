from django import forms

from .models import Card, Kwizlet


class KwizletForm(forms.ModelForm):
    paste = forms.CharField(
        label="Add many cards at once",
        required=False,
        widget=forms.Textarea(attrs={"rows": 5, "class": "mono"}),
        help_text=(
            "One card per line, the term then the definition, separated by a "
            "tab (as when copying two spreadsheet columns), a dash, or a colon."
        ),
    )

    class Meta:
        model = Kwizlet
        fields = ["title", "description", "visibility"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 2}),
            "visibility": forms.RadioSelect,
        }


def card_formset(extra=0):
    return forms.inlineformset_factory(
        Kwizlet,
        Card,
        fields=["term", "definition"],
        extra=extra,
        can_delete=True,
        widgets={
            "term": forms.Textarea(attrs={"rows": 2}),
            "definition": forms.Textarea(attrs={"rows": 2}),
        },
    )
