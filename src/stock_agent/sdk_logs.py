import logging


def silence_sdk_logs() -> None:
    """Keep the Langfuse and OpenTelemetry SDKs' failure logs off stderr.

    Reaching stderr through Python's last-resort handler, they would bury the command's
    output under a dozen lines; the commands report each failure in one line of their own.
    """
    for name in ("langfuse", "opentelemetry"):
        logging.getLogger(name).setLevel(logging.CRITICAL + 1)
