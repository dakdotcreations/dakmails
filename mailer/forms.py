from allauth.account.forms import RequestLoginCodeForm
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator


class AuthenticatorLoginForm(RequestLoginCodeForm):
    """Offer email + TOTP only to enrolled staff, retaining allauth rate limits."""

    def clean_email(self):
        email = super().clean_email()
        user = getattr(self, '_user', None)
        if user and not (
            user.is_staff
            and EmailAddress.objects.filter(user=user, email__iexact=email, verified=True).exists()
            and Authenticator.objects.filter(user=user, type=Authenticator.Type.TOTP).exists()
        ):
            # Use the same response as an unknown address.
            self._user = None
        return email
