"""Shared non-I/O helpers for sync and async Magento clients."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from json.decoder import JSONDecodeError
from typing import TYPE_CHECKING, Any

from .attributes import CATALOG_PRODUCT_ENTITY_TYPE_ID
from .exceptions import MagentoException
from .queries import Query, make_field_value_query, make_search_query
from .types import BasePrice, MagentoEntity, Order
from .version import __version__

if TYPE_CHECKING:
    import httpx2
    import requests

USER_AGENT = f"Bixoto/PyMagento {__version__} +git.io/JDp0h"

DEFAULT_ATTRIBUTE_DICT: dict[str, Any] = {
    "apply_to": [],
    "backend_type": "int",
    "custom_attributes": [],
    "entity_type_id": str(CATALOG_PRODUCT_ENTITY_TYPE_ID),
    "extension_attributes": {},
    "frontend_input": "select",
    "is_comparable": False,
    "is_filterable": False,
    "is_filterable_in_grid": False,
    "is_filterable_in_search": False,
    "is_html_allowed_on_front": False,
    "is_required": False,
    "is_searchable": False,
    "is_unique": False,
    "is_used_for_promo_rules": False,
    "is_used_in_grid": False,
    "is_user_defined": True,
    "is_visible": True,
    "is_visible_in_advanced_search": False,
    "is_visible_in_grid": False,
    "is_visible_on_front": True,
    "is_wysiwyg_enabled": False,
    "note": "",
    "position": 0,
    # This scope is required for configurable products
    # https://docs.magento.com/user-guide/catalog/product-attributes-add.html
    "scope": "global",
    "used_for_sort_by": False,
    "used_in_product_listing": False,
    "validation_rules": [],
}

DEFAULT_SCOPE = "all"
DEFAULT_PAGE_SIZE = 1000
RETRY_SLEEP_SECONDS = 10


def resolve_client_config(
    *,
    token: str | None,
    base_url: str | None,
    scope: str | None,
    user_agent: str | None,
    env: Mapping[str, str],
) -> tuple[str, str, str, str]:
    """Resolve client settings from explicit arguments and ``PYMAGENTO_*`` environment variables."""
    resolved_token = token or env.get("PYMAGENTO_TOKEN")
    resolved_base_url = base_url or env.get("PYMAGENTO_BASE_URL")
    resolved_scope = scope or env.get("PYMAGENTO_SCOPE") or DEFAULT_SCOPE
    resolved_user_agent = user_agent or env.get("PYMAGENTO_USER_AGENT") or USER_AGENT

    if resolved_token is None:
        raise RuntimeError("Missing API token")
    if resolved_base_url is None:
        raise RuntimeError("Missing API base URL")

    return resolved_token, resolved_base_url, resolved_scope, resolved_user_agent


def make_full_path(path: str, *, scope: str, async_bulk: bool = False) -> str:
    """Expand a Magento ``/V1/...`` API path with its REST scope and optional async bulk prefix."""
    assert path.startswith("/V1/")

    full_path = "/rest"

    if scope != "default":
        full_path += f"/{scope}"

    if async_bulk:
        full_path += "/async/bulk"

    full_path += path

    return full_path


def extract_magento_error(response: requests.Response | httpx2.Response) -> MagentoException | None:
    """Parse a Magento JSON error payload from a failed HTTP response, if present."""
    if response.text and response.text[0] == "{":
        try:
            body = response.json()
        except (ValueError, JSONDecodeError):
            pass
        else:
            if isinstance(body, dict) and "message" in body:
                return MagentoException(
                    body["message"],
                    parameters=body.get("parameters"),
                    trace=body.get("trace"),
                    response=response,
                )

    return None


def add_fields_to_params(kwargs: dict[str, Any], fields: str | None) -> None:
    """Set ``params["fields"]`` on ``kwargs`` without mutating a caller-supplied ``params`` dict."""
    if fields is None:
        return

    existing_params = kwargs.get("params")
    params = dict(existing_params) if existing_params is not None else {}
    params["fields"] = fields
    kwargs["params"] = params


def prepare_attribute_payload(attribute: MagentoEntity, *, with_defaults: bool) -> MagentoEntity:
    """Build the attribute dict for ``save_attribute``, merging defaults when requested."""
    if not with_defaults:
        return attribute

    base = DEFAULT_ATTRIBUTE_DICT.copy()
    base.update(attribute)
    return base


def build_categories_query(query: Query, path_prefix: str | None) -> Query:
    """Build a categories search query from ``path_prefix`` when ``query`` is not set."""
    if query is not None or path_prefix is None:
        return query

    if path_prefix.endswith("/"):
        # "1/2/" -> LIKE "1/2/%"
        return make_field_value_query("path", f"{path_prefix}%", "like")

    # "1/2" -> LIKE "1/2/%" OR = "1/2"
    return make_search_query([[
        ("path", f"{path_prefix}/%", "like"),
        ("path", path_prefix, "eq"),
    ]])


def build_move_category_payload(parent_id: int, *, after_id: int | None) -> dict[str, int]:
    """Build the JSON payload for ``move_category``."""
    params: dict[str, int] = {"parentId": parent_id}
    if after_id is not None:
        params["afterId"] = after_id
    return params


def build_invoice_payload(payload: dict[str, Any] | None, notify: bool) -> dict[str, Any]:
    """Build the JSON payload for ``create_order_invoice``."""
    if payload is None:
        payload = {}

    payload.setdefault("notify", notify)
    return payload


def build_order_status_payload(
    order: Order | dict[str, Any],
    status: str,
    *,
    external_order_id: str | None,
) -> dict[str, Any]:
    """Build the JSON payload for ``set_order_status``."""
    payload: dict[str, Any] = {
        "entity_id": order["entity_id"],
        "status": status,
        "increment_id": order["increment_id"],  # we need to repeat increment_id, otherwise it is regenerated
    }
    if external_order_id is not None:
        payload["ext_order_id"] = external_order_id
    return payload


def filter_base_prices(prices: list[BasePrice], *, store_id: int | None) -> list[BasePrice]:
    """Filter base prices by ``store_id`` when provided."""
    if store_id is None:
        return prices
    return [price for price in prices if price["store_id"] == store_id]


def filter_special_prices(
    special_prices: list[MagentoEntity],
    *,
    store_id: int | None,
    deduplicate: bool,
) -> list[MagentoEntity]:
    """Filter and optionally deduplicate special prices returned by Magento."""
    if store_id is not None:
        special_prices = [special_price for special_price in special_prices
                          if special_price["store_id"] == store_id]

    if deduplicate:
        seen: set[tuple[tuple[str, Any], ...]] = set()

        # For some reason special_prices can be duplicated,
        # especially when having multiple stores with a special_price in each one
        deduplicated_special_prices: list[MagentoEntity] = []

        for special_price in special_prices:
            ks = tuple(sorted(special_price.items()))
            if ks not in seen:
                deduplicated_special_prices.append(special_price)

            seen.add(ks)

        special_prices = deduplicated_special_prices

    return special_prices


def build_product_payload(product: MagentoEntity, *, save_options: bool | None) -> MagentoEntity:
    """Build the JSON payload for ``save_product`` and ``update_product``."""
    payload: MagentoEntity = {"product": product}
    if save_options is not None:
        payload["saveOptions"] = save_options
    return payload


def unwrap_ship_order_response(body: str | dict[str, Any], response: requests.Response | httpx2.Response) -> str:
    """Validate and unwrap the JSON body returned by ``ship_order``."""
    if isinstance(body, dict):
        raise MagentoException(
            message=body["message"],
            parameters=body.get("parameters"),
            trace=body.get("trace"),
            response=response,
        )
    return body


def build_source_items_query(
    source_code: str | None,
    sku: str | None,
    skus: Iterable[str] | None,
    query: Query,
) -> Query:
    """Build the search query for ``get_source_items`` from filter shortcuts."""
    if source_code is None and sku is None and skus is None:
        return query

    filter_groups = []
    if source_code:
        filter_groups.append([("source_code", source_code, "eq")])
    if sku:
        filter_groups.append([("sku", sku, "eq")])
    elif skus:
        filter_groups.append([("sku", ",".join(skus), "in")])

    return make_search_query(filter_groups)


def prepare_pagination(
    query: Query,
    *,
    limit: int,
    page_size: int | None,
    default_page_size: int,
    fields: dict[str, Any] | str | None,
    id_pagination: bool,
    id_field: str | None,
) -> tuple[dict[str, Any], int, dict[str, Any] | str | None]:
    """Prepare the base query, ID filter index, and fields selector for paginated requests."""
    if page_size is None:
        page_size = default_page_size

    if 0 < limit < page_size:
        page_size = limit

    base_query = query.copy() if query is not None else {}
    base_query["searchCriteria[pageSize]"] = page_size

    id_filter_index = 0

    if id_pagination:
        if id_field is None:
            raise ValueError("id_sort_field must be provided when using id_sort_pagination")

        # For now reject complex queries with more than one filter group
        if "searchCriteria[filter_groups][1][filters][0][field]" in base_query:
            raise ValueError("id_sort_pagination doesn't work with filter groups")

        # Find the first available filter index
        n = 0
        while f"searchCriteria[filter_groups][0][filters][{n}][field]" in base_query:
            n += 1

        id_filter_index = n

        # Find the first available sort index
        n = 0
        while f"searchCriteria[sortOrders][{n}][field]" in base_query:
            n += 1

        base_query[f"searchCriteria[sortOrders][{n}][field]"] = id_field
        base_query[f"searchCriteria[sortOrders][{n}][direction]"] = "ASC"

    if isinstance(fields, str):
        fields = f"items[{fields}],total_count"

    return base_query, id_filter_index, fields


def build_page_query(
    base_query: dict[str, Any],
    *,
    id_pagination: bool,
    id_field: str | None,
    id_filter_index: int,
    last_id: int,
    current_page: int,
) -> dict[str, Any]:
    """Build the query parameters dict for a single page of ``get_paginated``."""
    page_query = base_query.copy()

    if id_pagination and id_field is not None:
        page_query[f"searchCriteria[filter_groups][0][filters][{id_filter_index}][field]"] = id_field
        page_query[f"searchCriteria[filter_groups][0][filters][{id_filter_index}][value]"] = last_id
        page_query[f"searchCriteria[filter_groups][0][filters][{id_filter_index}][condition_type]"] = "gt"
    else:
        page_query["searchCriteria[currentPage]"] = current_page

    return page_query


def extract_paginated_items(res: Any) -> tuple[list[Any], int]:
    """Extract ``(items, total_count)`` from a paginated Magento response."""
    # PHP serializes {} as []
    if isinstance(res, list) and res == []:
        res = {}

    items: list[Any] = res.get("items", [])
    if not items:
        return [], 0

    total_count: int = res["total_count"]
    return items, total_count


def extract_item_id(item: Any, id_field: str) -> Any:
    """Extract the pagination cursor ID from a paginated item."""
    # On products the field is named 'id', but we must filter on 'entity_id' instead ('id' doesn't work)
    if id_field in item:
        return item[id_field]
    if "id" in item:
        return item["id"]
    raise ValueError(f"id_field {id_field} not found in item {item}")
