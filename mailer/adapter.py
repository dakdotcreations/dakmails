from allauth.account.adapter import DefaultAccountAdapter


class InternalAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request):
        return False
