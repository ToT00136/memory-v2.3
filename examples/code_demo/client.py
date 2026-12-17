"""A static import alias and call site for impact analysis."""
from api import format_label as label


def display():
    return label('synthetic')
