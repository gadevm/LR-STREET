from django import forms

from .identity import normalize_email


class CheckoutForm(forms.Form):
    email = forms.EmailField(label="Email", widget=forms.EmailInput(attrs={"autocomplete": "email"}))
    nickname = forms.RegexField(r"^@[A-Za-z0-9_]{5,32}$", label="Telegram @username", required=False)
    city = forms.CharField(label="Город доставки", max_length=100)
    pickup = forms.CharField(widget=forms.HiddenInput, max_length=50)
    recipient = forms.CharField(label="ФИО получателя", max_length=150)
    phone = forms.RegexField(r"^\+?[0-9 ()-]{10,24}$", label="Телефон", max_length=25, widget=forms.TextInput(
        attrs={"autocomplete": "tel", "inputmode": "tel"},
    ))
    promo = forms.CharField(label="Промокод", max_length=40, required=False)
    quote = forms.CharField(widget=forms.HiddenInput, max_length=10000)
    checkout_key = forms.UUIDField(widget=forms.HiddenInput)
    terms = forms.BooleanField(label="Принимаю условия продажи и обработки данных")

    def clean_email(self):
        return normalize_email(self.cleaned_data["email"])

    def clean_phone(self):
        value = self.cleaned_data["phone"]
        if not 10 <= sum(char.isdecimal() for char in value) <= 15:
            raise forms.ValidationError("Введите телефон из 10–15 цифр.")
        return value


class EmailForm(forms.Form):
    email = forms.EmailField(label="Email", max_length=254)

    def clean_email(self):
        return normalize_email(self.cleaned_data["email"])


class CodeForm(forms.Form):
    code = forms.RegexField(r"^[0-9]{6}$", label="Код из письма", widget=forms.TextInput(
        attrs={"inputmode": "numeric", "autocomplete": "one-time-code"},
    ))


class ReviewForm(forms.Form):
    public_name = forms.CharField(label="Публичное имя", required=False, max_length=45)
    rating = forms.TypedChoiceField(label="Оценка", choices=[(n, n) for n in range(5, 0, -1)], coerce=int)
    text = forms.CharField(label="Отзыв", max_length=2000, widget=forms.Textarea(attrs={"rows": 4}))
