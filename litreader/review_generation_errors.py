"""Stable exception identities across idle generation-component reloads."""


class ReviewPartPending(Exception):
    def __init__(self,progress):
        self.progress=progress
        super().__init__('Review part validated and checkpointed')


class ReviewPartValidationError(ValueError):
    def __init__(self,message,progress):
        self.progress=progress
        super().__init__(message)
