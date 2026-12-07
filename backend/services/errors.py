"""Errors shared by the catalog services (Deezer, Spotify)."""


class CatalogUnavailable(Exception):
    """The catalog refused the request or could not be reached (as opposed to "no
    such track"). The message is shown to the user, so it says what went wrong."""


class NotFound(Exception):
    """Internal: the catalog has no such item. Public methods turn it into None."""
