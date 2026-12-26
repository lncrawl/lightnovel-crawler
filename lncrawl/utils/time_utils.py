from datetime import UTC, datetime


def current_timestamp():
    """Current UNIX timestamp in milliseconds"""
    return round(1000 * datetime.now(UTC).timestamp())
