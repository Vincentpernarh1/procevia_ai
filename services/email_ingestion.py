import re


def clean_email(body: str) -> str:
    """
    Strip common email noise from a body string:
    forwarded-message headers, quoted reply lines, and signature blocks.
    """
    # Remove divider lines like "-----Original Message-----"
    body = re.sub(
        r"-{3,}.*?(original message|forwarded message).*?-{3,}",
        "",
        body,
        flags=re.IGNORECASE | re.DOTALL,
    )

    # Remove "From: / Sent: / To: / Subject: / Date:" forwarded headers
    body = re.sub(r"\n?(From|Sent|To|Subject|Date)\s*:.*", "", body)

    # Remove lines starting with ">" (quoted replies)
    body = re.sub(r"^>.*$", "", body, flags=re.MULTILINE)

    # Remove email signatures marked by "-- " on its own line
    body = re.sub(r"\n--\s*\n.*", "", body, flags=re.DOTALL)

    # Collapse runs of blank lines into a single blank line
    body = re.sub(r"\n{3,}", "\n\n", body)

    return body.strip()
