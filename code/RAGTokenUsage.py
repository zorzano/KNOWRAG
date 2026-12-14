"""Per-question resource metadata, independent of model clients."""
from decimal import Decimal, InvalidOperation

TOKEN_FIELDS = (
    "Tokens de subida",
    "Tokens de bajada",
    "Tokens empleados en embeddings",
)
TIME_FIELD = "Tiempo total (s)"
RESOURCE_FIELDS = TOKEN_FIELDS + (TIME_FIELD,)


class TokenUsage:
    def __init__(self):
        self.values = dict.fromkeys(TOKEN_FIELDS, 0)

    def add(self, field, value):
        if value is None:
            self.values[field] = None
        elif self.values[field] is not None:
            self.values[field] += value

    def to_block(self, elapsed_seconds=None):
        return "<T>\n" + "".join(
            f"{field}: {self.values[field] if self.values[field] is not None else 'NA'}\n"
            for field in TOKEN_FIELDS
        ) + f"{TIME_FIELD}: {elapsed_seconds if elapsed_seconds is not None else 'NA'}\n"


def parse_token_lines(lines):
    values = dict.fromkeys(RESOURCE_FIELDS, "NA")
    for line in lines:
        field, separator, value = line.partition(":")
        field, value = field.strip(), value.strip()
        if separator and field == TIME_FIELD:
            try:
                elapsed = Decimal(value)
                values[field] = value if elapsed.is_finite() and elapsed >= 0 else "NA"
            except InvalidOperation:
                values[field] = "NA"
        elif separator and field in TOKEN_FIELDS:
            values[field] = str(int(value)) if value.isascii() and value.isdecimal() else "NA"
    return tuple(values[field] for field in RESOURCE_FIELDS)
