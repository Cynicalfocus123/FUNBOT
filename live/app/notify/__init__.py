"""Notification delivery: transactional outbox, e-mail and signed webhooks.

Business code calls the ``notify_*`` helpers in :mod:`app.notify.outbox` with
the same ``conn`` it is writing on, so an outbox row can never be committed
without the change it describes. :mod:`app.notify.sender` delivers the rows.
"""
