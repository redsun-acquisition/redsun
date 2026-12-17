"""A module that raises at import, as `qtpy` does for a `QT_API` it does not know."""

raise ValueError("QT_API names no binding qtpy knows")
