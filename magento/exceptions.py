from __future__ import annotations

import re
from typing import TYPE_CHECKING

import requests

if TYPE_CHECKING:
    import httpx2

RE_PARAM = re.compile(r"%([A-Za-z0-9]+)")

__all__ = ('build_exception_text', 'MagentoException', 'MagentoAssertionError')


def build_exception_text(message: str, parameters: dict[str, str] | list[str] | None) -> str:
    """Build the text of an exception given a response payload from Magento."""
    if not parameters:
        return message

    # Magento sometimes return a dict, sometimes a list.
    # For example:
    #   message = "%fieldName is a required field."
    #   parameters = {"fieldName":"product"}
    if isinstance(parameters, dict):
        return RE_PARAM.sub(lambda m: str(parameters[m.group(1)]), message)

        # For example:
    #   message = 'El atributo "%1" no incluye una opción con el ID "%2".'
    #   parameters = ['manufacturer', '17726']
    if isinstance(parameters, list):
        return RE_PARAM.sub(lambda m: str(parameters[int(m.group(1)) - 1]), message)

    # Ok fallback
    return str((message, parameters))


class MagentoException(Exception):
    """An exception returned by Magento."""

    def __init__(self, message: str,
                 parameters: dict[str, str] | list[str] | None = None,
                 trace: str | None = None,
                 response: requests.Response | httpx2.Response | None = None):
        self.message = message
        self.parameters = parameters
        self.response = response
        self.trace = trace

        text = build_exception_text(message, parameters)
        super().__init__(text)


class MagentoAssertionError(AssertionError):
    """Exception raised by ``Magento#get_product_by_query`` when the query returns more than one product.

    This exception doesn’t inherit from ``MagentoException`` because it’s not a Magento error per se.
    """

    pass
