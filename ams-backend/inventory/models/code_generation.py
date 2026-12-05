"""Retry for auto-generated record codes (audit L-8).

Codes such as ``SE-20261205-0042`` or ``ITM-0007`` are worked out from the
highest existing row and then saved. Two requests that do this at the same
time compute the same code, and the second insert fails on the unique
constraint, which surfaced as a 500. The save now runs in a savepoint; on
IntegrityError the code is worked out again and the save retried, the way
``UserProfile.employee_id`` already does. The last attempt lets the error
through so a real conflict is not hidden.
"""
from django.db import IntegrityError, transaction

ATTEMPTS = 3


def save_retrying_generated_code(save, regenerate, attempts=ATTEMPTS):
    for attempt in range(attempts):
        try:
            with transaction.atomic():
                return save()
        except IntegrityError:
            if attempt == attempts - 1:
                raise
            regenerate()
