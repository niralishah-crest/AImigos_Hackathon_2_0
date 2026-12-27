"""Adding target products and sources from the UI. Nothing here calls an LLM."""


class OnboardingError(Exception):
    """The request can't be carried out; the message is shown to the user."""


class LookupFailed(OnboardingError):
    """A platform could not be searched, which is not the same as finding nothing there."""
