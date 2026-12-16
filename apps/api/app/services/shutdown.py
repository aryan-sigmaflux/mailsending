"""Set by the worker when it is asked to stop (a deploy or restart).

Sending loops check it between emails and end after the one in flight, so a shutdown never cuts a batch off
between "sent over SMTP" and "saved to the database" (which would make the engine send those emails again).
"""

requested = False


def request() -> None:
    global requested
    requested = True
